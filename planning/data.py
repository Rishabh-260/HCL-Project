"""Read the workbook once. Keep Excel row numbers and the original values for audit."""
from collections import defaultdict, namedtuple
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from math import isfinite
from pathlib import Path
from zipfile import ZipFile
import pandas as pd
from openpyxl import load_workbook
from planning.evidence import Document, Receipt, parse_documents, parse_receipts

BOOK = Path(__file__).resolve().parents[1] / "IIT_Supply_Chain_Hackathon_Dataset 1.xlsx"
HISTORY, SUPPLY, DOCS = "Demand_Inventory", "Supplier_Deliveries", "Operational_Documents"
FIELDS = ["Customer_Orders", "Units_Sold", "Opening_Stock", "Units_Received", "Closing_Stock"]
COLUMNS = {
    HISTORY: ["Date", "Product_ID", "Warehouse_ID", *FIELDS],
    SUPPLY: ("PO_ID Supplier_ID Product_ID Warehouse_ID Order_Date Promised_Date Actual_Delivery_Date "
             "Ordered_Units Delivered_Units Unit_Cost_INR Delivery_Status Supplier_Notice_Ref").split(),
    DOCS: "Document_ID Document_Type Title Effective_Date Product_or_Supplier Status Document_Text".split(),
}
Issue = namedtuple("Issue", "source detail key", defaults=[None])

@dataclass(frozen=True)
class Dataset:
    cutoff: date
    raw: dict
    history: dict
    receipts: tuple[Receipt, ...]
    documents: tuple[Document, ...]
    issues: tuple[Issue, ...]

def read_book(content):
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

def day(value):
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None

def number(value, whole=True):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if isfinite(n) and n >= 0 and (not whole or n.is_integer()):
        return int(n) if whole else n

def records(raw, sheet, flag):
    name = next((s for s in raw if s.strip().lower() == sheet.lower()), None)
    if name is None:
        if sheet == HISTORY:
            raise ValueError(f"Missing required sheet {sheet}.")
        flag(sheet, "Missing sheet. Evidence unavailable.")
        return
    table = raw[name].rename(columns=lambda c: str(c).strip()).dropna(how="all")
    table = table.astype(object).where(table.notna(), "")
    missing = set(COLUMNS[sheet]) - set(table.columns)
    if missing or table.columns.duplicated().any():
        raise ValueError(f"{name} has duplicate columns or missing fields {', '.join(sorted(missing))}.")
    if sheet != HISTORY:
        column = COLUMNS[sheet][0]
        ids = table[column].astype(str).str.strip().str.upper()
        invalid = ids.duplicated(keep=False) | ids.eq("")
        for i in ids[invalid].index:
            flag(f"{name}!{i}", f"Missing or duplicate {column} {ids[i]}. Excluded.")
        table = table.loc[~invalid]
    for i, row in table.to_dict("index").items():
        row = {k: v.strip() if isinstance(v, str) else v for k, v in row.items()}
        row["source"] = f"{name}!{i}"
        if sheet != DOCS:
            row["key"] = str(row["Product_ID"]).upper(), str(row["Warehouse_ID"]).upper()
            row["valid"] = str(row.get("UOM", row.get("Unit", ""))).lower() in {"", "unit", "units", "ea", "each"}
        if sheet == SUPPLY:
            row["price"] = number(row["Unit_Cost_INR"], whole=False)
            row["dates"] = tuple(day(row[c]) for c in ("Order_Date", "Promised_Date", "Actual_Delivery_Date"))
            row["units"] = number(row["Ordered_Units"]), number(row["Delivered_Units"])
        elif sheet == DOCS:
            row["dates"] = day(row["Effective_Date"]), day(row.get("Expiry_Date"))
        yield row

def load_history(rows, flag):
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        key, when = row["key"], day(row["Date"])
        if not all(key) or not when:
            flag(row["source"], "Invalid date, product or location. Excluded.")
            continue
        groups[key][when].append(row)
    if not groups:
        raise ValueError("No valid demand history.")
    cutoff = max(max(group) for group in groups.values())
    history = {}
    for key, group in groups.items():
        days, closes = {}, {}
        for when, entries in sorted(group.items()):
            if len(entries) > 1:
                flag(", ".join(r["source"] for r in entries), f"Duplicate records on {when}. Excluded.", key)
                continue
            row = entries[0]
            source = row["source"]
            if not row["valid"]:
                flag(source, "Unknown unit of measure. Values excluded.", key)
            orders, sold, opening, received, close = [number(row[c]) if row["valid"] else None for c in FIELDS]
            previous = closes.get(when - timedelta(days=1))
            if previous is not None and previous != opening:
                flag(source, "Opening differs from previous close.", key)
            if orders is None:
                flag(source, f"Missing orders on {when}. Excluded from means.", key)
            if received is None:
                flag(source, f"Unknown warehouse receipt on {when}.", key)
            if None in (opening, sold, close):
                flag(source, "Incomplete stock record. Verify close.", key)
            elif received is not None and opening + received - sold != close:
                flag(source, "Balance does not reconcile. Closing stock excluded.", key)
                close = None
            closes[when] = close
            days[when] = [orders, sold, opening, received, close, source, str(row.get("Notes", ""))]
        if cutoff not in days:
            flag(HISTORY, f"Stale or excluded close. Last row {max(days, default='unknown')}.", key)
        gaps = (cutoff - min(group)).days + 1 - len(days)
        if gaps:
            flag(HISTORY, f"{gaps} missing or excluded calendar days.", key)
        history[key] = pd.DataFrame.from_dict(days, orient="index", columns=[*FIELDS, "source", "notes"])
    return cutoff, history

def validate(frames):
    raw = {name: frame.copy() for name, frame in frames.items()}
    for frame in raw.values():
        frame.index = pd.RangeIndex(2, len(frame) + 2, name="Excel row")
    issues = []
    def flag(source, detail, key=None):
        issues.append(Issue(source, detail, key))

    cutoff, history = load_history(records(raw, HISTORY, flag), flag)
    docs = parse_documents(records(raw, DOCS, flag), cutoff, flag)
    orders = parse_receipts(records(raw, SUPPLY, flag), cutoff, history, flag)
    return Dataset(cutoff, raw, history, orders, docs, tuple(issues))
