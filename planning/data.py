"""Validate workbook rows without changing the source records."""

import math
import re
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from io import BytesIO
from zipfile import ZipFile

import pandas as pd
from openpyxl import load_workbook

from .model import Dataset, Document, Issue, Receipt

HISTORY = "Demand_Inventory"
SUPPLY = "Supplier_Deliveries"
DOCS = "Operational_Documents"
COLUMNS = {
    HISTORY: "Date Product_ID Warehouse_ID Customer_Orders Units_Sold Opening_Stock Units_Received Closing_Stock",
    SUPPLY: "PO_ID Supplier_ID Product_ID Warehouse_ID Order_Date Promised_Date Actual_Delivery_Date Ordered_Units Delivered_Units Unit_Cost_INR Delivery_Status Supplier_Notice_Ref",
    DOCS: "Document_ID Document_Type Title Effective_Date Product_or_Supplier Status Document_Text",
}
MOVEMENTS = COLUMNS[HISTORY].split()[3:]
STATUSES = {"open", "unconfirmed", "confirmed", "partially delivered", "cancelled", "canceled"}


def read_book(content: bytes) -> Dataset:
    frames = {}
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 100_000_000:
                raise ValueError("Expanded workbook exceeds 100 MB.")
        with closing(load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)) as book:
            for sheet in book:
                if (sheet.max_row or 0) > 100_000 or (sheet.max_column or 0) > 200:
                    raise ValueError(f"{sheet.title} exceeds the local workbook size limit.")
                rows = iter(sheet.values)
                headers = next(rows, ())
                frames[sheet.title] = pd.DataFrame(rows, columns=headers)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Choose a valid, unencrypted .xlsx workbook.") from exc
    return validate(frames)


def clean(value):
    return "" if pd.isna(value) else str(value).strip()


def day(value):
    if isinstance(value, datetime) and pd.notna(value):
        return value.date()
    try:
        return date.fromisoformat(clean(value))
    except ValueError:
        return None


def number(value, *, whole=True):
    try:
        amount = float(value)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(amount) or amount < 0 or (whole and not amount.is_integer()):
        return None
    return int(amount) if whole else amount


def key_of(row):
    return clean(row["Product_ID"]).upper(), clean(row["Warehouse_ID"]).upper()


def valid_units(row):
    return clean(row.get("UOM", row.get("Unit"))).lower() in {"", "unit", "units", "ea", "each"}


def records(raw, expected, issues):
    name = next((s for s in raw if s.strip().lower() == expected.lower()), None)
    if name is None:
        if expected == HISTORY:
            raise ValueError(f"Missing required sheet {expected}.")
        issues.append(Issue(expected, "Missing sheet. Evidence unavailable."))
        return
    table = raw[name].rename(columns=clean).dropna(how="all")
    if table.columns.duplicated().any():
        raise ValueError(f"{name} has duplicate column names.")
    missing = set(COLUMNS[expected].split()) - set(table.columns)
    if missing:
        raise ValueError(f"{name} is missing {', '.join(sorted(missing))}.")
    for i, row in table.to_dict("index").items():
        yield f"{name}!{i}", row


def unique_rows(rows, column, issues):
    keyed = [(source, row, clean(row[column]).upper()) for source, row in rows]
    counts = Counter(uid for _, _, uid in keyed)
    for source, row, uid in keyed:
        if uid and counts[uid] == 1:
            yield source, row, uid
        else:
            issues.append(Issue(source, f"Missing or duplicate {column} {uid}. Excluded."))


def load_history(rows, issues):
    groups = defaultdict(lambda: defaultdict(list))
    for source, row in rows:
        key, when = key_of(row), day(row["Date"])
        if not all(key) or not when:
            issues.append(Issue(source, "Invalid date, product or location. Excluded."))
            continue
        valid = valid_units(row)
        if not valid:
            issues.append(Issue(source, "Unknown unit of measure. Values excluded.", key))
        values = {c: number(row[c]) if valid else None for c in MOVEMENTS}
        values.update(source=source, notes=clean(row.get("Notes")))
        groups[key][when].append(values)

    if not groups:
        raise ValueError("No valid product, warehouse and date combinations.")
    cutoff = max(max(group) for group in groups.values())
    history = {}
    for key, group in groups.items():
        days = {}
        for when, entries in sorted(group.items()):
            if len(entries) > 1:
                refs = ", ".join(row["source"] for row in entries)
                issues.append(Issue(refs, f"Duplicate daily records on {when}. All excluded.", key))
                continue
            row = entries[0]
            source = row["source"]
            orders, sold, opening, received, close = (row[c] for c in MOVEMENTS)
            previous = days.get(when - timedelta(days=1), {}).get("Closing_Stock")
            if orders is None:
                issues.append(Issue(source, f"Missing or invalid orders on {when}. Excluded from means.", key))
            if received is None:
                issues.append(Issue(source, f"Unknown warehouse receipt on {when}.", key))
            if previous is not None and previous != opening:
                issues.append(Issue(source, "Opening differs from previous close.", key))
            if close is None:
                issues.append(Issue(source, "Missing or invalid closing stock.", key))
            elif opening is None or sold is None:
                issues.append(Issue(source, "Incomplete stock movements. Check reported close.", key))
            elif received is not None and opening + received - sold != close:
                issues.append(Issue(source, "Balance does not reconcile. Closing stock excluded.", key))
                row["Closing_Stock"] = None
            days[when] = row
        if cutoff not in days:
            issues.append(Issue(HISTORY, f"Stale or excluded close. Last row {max(days, default='unknown')}.", key))
        gaps = (cutoff - min(group)).days + 1 - len(days)
        if gaps:
            issues.append(Issue(HISTORY, f"{gaps} missing or excluded calendar days.", key))
        history[key] = pd.DataFrame.from_dict(days, orient="index", columns=MOVEMENTS + ["source", "notes"])
    return cutoff, history


def documents(rows, cutoff, issues):
    for source, row, uid in unique_rows(rows, "Document_ID", issues):
        effective, expires = day(row["Effective_Date"]), day(row.get("Expiry_Date"))
        status, body = clean(row["Status"]).lower(), clean(row["Document_Text"])
        tags = tuple(t.strip().upper() for t in re.split("[/,;]", clean(row["Product_or_Supplier"])) if t.strip())
        expired = clean(row.get("Expiry_Date")) and (not expires or expires < cutoff)
        if status != "current" or not effective or effective > cutoff or expired or not tags or not body:
            issues.append(Issue(source, f"{uid} excluded. Check status ({status}), dates, scope or text."))
            continue
        yield Document(uid, clean(row["Document_Type"]), clean(row["Title"]), effective, tags, body, source)


def receipts(rows, cutoff, history, issues):
    for source, row, uid in unique_rows(rows, "PO_ID", issues):
        key, ordered = key_of(row), day(row["Order_Date"])
        supplier = clean(row["Supplier_ID"]).upper()
        if key not in history or not supplier or not ordered or ordered > cutoff or not valid_units(row):
            issues.append(Issue(source, f"{uid} excluded. Check site, supplier, units or date.", key if key in history else None))
            continue
        promised, actual = day(row["Promised_Date"]), day(row["Actual_Delivery_Date"])
        units, delivered = number(row["Ordered_Units"]), number(row["Delivered_Units"])
        cost = number(row["Unit_Cost_INR"], whole=False)
        status = clean(row["Delivery_Status"]).lower()
        completed = status.startswith("delivered")
        bad_date = not promised or promised < ordered or (actual and not ordered <= actual <= cutoff)
        missing_actual = not actual and (completed or delivered or clean(row["Actual_Delivery_Date"]))
        missing_units = delivered is None and (actual or clean(row["Delivered_Units"]))
        if bad_date or missing_actual or missing_units or not units or (delivered or 0) > units:
            issues.append(Issue(source, f"{uid} has ambiguous dates or units. Excluded.", key))
            status = "ambiguous"
        elif completed and delivered < units:
            issues.append(Issue(source, f"{uid} delivered {units - delivered} short. No confirmed balance.", key))
        elif not completed and status not in STATUSES:
            issues.append(Issue(source, f"{uid} has unknown status. Excluded.", key))
            status = "ambiguous"
        notice = clean(row["Supplier_Notice_Ref"]).upper()
        yield Receipt(uid, supplier, key, ordered, promised, actual, units, delivered, cost or None, status, notice, source)


def reconcile(history, orders, issues):
    """Flag disagreements between ledgers without adjusting reported stock."""
    totals = defaultdict(list)
    for po in orders:
        if po.actual and po.status != "ambiguous":
            totals[po.key, po.actual].append(po)
    for (key, when), items in totals.items():
        frame = history[key]
        if when not in frame.index:
            issues.append(Issue(items[0].source, f"No warehouse record for delivery on {when}.", key))
            continue
        booked = frame.at[when, "Units_Received"]
        total = sum(p.delivered for p in items)
        if pd.isna(booked) or total != booked:
            ids = ", ".join(p.id for p in items)
            count = "unknown" if pd.isna(booked) else int(booked)
            detail = f"{when} · {ids} record {total} units vs {count} received. Reconcile before adjusting stock."
            issues.append(Issue(frame.at[when, "source"], detail, key))


def validate(frames: dict[str, pd.DataFrame]) -> Dataset:
    raw = {name: frame.copy() for name, frame in frames.items()}
    for frame in raw.values():
        frame.index = pd.RangeIndex(2, len(frame) + 2, name="Excel row")
    issues = []
    cutoff, history = load_history(records(raw, HISTORY, issues), issues)
    docs = tuple(documents(records(raw, DOCS, issues), cutoff, issues))
    orders = tuple(receipts(records(raw, SUPPLY, issues), cutoff, history, issues))
    reconcile(history, orders, issues)
    return Dataset(cutoff, raw, history, orders, docs, tuple(issues))
