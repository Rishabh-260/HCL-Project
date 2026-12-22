"""Coordinate the same snapshot across forecasts, receipts and decisions.

Run the examples with python -m doctest planning/service.py.

>>> from planning.data import BOOK, read_book
>>> from planning.evidence import initial_scope
>>> data = read_book(BOOK.read_bytes())
>>> snap = Snapshot(data, initial_scope(data))
>>> base = analyze(snap)
>>> base.affected, base.earliest
(0, None)
>>> [c.active.days[-1].closing for c in base.cases]
[100, 1662]
>>> order = Commitment(("P101", "WH-WEST"), snap.days[5], 200)
>>> case = analyze(snap, Scenario(order=order)).cases[0]
>>> case.active.total, case.alternative.total, case.active.missed_order
(100, 58, 16)
>>> case.supply_comparison["early"].total
0
>>> case.baseline == base.cases[0].active
True
>>> case.active.with_delivery(snap.days[6], 100).missed_order
16
"""
from collections import Counter, namedtuple
from dataclasses import dataclass, replace
from datetime import date, timedelta
import pandas as pd
from planning.data import Dataset
from planning.decisions import compare
from planning.evidence import applicable, priority, review
from planning.forecast import Forecast, Projection, backtest, forecast, project, scores

MODES = {"confirmed": "Confirmed only", "promise": "PO promises", "early": "Delay · early bound", "late": "Delay · late bound"}

@dataclass(frozen=True)
class Commitment:
    key: tuple
    due: date
    quantity: int
    treatment: str = "additional"

@dataclass(frozen=True)
class Scenario:
    supply: str = "confirmed"
    order: Commitment | None = None

@dataclass(frozen=True)
class Snapshot:
    data: Dataset
    scope: tuple
    reserve: int | None = None

    def __post_init__(self):
        if not self.scope or len(set(self.scope)) != len(self.scope) or not set(self.scope) <= self.data.history.keys():
            raise ValueError("Select distinct, known product and warehouse pairs.")
        if self.reserve is not None and self.reserve < 0:
            raise ValueError("A reserve must be non-negative.")

    @property
    def cutoff(self):
        return self.data.cutoff

    @property
    def days(self):
        return tuple(self.cutoff + timedelta(days=i) for i in range(1, 8))

@dataclass
class Case:
    key: tuple
    docs: tuple
    reviews: tuple
    forecast: Forecast
    evaluation: list
    blocked: str = ""
    baseline: Projection | None = None
    active: Projection | None = None
    alternative: Projection | None = None
    supply_comparison: dict | None = None
    options: tuple = ()
    recommendation: str = ""

    def rank(self):
        p = self.active
        if not p:
            return (4, self.key)
        if p.first:
            return (0 if p.missed_order else 1, p.first.date, -p.total, self.key)
        if p.breach:
            return (2, p.breach.date, -p.breach.buffer_gap, self.key)
        return (3, not bool(priority(self.docs)), p.minimum, self.key)

Result = namedtuple("Result", "snapshot scenario cases earliest affected evaluation")

def plan_case(snap, scenario, key):
    frame = snap.data.history[key]
    docs = applicable(snap.data, key)
    orders = (p for p in snap.data.receipts if p.key == key)
    reviews = tuple(r for po in orders if (r := review(po, snap.cutoff, docs, scenario.supply)))
    case = Case(key, docs, reviews, forecast(frame, snap.cutoff), backtest(frame, snap.cutoff))
    stock = frame.Closing_Stock.get(snap.cutoff)
    if not case.forecast.days:
        case.blocked = "Fewer than four observed order days. "
    if pd.isna(stock):
        case.blocked += "No usable close at cutoff."
    if case.blocked:
        return case

    schedules = {mode: Counter() for mode in MODES}
    for item in reviews:
        for mode, day in item.dates.items():
            schedules[mode][day] += item.po.remaining
    order = scenario.order if scenario.order and scenario.order.key == key else None
    inputs = snap.days, int(stock), case.forecast.days
    case.supply_comparison = {m: project(*inputs, arrivals, snap.reserve, order) for m, arrivals in schedules.items()}
    case.baseline = case.supply_comparison["confirmed"]
    if order or snap.reserve is not None:
        case.baseline = project(*inputs, schedules["confirmed"])
    case.active = case.supply_comparison[scenario.supply]
    if order:
        other = "additional" if order.treatment == "included" else "included"
        case.alternative = project(*inputs, schedules[scenario.supply], snap.reserve, replace(order, treatment=other))
    return case

def analyze(snapshot, scenario=Scenario()):
    order = scenario.order
    if scenario.supply not in MODES:
        raise ValueError("Unknown supply scenario.")
    if order and (order.key not in snapshot.scope or order.due not in snapshot.days
                  or order.quantity <= 0 or order.treatment not in {"included", "additional"}):
        raise ValueError("Specify a valid priority order in scope and within the seven-day horizon.")
    cases = sorted((plan_case(snapshot, scenario, key) for key in snapshot.scope), key=Case.rank)
    for case in cases:
        case.options, case.recommendation = compare(case, cases, snapshot)
    plans = [c.active for c in cases if c.active]
    first = min((p.first.date for p in plans if p.first), default=None)
    evaluation = scores([row for c in cases for row in c.evaluation])
    return Result(snapshot, scenario, tuple(cases), first, sum(p.total for p in plans), evaluation)
