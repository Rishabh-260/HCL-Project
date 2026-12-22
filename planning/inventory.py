"""Daily service on the due date. Late stock cannot undo a recorded miss."""

from dataclasses import dataclass
from datetime import date

from .model import Commitment


@dataclass(frozen=True)
class Day:
    date: date
    opening: int
    received: int
    forecast: int
    priority: int
    demand: int
    closing: int
    unmet: int
    priority_miss: int
    buffer_gap: int | None


@dataclass(frozen=True)
class Projection:
    days: tuple[Day, ...]
    reserve: int | None = None
    order: Commitment | None = None

    @property
    def first(self):
        return next((d for d in self.days if d.unmet), None)

    @property
    def breach(self):
        return next((d for d in self.days if d.buffer_gap), None)

    @property
    def total(self):
        return sum(d.unmet for d in self.days)

    @property
    def missed_order(self):
        return sum(d.priority_miss for d in self.days)

    @property
    def minimum(self):
        return min(self.days[0].opening, min(d.closing for d in self.days))

    def order_limits(self, due):
        """Largest included and extra orders that preserve service through day seven."""
        if self.total or self.breach or self.order:
            return None
        remaining = [d for d in self.days if d.date >= due]
        if not remaining or remaining[0].date != due:
            return None
        extra = min(d.closing for d in remaining) - (self.reserve or 0)
        return remaining[0].forecast + extra, extra

    def with_delivery(self, when, units):
        arrivals = {d.date: d.received for d in self.days}
        if when not in arrivals or not units:
            return self
        arrivals[when] += units
        forecast = [d.forecast for d in self.days]
        return project(tuple(arrivals), self.days[0].opening, forecast, arrivals, self.reserve, self.order)


def project(dates, opening, forecast, arrivals, reserve=None, order: Commitment | None = None):
    if len(dates) != 7 or len(forecast) != 7:
        raise ValueError("Seven forecast days are required.")
    days = []
    for when, predicted in zip(dates, forecast):
        quantity = order.quantity if order and order.due == when else 0
        demand = max(predicted, quantity) if order and order.treatment == "included" else predicted + quantity
        received = arrivals.get(when, 0)
        available = opening + received
        closing = max(0, available - demand)
        unmet = max(0, demand - available)
        priority_miss = max(0, quantity - available)
        gap = None if reserve is None else max(0, reserve - closing)
        days.append(Day(when, opening, received, predicted, quantity, demand, closing, unmet, priority_miss, gap))
        opening = closing
    return Projection(tuple(days), reserve, order)
