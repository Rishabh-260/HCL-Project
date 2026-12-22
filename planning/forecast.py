from collections import namedtuple
from dataclasses import dataclass
from datetime import timedelta
import pandas as pd
from lightgbm import LGBMRegressor
from sklearn.metrics import mean_absolute_error

Forecast = namedtuple("Forecast", "days count previous_count growth flagged stockout_days method")
Day = namedtuple("Day", "date opening received forecast priority demand closing unmet priority_miss buffer_gap")

def orders(frame, end, length):
    dates = pd.date_range(end=end, periods=length).date
    return pd.to_numeric(frame.Customer_Orders.reindex(dates), errors="coerce")

def level(series):
    if series.count() < len(series) / 2:
        return ()
    mean = series.mean()
    return tuple(round(mean * (i + 1)) - round(mean * i) for i in range(7))

def lightgbm_forecast(frame, cutoff):
    dates = pd.date_range(min(frame.index, default=cutoff), cutoff + timedelta(days=7)).date
    demand = pd.to_numeric(frame.Customer_Orders.reindex(dates), errors="coerce")
    demand.loc[demand.index > cutoff] = float("nan")
    recent = demand.rolling(7, min_periods=4).mean()
    longer = demand.rolling(28, min_periods=14).mean()
    weekday = pd.DatetimeIndex(dates).dayofweek
    lag_week = demand.shift(7)

    # Each row predicts one horizon using only orders available at its forecast origin.
    blocks, future = [], []
    for horizon in range(1, 8):
        rows = pd.DataFrame({
            "horizon": horizon, "weekday": weekday, "last_weekday": lag_week,
            "recent_mean": recent.shift(horizon), "monthly_mean": longer.shift(horizon),
            "last_order": demand.shift(horizon), "orders": demand,
        })
        blocks.append(rows.loc[:cutoff])
        future.append(rows.loc[[cutoff + timedelta(days=horizon)]])
    training = pd.concat(blocks).dropna(subset=["orders", "recent_mean"])
    if training.index.nunique() < 28:
        return ()
    features = training.columns.drop("orders")
    model = LGBMRegressor(n_estimators=80, learning_rate=0.05, num_leaves=7,
                          min_child_samples=20, n_jobs=1, random_state=0, verbosity=-1)
    model.fit(training[features], training.orders)
    return tuple(max(0, round(value)) for value in model.predict(pd.concat(future)[features]))

def forecast(frame, cutoff):
    history = orders(frame, cutoff, 14)
    prior, current = history.iloc[:7], history.iloc[7:]
    growth = None
    if min(current.count(), prior.count()) >= 4 and prior.mean() > 0:
        growth = current.mean() / prior.mean() - 1
    recent = frame.reindex(current.index)
    surge = recent.notes.str.contains("surge", case=False, na=False).any()
    baseline = level(current)
    predicted = lightgbm_forecast(frame, cutoff) if baseline else ()
    method = "LightGBM" if predicted else "7-day mean" if baseline else "Unavailable"
    return Forecast(predicted or baseline, current.count(), prior.count(), growth,
                    surge, recent.Closing_Stock.eq(0).sum(), method)

def backtest(frame, cutoff):
    rows = []
    for week in range(4, 0, -1):
        origin = cutoff - timedelta(weeks=week)
        history = orders(frame, origin, 28)
        recent = history.iloc[-7:]
        fast, slow = level(recent), level(history)
        if not fast or not slow:
            continue
        predicted = lightgbm_forecast(frame, origin)
        actual = orders(frame, origin + timedelta(days=7), 7)
        for i, (when, value) in enumerate(actual.items()):
            if pd.notna(value) and pd.notna(recent.iloc[i]):
                rows.append({"Origin": origin, "Day": when, "Orders": int(value),
                             "LightGBM": predicted[i] if predicted else None,
                             "7-day mean": fast[i], "28-day mean": slow[i],
                             "Last weekday": int(recent.iloc[i])})
    return rows

def scores(rows):
    if not rows:
        return []
    df = pd.DataFrame(rows)
    if df.LightGBM.notna().any():
        df = df.dropna(subset=["LightGBM"])
        methods = ["LightGBM"]
    else:
        methods = []
    total = df.Orders.sum()
    metrics = []
    for model in methods + ["7-day mean", "28-day mean", "Last weekday"]:
        diff = df[model] - df.Orders
        wape = f"{100 * diff.abs().sum() / total:.1f}%" if total else "—"
        metrics.append({"Method": model, "Days": len(df), "MAE": round(mean_absolute_error(df.Orders, df[model]), 2),
                        "WAPE": wape, "Bias": round(float(diff.mean()), 2)})
    return metrics

@dataclass(frozen=True)
class Projection:
    days: tuple
    reserve: int | None = None
    order: object = None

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
        remaining = [d for d in self.days if d.date >= due]
        if self.total or self.breach or self.order or not remaining or remaining[0].date != due:
            return None
        extra = min(d.closing for d in remaining) - (self.reserve or 0)
        return remaining[0].forecast + extra, extra

    def with_delivery(self, when, units):
        arrivals = {d.date: d.received for d in self.days}
        if when not in arrivals or not units:
            return self
        arrivals[when] += units
        demand = [d.forecast for d in self.days]
        return project(arrivals, self.days[0].opening, demand, arrivals, self.reserve, self.order)

def project(dates, opening, forecast, arrivals, reserve=None, order=None):
    if len(dates) != 7 or len(forecast) != 7:
        raise ValueError("Seven forecast days are required.")
    days = []
    for when, predicted in zip(dates, forecast):
        qty = order.quantity if order and order.due == when else 0
        demand = max(predicted, qty) if order and order.treatment == "included" else predicted + qty
        received = arrivals.get(when, 0)
        available = opening + received
        closing, unmet = max(0, available - demand), max(0, demand - available)
        gap = None if reserve is None else max(0, reserve - closing)
        days.append(Day(when, opening, received, predicted, qty, demand, closing, unmet, max(0, qty - available), gap))
        opening = closing
    return Projection(tuple(days), reserve, order)
