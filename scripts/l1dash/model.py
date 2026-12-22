"""Definitions and calculations. Pure functions: no network, no files. Every rule stated on the page lives here."""
import re
from statistics import median

from . import series as S

# Average senders a day over the last 30 complete UTC days.
ACTIVE_SENDERS = 100
SENSITIVITY = (50, 100, 1000)
WINDOW = 30
MIN_BLOCK_DAYS = 25          # block-read days needed in the last 30 before the block count replaces Builder Hub

ACTIVE, ZERO, NODATA = "active", "zero", "nodata"


# ---------------------------------------------------------------- series
def fill_known_zeros(rows, start, last_known):
    """Builder Hub omits days with no transactions. Its daily rows add up to its cumulative counter, so an absent
    day between two known days is a confirmed zero. Days after last_known stay absent: they are unknown."""
    if not rows:
        return {}
    return {d: float(rows.get(d, 0.0)) for d in S.day_range(start, last_known)}


def merge_tx(hub, routescan, scan, start, end):
    """Daily transactions for one chain and the source of each part.
    Order: Builder Hub, then the block count for days Builder Hub has not reported, then Routescan for older days."""
    out, used = {}, []
    if hub:
        last = max(hub)
        out.update(fill_known_zeros(hub, start, min(last, end)))
        used.append("Builder Hub")
    late = {d: float(v["tx"]) for d, v in scan.items() if d not in out and start <= d <= end}
    if late:
        out.update(late)
        used.append("block count")
    if routescan:
        old = fill_known_zeros(routescan, start, min(max(routescan), end))
        extra = {d: v for d, v in old.items() if d not in out}
        if extra:
            out.update(extra)
            used.append("Routescan")
    return dict(sorted(out.items())), used


def merge_senders(scan, hub, start, end):
    """Daily distinct senders. The block count comes first because it has one definition on every chain.

    Builder Hub can count more broadly, so an average must not mix the two: until blocks cover most of the last 30
    days, the last 60 days come from Builder Hub alone when it has them all."""
    out, used = {}, []
    a = {d: float(v["senders"]) for d, v in scan.items() if start <= d <= end}
    last30, last60 = (S.day_range(S.add_days(end, -n), end) for n in (WINDOW - 1, 2 * WINDOW - 1))
    newest = max(hub, default="")
    if newest >= last30[-3] and sum(d in a for d in last30) < MIN_BLOCK_DAYS and all(d in hub for d in last60 if d <= newest):
        a = {d: v for d, v in a.items() if d < last60[0] or d > newest}
    if a:
        out.update(a)
        used.append("blocks")
    extra = {d: v for d, v in hub.items() if d not in out and start <= d <= end}
    if extra:
        out.update(extra)
        used.append("hub")
    return dict(sorted(out.items())), used


def zero_where_no_tx(senders, tx):
    """A day with a confirmed count of zero transactions has zero senders."""
    out = dict(senders)
    for d, v in tx.items():
        if v == 0 and d not in out:
            out[d] = 0.0
    return dict(sorted(out.items()))


def known_sum(series, end, days):
    """(sum of known days, number of missing days) for the window that ends on `end`."""
    ds = S.day_range(S.add_days(end, -(days - 1)), end)
    have = [series[d] for d in ds if series.get(d) is not None]
    return (sum(have) if have else None), len(ds) - len(have)


def known_mean(series, end, days):
    s, miss = known_sum(series, end, days)
    return None if s is None else s / (days - miss)


# ---------------------------------------------------------------- states and tiers
def state_of(tx30, missing_days, days=WINDOW):
    """active: transactions seen. zero: every day was read and none had a transaction. nodata: anything else."""
    if tx30 is not None and tx30 > 0:
        return ACTIVE
    if tx30 == 0 and missing_days == 0:
        return ZERO
    return NODATA


def confirmed_mean(scan, end, days=WINDOW):
    """Lower bound of the daily average from blocks alone: a day that was not read counts as zero senders."""
    return sum(scan[d]["senders"] for d in S.day_range(S.add_days(end, -(days - 1)), end) if d in scan) / days


def tier_of(state, avg_senders, confirmed=None, threshold=ACTIVE_SENDERS):
    """`confirmed` is the lower bound from blocks. Without it, an average above the threshold is not enough."""
    if state == NODATA:
        return "No public data"
    if state == ZERO:
        return "Inactive"
    if avg_senders is None:
        return "Transactions seen, senders not read"
    if avg_senders < threshold:
        return "Low activity"
    return "Active" if (confirmed or 0) >= threshold else "Not confirmed"


def funnel(rows, l1_total, threshold=ACTIVE_SENDERS):
    """Counts of L1s only: rows marked legacy are left out. Every step is a subset of the one before it."""
    funded = [r for r in rows if not r["legacy"] and r["validators"] > 0]
    tx = [r for r in funded if r["state"] == ACTIVE]
    return {"l1s": l1_total, "with_validators": len(funded), "with_tx": len(tx),
            "with_users": sum(1 for r in tx if r["senders_min"] >= threshold),
            "unconfirmed": sum(1 for r in tx if r["senders_min"] < threshold and (r["senders30"] is None or r["senders30"] >= threshold)),
            "confirmed_zero": sum(1 for r in funded if r["state"] == ZERO),
            "no_data": sum(1 for r in funded if r["state"] == NODATA),
            "sensitivity": {str(t): sum(1 for r in tx if r["senders_min"] >= t) for t in SENSITIVITY}}


# ---------------------------------------------------------------- validators
def runway_days(balance_navax, price_navax_s):
    return balance_navax / (price_navax_s * 86400.0)


def validator_summary(validators, price_navax_s):
    """One L1's validators from the P-Chain -> counts, prepaid balance and runway at today's fee price."""
    funded = [int(v["remainingBalance"]) for v in validators if int(v["remainingBalance"]) > 0]
    days = sorted(runway_days(b, price_navax_s) for b in funded)
    return {"registered": len(validators), "validators": len(funded),
            "balance": sum(funded) / 1e9,
            "runway_min": days[0] if days else None, "runway_median": median(days) if days else None,
            "under7": sum(1 for d in days if d < 7), "under30": sum(1 for d in days if d < 30)}


def cohorts(conversions, rows):
    """L1s by conversion month and what their P-Chain and transaction records show today."""
    by_id = {r["subnet"]: r for r in rows if not r["legacy"]}
    out = {}
    for sid, day in conversions.items():
        e = out.setdefault(day[:7], {"converted": 0, "tx": 0, "zero": 0, "nodata": 0, "none": 0})
        e["converted"] += 1
        r = by_id.get(sid)
        if not r or r["validators"] == 0:
            e["none"] += 1
        else:
            e[{ACTIVE: "tx", ZERO: "zero", NODATA: "nodata"}[r["state"]]] += 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- concentration
def concentration(values):
    """{name: value} -> total and the share of the 1, 3 and 5 largest, in percent."""
    v = sorted((x for x in values.values() if x), reverse=True)
    t = sum(v)
    return {"total": t, **{f"top{n}": (sum(v[:n]) / t * 100 if t else None) for n in (1, 3, 5)}}


# ---------------------------------------------------------------- text
def clean_name(s, limit=40):
    """Names come from chain owners. Keep plain printable characters only; the page also escapes them."""
    s = re.sub(r"[^\w .:&()+'-]", "", str(s), flags=re.ASCII).strip()
    return s[:limit] or "Unnamed"


def word(p, up="rose", down="fell", flat="barely changed", eps=1.0):
    return flat if abs(p) < eps else (up if p > 0 else down)


def n0(v):
    return f"{v:,.0f}"


def findings(f, conc, rows, l1, c, fees):
    """Up to four sentences. Wording follows the data; each states what changed, never why."""
    gone = f["l1s"] - f["with_validators"]
    out = [f"{n0(gone)} of {n0(f['l1s'])} L1s ({gone / f['l1s'] * 100:.0f}%) have no active validator today. "
           f"Of the {f['with_validators']} that do, {f['no_data']} publish no activity data."]
    top = sorted((r for r in rows if not r["legacy"] and r["tx30"]), key=lambda r: -r["tx30"])
    if top:
        t = top[0]
        s = f"{t['name']} carried {conc['top1']:.0f}% of L1 transactions"
        if t["senders30"] is not None:
            s += f" from an average of {n0(t['senders30'])} senders a day"
        out.append(s + f". The top three L1s carried {conc['top3']:.0f}%.")
    if l1["change30"] is not None and c["change30"] is not None:
        a, b = l1["change30"], c["change30"]
        out.append(f"L1 transactions {word(a)}{pct_text(a)} against the 30 days before, while C-Chain transactions "
                   f"{word(b)}{pct_text(b)}. L1s now process {l1['tx30'] / c['tx30']:.1f}x the C-Chain count.")
    if fees["share_pct"] is not None:
        out.append(f"L1 validator fees burn {fees['rate_day']:.1f} AVAX a day at the current price. That is "
                   f"{fees['share_pct']:.1f}% of what the C-Chain burned on an average day in the last 30.")
    return out


def pct_text(p, eps=1.0):
    return "" if abs(p) < eps else f" {abs(p):.0f}%"
