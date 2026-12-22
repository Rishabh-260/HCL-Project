"""Coordinate one snapshot and compare options only after projecting all sites."""

from dataclasses import dataclass, replace

import pandas as pd

from .decisions import Option, compare
from .evidence import applicable, priority
from .forecast import Forecast, backtest, forecast, scores
from .inventory import Projection, project
from .model import Document, Key, Scenario, Snapshot
from .supply import Review, arrivals, review

SUPPLY_MODES = ("confirmed", "promise", "early", "late")


@dataclass(frozen=True)
class Case:
    key: Key
    forecast: Forecast
    docs: tuple[Document, ...]
    reviews: tuple[Review, ...]
    evaluation: list
    supply_comparison: dict[str, Projection]
    blocked: str = ""
    baseline: Projection | None = None
    active: Projection | None = None
    alternative: Projection | None = None
    options: tuple[Option, ...] = ()
    recommendation: str = ""


@dataclass(frozen=True)
class Result:
    snapshot: Snapshot
    scenario: Scenario
    cases: tuple[Case, ...]
    evaluation: list

    @property
    def earliest(self):
        dates = (c.active.first.date for c in self.cases if c.active and c.active.first)
        return min(dates, default=None)

    @property
    def affected(self):
        return sum(c.active.total for c in self.cases if c.active)


def rank(case):
    p = case.active
    if p is None:
        return (4, case.key)
    if p.first:
        return (0 if p.missed_order else 1, p.first.date, -p.total, case.key)
    if p.breach:
        return (2, p.breach.date, -p.breach.buffer_gap, case.key)
    return (3, not bool(priority(case.docs)), p.minimum, case.key)


def plan_case(snapshot, scenario, key):
    frame = snapshot.data.history[key]
    fc = forecast(frame, snapshot.cutoff)
    docs = applicable(snapshot.data, key)
    orders = (p for p in snapshot.data.receipts if p.key == key)
    reviews = tuple(filter(None, (review(p, snapshot.cutoff, docs, scenario.supply) for p in orders)))
    evaluation = backtest(frame, snapshot.cutoff)
    stock = frame.Closing_Stock.get(snapshot.cutoff)
    reasons = []
    if not fc.days:
        reasons.append("Fewer than four observed order days this week.")
    if pd.isna(stock):
        reasons.append("No usable close at cutoff.")
    if reasons:
        return Case(key, fc, docs, reviews, evaluation, {}, blocked=" ".join(reasons))

    request = scenario.order if scenario.order and scenario.order.key == key else None
    days = snapshot.days
    schedules = {mode: arrivals(reviews, mode) for mode in SUPPLY_MODES}
    plans = {mode: project(days, int(stock), fc.days, supply, snapshot.reserve, request)
             for mode, supply in schedules.items()}
    baseline = plans["confirmed"]
    if request or snapshot.reserve is not None:
        baseline = project(days, int(stock), fc.days, schedules["confirmed"])
    alternative = None
    if request:
        other = "additional" if request.treatment == "included" else "included"
        alternative = project(days, int(stock), fc.days, schedules[scenario.supply],
                              snapshot.reserve, replace(request, treatment=other))
    return Case(key, fc, docs, reviews, evaluation, plans, baseline=baseline,
                active=plans[scenario.supply], alternative=alternative)


def analyze(snapshot: Snapshot, scenario=Scenario()) -> Result:
    order = scenario.order
    if order and (order.key not in snapshot.scope or order.due not in snapshot.days
                  or order.quantity <= 0 or order.treatment not in {"included", "additional"}):
        raise ValueError("Specify one positive priority quantity within the selected scope and horizon.")
    if scenario.supply not in SUPPLY_MODES:
        raise ValueError("Unknown receipt scenario.")

    cases = sorted((plan_case(snapshot, scenario, key) for key in snapshot.scope), key=rank)
    finished = []
    for case in cases:
        options, action = compare(case, cases, snapshot)
        finished.append(replace(case, options=options, recommendation=action))
    evaluation = scores([row for c in cases for row in c.evaluation])
    return Result(snapshot, scenario, tuple(finished), evaluation)
