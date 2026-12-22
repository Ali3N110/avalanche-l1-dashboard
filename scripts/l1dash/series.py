"""Daily series helpers. A series is a dict {'YYYY-MM-DD': value}. All dates are UTC days."""
from datetime import date, datetime, timedelta, timezone


def utc_day(ts):
    """Unix seconds (or ms) to UTC 'YYYY-MM-DD'."""
    ts = float(ts)
    if ts > 1e11:  # milliseconds
        ts /= 1000.0
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def day_start_ts(d):
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp())


def last_complete_day(now=None):
    """The most recent UTC day that has fully ended."""
    now = now or datetime.now(timezone.utc)
    return (now.date() - timedelta(days=1)).isoformat()


def day_range(a, b):
    d, e = date.fromisoformat(a), date.fromisoformat(b)
    out = []
    while d <= e:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def add_days(d, n):
    return (date.fromisoformat(d) + timedelta(days=n)).isoformat()


def cut(series, last_day, first_day=None):
    """Drop days after last_day (incomplete days) and optionally before first_day."""
    return {d: v for d, v in series.items() if d <= last_day and (first_day is None or d >= first_day)}


def gaps(series):
    if not series:
        return []
    ds = sorted(series)
    have = set(ds)
    return [d for d in day_range(ds[0], ds[-1]) if d not in have]


def fill_gaps(primary, secondary):
    """Fill missing days of primary from secondary. Returns (filled_series, list_of_filled_days, still_missing)."""
    out = dict(primary)
    filled, missing = [], []
    for d in gaps(primary):
        if d in secondary and secondary[d] is not None:
            out[d] = secondary[d]
            filled.append(d)
        else:
            missing.append(d)
    return out, filled, missing


def diff_cumulative(cum):
    """Daily increments from a cumulative series. The first day is dropped (no previous value).
    Days whose previous day is missing are dropped too, so a gap never becomes a multi-day jump."""
    out = {}
    ds = sorted(cum)
    for prev, cur in zip(ds, ds[1:]):
        if add_days(prev, 1) == cur:
            out[cur] = cum[cur] - cum[prev]
    return out


def cumulative(series, start=0.0):
    out, s = {}, start
    for d in sorted(series):
        s += series[d]
        out[d] = s
    return out


def iso_week_start(d):
    dd = date.fromisoformat(d)
    return (dd - timedelta(days=dd.weekday())).isoformat()


def weekly(series, how="sum"):
    """Aggregate to ISO weeks (Monday start). Only complete weeks (7 days present) are kept."""
    buckets = {}
    for d, v in series.items():
        if v is None:
            continue
        buckets.setdefault(iso_week_start(d), []).append((d, v))
    out = {}
    for wk, rows in buckets.items():
        if len(rows) != 7:
            continue
        vals = [v for _, v in sorted(rows)]
        out[wk] = sum(vals) if how == "sum" else (sum(vals) / 7 if how == "mean" else vals[-1])
    return dict(sorted(out.items()))


def window_sum(series, end, days):
    ds = day_range(add_days(end, -(days - 1)), end)
    vals = [series[d] for d in ds if series.get(d) is not None]
    return sum(vals) if len(vals) == days else None


def window_mean(series, end, days):
    s = window_sum(series, end, days)
    return None if s is None else s / days


def pct_change(new, old):
    if new is None or old in (None, 0):
        return None
    return (new - old) / abs(old) * 100.0


def ratio_of_sums(num, den, days_list):
    """sum(num)/sum(den) over the same days. Not the mean of daily ratios."""
    n = sum(num[d] for d in days_list)
    m = sum(den[d] for d in days_list)
    return n / m if m else None


def to_columns(series_map, dates):
    """{'tx': {d: v}, ...} -> {'dates': [...], 'tx': [...]} with None for missing days."""
    out = {"dates": list(dates)}
    for k, s in series_map.items():
        out[k] = [None if s.get(d) is None else round(s[d], 6) for d in dates]
    return out


def jumps(series, factor=10.0, floor=1.0):
    """Days where the value moves by more than factor x vs the previous day (ignoring tiny values)."""
    out = []
    ds = sorted(series)
    for a, b in zip(ds, ds[1:]):
        va, vb = series[a], series[b]
        if va is None or vb is None:
            continue
        if max(abs(va), abs(vb)) < floor:
            continue
        lo, hi = sorted([abs(va), abs(vb)])
        if lo == 0 or hi / lo > factor:
            out.append((b, va, vb))
    return out
