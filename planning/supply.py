from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from .evidence import terms, unique_term
from .model import Receipt


@dataclass(frozen=True)
class Review:
    po: Receipt
    cutoff: date
    mode: str
    delay: tuple[date, date] | None
    warnings: tuple[str, ...]

    def arrival(self, mode):
        if self.po.status == "ambiguous":
            return None
        if self.delay and mode in ("early", "late"):
            when = self.delay[0] if mode == "early" else self.delay[1]
        elif mode == "promise" or self.po.status == "confirmed":
            when = self.po.promised
        else:
            return None
        return when if when > self.cutoff else None

    @property
    def counted_on(self):
        return self.arrival(self.mode)


def review(po, cutoff, docs, mode):
    if po.status == "ambiguous":
        return Review(po, cutoff, mode, None, ("Ambiguous dates or quantities. Excluded.",))
    if po.status in {"cancelled", "canceled"} or po.status.startswith("delivered") or not po.remaining:
        return None

    alerts = []
    relevant = [d for d in docs if po.supplier in d.tags]
    if po.notice and not any(d.id == po.notice for d in relevant):
        alerts.append(f"{po.notice} is unavailable, inactive or out of scope.")
    if po.status != "confirmed":
        alerts.append("Verify arrival and outstanding units.")
    if po.promised <= cutoff:
        alerts.append("Promise has passed. Reconcile before counting.")

    matches = terms(relevant, r"delay(?:ed)? (?:by )?(\w+) to (\w+) days")
    bounds = unique_term(matches)
    window = None
    if bounds and bounds[0] <= bounds[1]:
        window = tuple(po.promised + timedelta(days=n) for n in bounds)
        alerts.append(f"{matches[0][0].id} puts the PO date at risk. Delay is provisional.")
    elif matches:
        alerts.append("Conflicting delay windows. Confirm timing.")
    for d in relevant:
        if "not confirmed a firm" in d.body.lower():
            alerts.append(f"{d.id} gives no firm recovery date.")
    return Review(po, cutoff, mode, window, tuple(alerts))


def arrivals(reviews, mode):
    units = Counter()
    for item in reviews:
        if when := item.arrival(mode):
            units[when] += item.po.remaining
    return units
