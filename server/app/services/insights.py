import math
from datetime import date, datetime, timedelta

import psycopg

from app.mpesa.parser import SPENDING_TYPES

MIN_HISTORY_DAYS = 14
TRAIN_HISTORY_DAYS = 180
BACKTEST_FOLDS = 5
CAP_QUANTILE = 0.97
ALLOWED_HORIZONS = (7, 14, 30)
MAD_FLAG_THRESHOLD = 3.5
ANOMALY_WINDOW_DAYS = 90
ANOMALY_LIMIT = 5


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _sample_std(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = _mean(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _cap(series: list[float]) -> float:
    positive = [v for v in series if v > 0]
    if len(positive) < 10:
        return max(series) if series else 0.0
    return _quantile(positive, CAP_QUANTILE)


def _ewm_level(series: list[float], halflife: float = 21.0) -> float:
    alpha = 1 - math.exp(math.log(0.5) / halflife)
    level = series[0]
    for value in series[1:]:
        level = (1 - alpha) * level + alpha * value
    return level


def _stat_predict(history: list[float], last_day: date, horizon: int) -> list[float]:
    cap = _cap(history)
    capped = [min(v, cap) for v in history]
    level = _ewm_level(capped)
    recent = capped[-84:]
    overall = _mean(recent)
    if overall > 0:
        buckets: dict[int, list[float]] = {}
        for offset, value in enumerate(reversed(recent)):
            weekday = (last_day - timedelta(days=offset)).weekday()
            buckets.setdefault(weekday, []).append(value)
        raw = [(_mean(buckets[d]) if d in buckets else overall) / overall for d in range(7)]
        factors = [1 + 0.6 * (r - 1) for r in raw]
        scale = _mean(factors)
        factors = [f / scale for f in factors]
    else:
        factors = [1.0] * 7
    tail = _mean([max(v - cap, 0.0) for v in history[-TRAIN_HISTORY_DAYS:]])
    return [
        level * factors[(last_day + timedelta(days=step)).weekday()] + tail
        for step in range(1, horizon + 1)
    ]


def _backtest(daily: list[float], last_day: date) -> dict:
    n = len(daily)
    error = 0.0
    actuals = 0.0
    folds = 0
    for k in range(1, BACKTEST_FOLDS + 1):
        origin = n - 7 * k
        if origin < MIN_HISTORY_DAYS:
            break
        history = daily[:origin]
        history_last = last_day - timedelta(days=n - origin)
        actual = sum(daily[origin:origin + 7])
        predicted = sum(_stat_predict(history, history_last, 7))
        error += abs(predicted - actual)
        actuals += actual
        folds += 1
    if folds == 0 or actuals <= 0:
        return {"folds": 0, "error_pct": None}
    return {"folds": folds, "error_pct": error / actuals * 100}


def _error_distribution(daily: list[float], last_day: date, horizon: int) -> dict:
    n = len(daily)
    ratios: list[float] = []
    residuals: list[float] = []
    for origin in range(max(MIN_HISTORY_DAYS, 28), n, 2):
        history = daily[:origin]
        history_last = last_day - timedelta(days=n - origin)
        first = _stat_predict(history, history_last, 1)[0]
        residuals.append(daily[origin] - first)
        if origin + horizon <= n:
            total = sum(_stat_predict(history, history_last, horizon))
            if total > 0:
                ratios.append(sum(daily[origin:origin + horizon]) / total)
    out: dict = {"ratio": None, "daily_lo": None, "daily_hi": None}
    if len(ratios) >= 8:
        out["ratio"] = (_quantile(ratios, 0.10), _quantile(ratios, 0.90))
    if len(residuals) >= 20:
        out["daily_lo"] = _quantile(residuals, 0.10)
        out["daily_hi"] = _quantile(residuals, 0.90)
    return out


def _classify_trend(forecast_avg: float, recent_avg: float) -> str:
    if recent_avg <= 0:
        return "Stable" if forecast_avg <= 0 else "Increasing"
    change = (forecast_avg - recent_avg) / recent_avg * 100
    if change > 10:
        return "Increasing"
    if change < -10:
        return "Decreasing"
    return "Stable"


def _classify_risk(forecast_avg: float, baseline: float, weekly_cv: float) -> str:
    if baseline <= 0:
        return "Low"
    overshoot = (forecast_avg - baseline) / baseline * 100
    if overshoot > 25 or weekly_cv > 1.0:
        return "High"
    if overshoot > 10 or weekly_cv > 0.6:
        return "Moderate"
    return "Low"


def _weekly_cv(daily: list[float], last_day: date) -> float:
    totals: dict[date, float] = {}
    first_day = last_day - timedelta(days=len(daily) - 1)
    for offset, value in enumerate(daily):
        day = first_day + timedelta(days=offset)
        week_end = day + timedelta(days=6 - day.weekday())
        totals[week_end] = totals.get(week_end, 0.0) + value
    weekly = [totals[key] for key in sorted(totals)]
    if len(daily) >= 35:
        weekly = weekly[:-1]
    if len(weekly) >= 3 and _mean(weekly) > 0:
        return _sample_std(weekly) / _mean(weekly)
    return 0.0


def daily_spend_history(conn: psycopg.Connection, today_start: datetime) -> tuple[list[float], date | None]:
    rows = conn.execute(
        "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS day, sum(amount) AS total "
        "FROM transactions WHERE type = ANY(%s) AND occurred_at < %s GROUP BY day ORDER BY day",
        (list(SPENDING_TYPES), today_start),
    ).fetchall()
    if not rows:
        return [], None
    yesterday = (today_start - timedelta(days=1)).date()
    first = max(rows[0]["day"], yesterday - timedelta(days=TRAIN_HISTORY_DAYS - 1))
    totals = {row["day"]: float(row["total"]) for row in rows}
    span = (yesterday - first).days + 1
    if span <= 0:
        return [], None
    return [totals.get(first + timedelta(days=i), 0.0) for i in range(span)], yesterday


def forecast(daily: list[float], last_day: date | None, horizon: int) -> dict:
    if horizon not in ALLOWED_HORIZONS:
        raise ValueError("unsupported horizon")
    if last_day is None or len(daily) < MIN_HISTORY_DAYS:
        return {"sufficient": False, "history_days": len(daily), "min_days": MIN_HISTORY_DAYS}
    daily = daily[-TRAIN_HISTORY_DAYS:]
    backtest = _backtest(daily, last_day)
    future = _stat_predict(daily, last_day, horizon)
    errors = _error_distribution(daily, last_day, horizon)
    total = sum(future)
    if errors["ratio"] is None:
        spread = _sample_std(daily) * math.sqrt(horizon)
        lower, upper = max(0.0, total - 1.28 * spread), total + 1.28 * spread
    else:
        lower, upper = total * errors["ratio"][0], total * max(errors["ratio"][1], 1.0)
    average = total / horizon
    recent_average = _mean(daily[-28:])
    baseline = _mean(daily[-90:])
    error_pct = backtest["error_pct"]
    if error_pct is None or backtest["folds"] < 3 or len(daily) < 28:
        confidence = "Low"
    else:
        confidence = "High" if error_pct <= 25 else "Medium" if error_pct <= 45 else "Low"
    return {
        "sufficient": True,
        "history_days": len(daily),
        "horizon": horizon,
        "total": round(total, 2),
        "lower": round(lower, 2),
        "upper": round(upper, 2),
        "average": round(average, 2),
        "recent_average": round(recent_average, 2),
        "trend": _classify_trend(average, recent_average),
        "risk": _classify_risk(average, baseline, _weekly_cv(daily, last_day)),
        "confidence": confidence,
        "error_pct": None if error_pct is None else round(error_pct, 1),
    }


def unusual_payments(conn: psycopg.Connection, since: datetime) -> list[dict]:
    return list(conn.execute(
        "WITH s AS ("
        "SELECT occurred_at, counterparty, category, amount::float8 AS amount FROM transactions "
        "WHERE type = ANY(%s)), "
        "med AS (SELECT category, percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) AS median "
        "FROM s GROUP BY category), "
        "dev AS (SELECT s.*, m.median, abs(s.amount - m.median) AS dev FROM s JOIN med m USING (category)), "
        "spread AS (SELECT category, percentile_cont(0.5) WITHIN GROUP (ORDER BY dev) AS mad, avg(dev) AS mean_ad "
        "FROM dev GROUP BY category), "
        "scored AS (SELECT d.occurred_at, d.counterparty, d.category, d.amount, d.median, "
        "CASE WHEN a.mad > 0 THEN 0.6745 * d.dev / a.mad "
        "WHEN a.mean_ad > 0 THEN d.dev / (1.253314 * a.mean_ad) ELSE 0 END AS score "
        "FROM dev d JOIN spread a USING (category) WHERE d.amount >= d.median) "
        "SELECT occurred_at, counterparty, category, amount, median, score FROM scored "
        "WHERE score > %s AND occurred_at >= %s ORDER BY score DESC, occurred_at DESC LIMIT %s",
        (list(SPENDING_TYPES), MAD_FLAG_THRESHOLD, since, ANOMALY_LIMIT),
    ).fetchall())
