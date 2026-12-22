"""Validate supplier evidence and match current documents to each case."""
import re
from collections import defaultdict, namedtuple
from dataclasses import dataclass
from datetime import date, timedelta
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer

Document = namedtuple("Document", "id kind title effective tags body source")
STATUSES = {"open", "unconfirmed", "confirmed", "partially delivered", "cancelled", "canceled"}

@dataclass(frozen=True)
class Receipt:
    id: str
    supplier: str
    key: tuple
    promised: date | None
    actual: date | None
    units: int | None
    delivered: int | None
    price: float | None
    status: str
    notice: str
    source: str

    @property
    def remaining(self):
        if self.status != "ambiguous":
            return self.units - (self.delivered or 0)

def parse_documents(rows, cutoff, flag):
    docs = []
    for row in rows:
        effective, expires = row["dates"]
        uid, status = str(row["Document_ID"]).upper(), str(row["Status"]).lower()
        tags = tuple(t.strip().upper() for t in re.split("[/,;]", str(row["Product_or_Supplier"])) if t.strip())
        expired = row.get("Expiry_Date") and (not expires or expires < cutoff)
        if status != "current" or not effective or effective > cutoff or expired or not tags or not row["Document_Text"]:
            flag(row["source"], f"{uid} excluded. Check status ({status}), dates, scope or text.")
            continue
        docs.append(Document(uid, str(row["Document_Type"]), row["Title"], effective, tags,
                             str(row["Document_Text"]), row["source"]))
    return tuple(sorted(docs, key=lambda d: (d.effective, d.id), reverse=True))

def parse_receipts(rows, cutoff, history, flag):
    orders = []
    deliveries = defaultdict(list)
    for row in rows:
        source, key, uid = row["source"], row["key"], str(row["PO_ID"]).upper()
        supplier, status = str(row["Supplier_ID"]).upper(), str(row["Delivery_Status"]).lower()
        ordered, promised, actual = row["dates"]
        units, delivered = row["units"]
        if key not in history or not supplier or not ordered or ordered > cutoff or not row["valid"]:
            flag(source, f"{uid} excluded. Check site, supplier, units or date.", key if key in history else None)
            continue
        completed = status.startswith("delivered")
        bad_date = not promised or promised < ordered or (actual and not ordered <= actual <= cutoff)
        missing_date = not actual and (completed or delivered or row["Actual_Delivery_Date"])
        missing_qty = delivered is None and (actual or row["Delivered_Units"])
        bad_status = not completed and status not in STATUSES
        if bad_date or missing_date or missing_qty or bad_status or not units or (delivered or 0) > units:
            flag(source, f"{uid} has ambiguous dates, status or units. Excluded.", key)
            status = "ambiguous"
        elif completed and delivered < units:
            flag(source, f"{uid} delivered {units - delivered} short. No confirmed balance.", key)
        po = Receipt(uid, supplier, key, promised, actual, units, delivered, row["price"] or None,
                     status, str(row["Supplier_Notice_Ref"]).upper(), source)
        orders.append(po)
        if actual and status != "ambiguous":
            deliveries[key, actual].append(po)

    for (key, when), items in deliveries.items():
        frame = history[key]
        if when not in frame.index:
            flag(items[0].source, f"No warehouse record for delivery on {when}.", key)
            continue
        booked, total = frame.at[when, "Units_Received"], sum(p.delivered for p in items)
        if pd.isna(booked) or total != booked:
            ids = ", ".join(p.id for p in items)
            count = "unknown" if pd.isna(booked) else int(booked)
            flag(frame.at[when, "source"], f"{when} · {ids} record {total} units vs {count} received. Reconcile.", key)
    return tuple(orders)

def applicable(data, key):
    product, site = key
    suppliers = {r.supplier for r in data.receipts if r.key[0] == product}
    products, sites = map(set, zip(*data.history))
    matches = []
    for doc in data.documents:
        tags = set(doc.tags)
        if (tags & products and product not in tags) or (tags & sites and site not in tags):
            continue
        if tags == {"ALL"} or product in tags or tags <= {site} | suppliers:
            matches.append(doc)
    return tuple(matches)

def search(docs: tuple[Document, ...], query: str):
    if not query.strip() or not docs:
        return docs
    passages = [" ".join([d.id, d.kind, *d.tags, d.title, d.body]) for d in docs]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), token_pattern=r"(?u)\b\w+\b")
    matrix = vectorizer.fit_transform(passages + [query])
    similarity = (matrix[:-1] @ matrix[-1].T).toarray().ravel()
    ranked = sorted(zip(docs, similarity), key=lambda pair: -pair[1])
    return tuple(doc for doc, score in ranked if score > 0)

def priority(docs):
    for doc in docs:
        body = doc.body.lower()
        if doc.kind.lower() == "operations memo" and "priority" in body and "order" in body:
            return doc

def deadline(docs):
    memo = priority(docs)
    if memo and re.search(r"within (seven|7) days", memo.body, re.I):
        return memo.effective + timedelta(days=7)

def initial_scope(data):
    candidates = sorted(data.history)
    target = next((k for k in candidates if priority(applicable(data, k))), None)
    if not target:
        flagged = (k for k in candidates if data.history[k].notes.str.contains("surge", case=False, na=False).any())
        target = next(flagged, candidates[0])
    linked = {r.key for r in data.receipts if r.notice and r.status in {"open", "confirmed", "unconfirmed"}}
    keys = [k for k in candidates if k[0] == target[0]]
    return tuple(sorted(keys, key=lambda k: k not in linked)[:2])

WORDS = "one two three four five six seven eight nine ten eleven twelve".split()
NUM = {word: n for n, word in enumerate(WORDS, 1)}

def terms(docs, pattern):
    """Read explicit numbers only from recognized policy phrases."""
    matches = []
    for doc in docs:
        for match in re.finditer(pattern, doc.body.lower()):
            values = match.groups()
            if all(v.isdecimal() or v in NUM for v in values):
                numbers = tuple(int(v) if v.isdecimal() else NUM[v] for v in values)
                matches.append((doc, numbers))
    return matches

def unique_term(matches):
    distinct = {numbers for _, numbers in matches}
    return distinct.pop() if len(distinct) == 1 else None

Review = namedtuple("Review", "po dates counted_on delay warnings")

def review(po, cutoff, docs, mode):
    if po.status == "ambiguous":
        return Review(po, {}, None, None, ("Ambiguous dates or quantities. Excluded.",))
    if po.status in {"cancelled", "canceled"} or po.status.startswith("delivered") or not po.remaining:
        return None
    alerts = []
    relevant = [d for d in docs if po.supplier in d.tags]
    if po.notice and not any(d.id == po.notice for d in relevant):
        alerts.append(f"{po.notice} unavailable or out of scope.")
    if po.status != "confirmed":
        alerts.append("Verify arrival and outstanding units.")
    if po.promised <= cutoff:
        alerts.append("Promise has passed. Reconcile before counting.")
    confirmed = po.promised if po.status == "confirmed" else None
    dates = dict(confirmed=confirmed, promise=po.promised, early=confirmed, late=confirmed)
    matches = terms(relevant, r"delay(?:ed)? (?:by )?(\w+) to (\w+) days")
    bounds, window = unique_term(matches), None
    if bounds and bounds[0] <= bounds[1]:
        window = tuple(po.promised + timedelta(days=n) for n in bounds)
        dates["early"], dates["late"] = window
        alerts.append(f"{matches[0][0].id} puts the PO date at risk. Delay is provisional.")
    elif matches:
        alerts.append("Conflicting delay windows. Confirm timing.")
    for doc in relevant:
        if "not confirmed a firm" in doc.body.lower():
            alerts.append(f"{doc.id} gives no firm recovery date.")
    dates = {m: d for m, d in dates.items() if d and d > cutoff}
    return Review(po, dates, dates.get(mode), window, tuple(alerts))
