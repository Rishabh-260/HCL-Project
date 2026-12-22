"""A recent-level order forecast and fixed, rolling-origin comparisons."""

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd
from sklearn.metrics import mean_absolute_error


@dataclass(frozen=True)
class Forecast:
    days: tuple[int, ...]
    count: int
    previous_count: int
    growth: float | None
    flagged: bool
    stockout_days: int


def _orders(frame, end, length):
    dates = [end - timedelta(days=i) for i in reversed(range(length))]
    return pd.to_numeric(frame["Customer_Orders"].reindex(dates), errors="coerce")


def _level(series):
    # Round cumulative totals, preserving the exact weekly sum for complete weeks.
    if series.count() < (len(series) + 1) // 2:
        return ()
    mean = series.mean()
    return tuple(round(mean * (i + 1)) - round(mean * i) for i in range(7))


def forecast(frame: pd.DataFrame, cutoff: date) -> Forecast:
    recent = _orders(frame, cutoff, 14)
    prior, current = recent.iloc[:7], recent.iloc[7:]
    growth = None
    if current.count() >= 4 and prior.count() >= 4 and prior.mean() > 0:
        growth = float(current.mean() / prior.mean() - 1)
    notes = frame["notes"].reindex(current.index)
    return Forecast(
        _level(current),
        int(current.count()),
        int(prior.count()),
        growth,
        bool(notes.str.contains("surge", case=False, na=False).any()),
        int((frame["Closing_Stock"].reindex(current.index) == 0).sum()),
    )


def backtest(frame, cutoff, weeks=4):
    """Same scorable days across methods. No orders after the origin enter training."""
    rows = []
    for block in reversed(range(weeks)):
        end = cutoff - timedelta(days=7 * block)
        origin = end - timedelta(days=7)
        history = _orders(frame, origin, 28)
        recent = history.iloc[-7:]
        level, slow = _level(recent), _level(history)
        actual = _orders(frame, end, 7)
        if not level or not slow:
            continue
        for i, (when, value) in enumerate(actual.items()):
            if pd.notna(value) and pd.notna(recent.iloc[i]):
                rows.append({"Origin": origin, "Day": when, "Orders": int(value),
                             "7-day mean": level[i], "28-day mean": slow[i], "Last weekday": int(recent.iloc[i])})
    return rows


def scores(rows):
    if not rows:
        return []
    df = pd.DataFrame(rows)
    total = df.Orders.sum()
    metrics = []
    for model in ["7-day mean", "28-day mean", "Last weekday"]:
        diff = df[model] - df.Orders
        wape = f"{100 * diff.abs().sum() / total:.1f}%" if total else "—"
        metrics.append({"Method": model, "Days": len(df), "MAE": round(mean_absolute_error(df.Orders, df[model]), 2),
                        "WAPE": wape, "Bias": round(float(diff.mean()), 2)})
    return metrics
