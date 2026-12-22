"""Synthetic inputs, isolated from any workbook."""

from datetime import date, timedelta

import pandas as pd

from .data import COLUMNS, DOCS, HISTORY, SUPPLY, validate


def demonstration():
    cutoff = date(2026, 4, 13)
    history = []
    for site, stock, rate in [("DEMO-A", 65, 16), ("DEMO-B", 320, 10)]:
        for age in range(63):
            units = rate + age % 3 - 1
            when = cutoff - timedelta(days=age)
            history.append([when, "DEMO-1", site, units, units, stock + units, 0, stock])
            stock += units

    supply = [["EX-PO", "EX-S", "DEMO-1", "DEMO-A", cutoff - timedelta(days=5),
               cutoff + timedelta(days=2), None, 60, None, 15, "Open", "EX-1"]]
    docs = [
        ["EX-1", "Supplier Notice", "Disruption", cutoff, "DEMO-1 / EX-S", "Current",
         "Shipments may be delayed by 4 to 6 days. No revised date is confirmed."],
        ["EX-2", "Policy", "Transfer rule", cutoff, "ALL", "Current",
         "Inter-warehouse transfers normally require three calendar days. Approval is required."],
        ["EX-3", "Operations Memo", "Priority order", cutoff, "DEMO-1", "Current",
         "A priority customer order is due within seven days."],
    ]
    rows = {HISTORY: history, SUPPLY: supply, DOCS: docs}
    return validate({sheet: pd.DataFrame(data, columns=COLUMNS[sheet].split()) for sheet, data in rows.items()})
