"""Fetch, derive, validate, publish. Exit codes: 0 published, 1 error, 2 validation failed (last good data kept)."""
import csv
import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import median
from urllib.parse import urlparse

from . import model as M
from . import series as S
from .net import FetchError, rpc
from .sources import apis as A
from .sources import blockscan
from .validate import Report, diff_pct

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "cache")
ARCHIVE = os.path.join(DATA, "archive")
START = "2024-12-16"          # Avalanche9000 (ACP-77) activation day: the first day a subnet could become an L1
CCHAIN = "43114"
MAJOR_SHARE = 0.01            # a chain with at least this share of L1 transactions or senders may not be missing
MAX_LAG = 2                   # days the whole page may lag behind the last complete day before the run fails
SERIES = {"l1_tx": "L1 transactions", "l1_senders": "L1 senders", "c_tx": "C-Chain transactions",
          "c_senders": "C-Chain senders", "c_fees": "C-Chain fees", "gunz_tx": "GUNZ transactions"}
SCAN_BUDGET_S = 60 * int(os.environ.get("SCAN_MINUTES") or 60)   # per host: no older day is started after this
SCAN_GRACE_S = 1800           # per host: a read still open this long after the budget is dropped
RECENT_DAYS = 3               # days read first for every chain, before older gaps are filled


def log(*a):
    print(*a, flush=True)


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf8") as f:
        return json.load(f)


# ---------------------------------------------------------------- fetch
def scan_all(chains, lcd, now):
    """Read missing days for every chain with a public RPC. One thread per host. Returns (days by chain, errors)."""
    hosts = {}
    for c in chains:
        if c.get("rpc"):
            hosts.setdefault(urlparse(c["rpc"]).netloc, []).append(c)
    days, errors = {}, {}

    def run(group):
        # First the recent days of every chain on this host, light chains first. Older days only with the time left.
        t0 = time.time()
        group = sorted(group, key=lambda c: bool(c.get("dense")))
        for recent in (True, False):
            for c in group:
                left = SCAN_BUDGET_S - (time.time() - t0)
                if c["name"] in errors or (not recent and left <= 0):
                    continue
                try:
                    if recent:
                        got = int(rpc(c["rpc"], "eth_chainId", [], tries=3, timeout=30), 16)
                        A.need(got == c["chain_id"], f"RPC answers as chain {got}, expected {c['chain_id']}")
                    start = max(c["scan_from"], S.add_days(lcd, -(RECENT_DAYS - 1))) if recent else c["scan_from"]
                    blockscan.update(c, os.path.join(CACHE, "rpc"), start, lcd, log=log,
                                     budget_s=None if recent else min(left, c.get("budget_s", left)),
                                     deadline=t0 + SCAN_BUDGET_S + SCAN_GRACE_S)
                except Exception as e:  # noqa: BLE001 (a missing chain is judged later by its share)
                    errors[c["name"]] = f"{type(e).__name__}: {str(e)[:200]}"
                    log("scan failed", c["name"], errors[c["name"]])
        for c in group:
            days[str(c["chain_id"])] = blockscan.load(os.path.join(CACHE, "rpc"), c["chain_id"])

    with ThreadPoolExecutor(max(1, len(hosts))) as ex:
        list(ex.map(run, hosts.values()))
    return days, errors


def fetch(now, lcd, cfg):
    log("P-Chain and Builder Hub")
    d = {"overview": A.hub_overview(), "subnets": A.subnets(), "validators": A.l1_validators(),
         "categories": A.hub_categories(), "fee_price": A.fee_state(), "ops": A.hub_l1_ops(now.date().isoformat())}
    d["conversions"] = A.conversion_days(d["subnets"], os.path.join(CACHE, "l1_conversions.json"))
    ids = [str(c["chainId"]) for c in d["overview"]["chains"]]
    d["hub"] = A.hub_chains(ids)
    log("Routescan, prices")
    d["routescan"], d["blockscout"], d["soft_errors"] = {}, {}, {}
    for c in cfg:
        cid = str(c["chain_id"])
        try:
            if c.get("routescan"):
                d["routescan"][cid] = A.routescan_daily(cid, START, lcd)
            if c.get("blockscout"):
                d["blockscout"][cid] = A.blockscout_daily(c["blockscout"])
        except (FetchError, A.ShapeError) as e:
            d["soft_errors"][c["name"]] = str(e)[:200]
    d["routescan"][CCHAIN] = A.routescan_daily(CCHAIN, S.add_days(lcd, -34), lcd)
    d["routescan_cfee"] = A.routescan_daily(CCHAIN, S.add_days(lcd, -34), lcd, "dailytxnfee", "transactionFee_Eth")
    d["price"], d["price2"] = {}, {}
    for key, fn in (("price", A.coinbase_close), ("price2", A.kraken_close)):
        try:
            d[key] = fn()
        except (FetchError, A.ShapeError) as e:
            d["soft_errors"][fn.__name__] = str(e)[:200]
    log("P-Chain cross-check")
    funded = sorted({v["subnetId"] for v in d["validators"] if int(v["remainingBalance"]) > 0})
    d["rpc_validators"] = {s: A.subnet_validators(s) for s in funded}
    log("Block counts")
    d["scan"], d["scan_errors"] = scan_all(cfg, lcd, now)
    # The block counts take about an hour. A C-Chain series that was empty before them gets more chances now.
    try:
        A.fill_empty(d["hub"][CCHAIN], CCHAIN, waits=(0, 30, 90, 180))
    except FetchError as e:
        d["soft_errors"]["Builder Hub C-Chain series"] = str(e)[:200]
    log("ICM")
    d["icm_logs"] = icm_logs(lcd)
    return d


def icm_logs(lcd, days=30):
    """Teleporter messages on the C-Chain by counterpart, cached per day."""
    path = os.path.join(CACHE, "icm.json")
    cache = load_json(path, {})
    todo = [d for d in S.day_range(S.add_days(lcd, -(days - 1)), lcd) if d not in cache]
    edge = {}

    def at(d):
        if d not in edge:
            edge[d] = A.c_block_at(S.day_start_ts(d))
            time.sleep(0.55)
        return edge[d]

    try:
        for d in reversed(todo):
            cache[d] = A.c_teleporter_day(at(d), at(S.add_days(d, 1)))
            with open(path, "w", encoding="utf8", newline="\n") as f:
                json.dump(cache, f, separators=(",", ":"), sort_keys=True)
            log("icm", d, {k: sum(v.values()) for k, v in cache[d].items()})
    except (FetchError, A.ShapeError) as e:
        log("icm logs incomplete:", str(e)[:160])
    return cache


# ---------------------------------------------------------------- derive
def icm_series(hub_rows, published, logs, end):
    """ICM messages on the C-Chain per day: (received, sent, days taken from Builder Hub, days taken from contract logs).
    Order per day: Builder Hub now, then what this site already published, then the contract logs. A day that none of
    them has stays missing."""
    hub = {r["date"]: (float(r["incomingCount"]), float(r["outgoingCount"])) for r in hub_rows
           if r.get("incomingCount") is not None and r.get("outgoingCount") is not None}
    p = published or {}
    old = {x: (a, b) for x, a, b in zip(p.get("dates", []), p.get("in", []), p.get("out", [])) if a is not None and b is not None}
    own = {x: tuple(float(sum(v[k].values())) for k in ("in", "out")) for x, v in logs.items()}
    both = S.cut({**own, **old, **hub}, end)
    return ({x: v[0] for x, v in both.items()}, {x: v[1] for x, v in both.items()},
            {x for x in hub if x <= end}, {x for x in own if x <= end and x not in old and x not in hub})


def index_chains(d, cfg):
    """One record per chain: every chain Builder Hub lists plus any L1 with a funded validator it does not list."""
    by_bc, by_evm = {}, {}
    for s in d["subnets"]:
        for b in s["blockchains"]:
            by_bc[b["blockchainId"]] = (s, b)
            if b.get("evmChainId"):
                by_evm.setdefault(str(b["evmChainId"]), []).append((s, b))
    vals = {}
    for v in d["validators"]:
        vals.setdefault(v["subnetId"], []).append(v)
    conf = {str(c["chain_id"]): c for c in cfg}
    recs, seen, unmapped = [], set(), []

    def add(hub_id, name, s, b):
        evm = str(b.get("evmChainId") or "")
        c = conf.get(evm, {})
        cat = next((d["categories"][k] for k in (b["blockchainId"], s["subnetId"], evm) if k in d["categories"]), None)
        seen.add(s["subnetId"])
        recs.append({"hub_id": hub_id, "name": M.clean_name(c.get("name") or name), "evm": evm, "cfg": c,
                     "subnet": s["subnetId"], "blockchain": b["blockchainId"], "legacy": not s["isL1"],
                     "category": M.clean_name(cat) if cat else "Uncategorized",
                     "converted": d["conversions"].get(s["subnetId"]),
                     "vals": M.validator_summary(vals.get(s["subnetId"], []), d["fee_price"])})

    for h in d["overview"]["chains"]:
        i = str(h["chainId"])
        if i == CCHAIN:
            continue
        hit = by_bc.get(i)
        if not hit:
            c = by_evm.get(i, [])
            c = [x for x in c if x[0]["isL1"]] or c
            hit = c[0] if len(c) == 1 else None
        if hit:
            add(i, h["chainName"], *hit)
        else:
            unmapped.append(h["chainName"])
    smap = {s["subnetId"]: s for s in d["subnets"]}
    for sid, vs in vals.items():
        if sid not in seen and any(int(v["remainingBalance"]) > 0 for v in vs) and smap[sid]["blockchains"]:
            b = smap[sid]["blockchains"][0]
            add(None, b["blockchainName"], smap[sid], b)
    names = [r["name"] for r in recs]
    for r in recs:
        if names.count(r["name"]) > 1:
            r["name"] = f"{r['name']} ({r['subnet'][:5]})"
    return recs, unmapped


def attach_series(recs, d, lcd):
    for r in recs:
        cid, h = r["evm"], d["hub"].get(r["hub_id"] or "", {})
        hub_tx = S.cut(A.rows_to_map(h.get("txCount")), lcd, START)
        hub_snd = S.cut(A.rows_to_map(h.get("activeSenders")), lcd, START)
        scan = d["scan"].get(cid, {}) if r["cfg"] else {}
        r["hub_tx"], r["hub_senders"], r["scan"] = hub_tx, hub_snd, scan
        r["cum"] = A.rows_to_map(h.get("cumulativeTxCount"))
        r["hub_tx_all"] = A.rows_to_map(h.get("txCount"))
        r["tx"], r["tx_src"] = M.merge_tx(hub_tx, d["routescan"].get(cid, {}) if not hub_tx else {}, scan, START, lcd)
        snd, r["snd_src"] = M.merge_senders(scan, hub_snd, START, lcd)
        r["senders"] = M.zero_where_no_tx(snd, r["tx"])


def pick_end(recs, ctx, lcd):
    """The newest day on which the C-Chain and every major chain have transactions."""
    l1 = [r for r in recs if not r["legacy"] and r["tx"]]
    w = lambda r, k: M.known_sum(r[k], lcd, M.WINDOW)[0] or 0  # noqa: E731
    tt, ts = sum(w(r, "tx") for r in l1), sum(w(r, "senders") for r in l1)
    major = [r for r in l1 if w(r, "tx") >= MAJOR_SHARE * tt or w(r, "senders") >= MAJOR_SHARE * ts]
    for lag in range(MAX_LAG + 1):
        e = S.add_days(lcd, -lag)
        if e in ctx and all(e in r["tx"] for r in major):
            return e, major
    late = [r["name"] for r in major if S.add_days(lcd, -MAX_LAG) not in r["tx"]]
    raise FetchError(f"stale data: no common day in the last {MAX_LAG + 1} days (missing: {late or 'C-Chain'})")


def contiguous_from(s, end):
    d = end
    while S.add_days(d, -1) in s and d > START:
        d = S.add_days(d, -1)
    return d


def total(recs, key, start, end):
    """Daily total over chains, from known values only. `start` is chosen so that every major chain is complete."""
    return {d: sum(r[key].get(d) or 0.0 for r in recs) for d in S.day_range(start, end)}


def change(s, end, n):
    a, ma = M.known_sum(s, end, n)
    b, mb = M.known_sum(s, S.add_days(end, -n), n)
    return S.pct_change(a, b) if not ma and not mb else None


def active_count(recs, end):
    """L1s at or above the sender threshold in the window ending on `end`, confirmed from blocks. None when the count
    of some chain is not settled: it may be above the threshold, but its blocks were not read far enough."""
    n = 0
    for r in recs:
        if r["legacy"] or not r["tx"]:
            continue
        if M.confirmed_mean(r["scan"], end) >= M.ACTIVE_SENDERS:
            n += 1
            continue
        mean, miss = M.known_mean(r["senders"], end, M.WINDOW), M.known_sum(r["senders"], end, M.WINDOW)[1]
        if mean is None or mean >= M.ACTIVE_SENDERS or (miss and mean >= M.ACTIVE_SENDERS / 2):
            return None
    return n


def tx_per_sender(r, end):
    """Transactions divided by senders over the days on which both were read."""
    ds = [x for x in S.day_range(S.add_days(end, -(M.WINDOW - 1)), end) if x in r["tx"] and x in r["senders"]]
    n = sum(r["senders"][x] for x in ds)
    return sum(r["tx"][x] for x in ds) / n if n else None


def make_rows(recs, end, d):
    rows = []
    for r in recs:
        tx30, miss = M.known_sum(r["tx"], end, M.WINDOW) if r["tx"] else (None, M.WINDOW)
        snd = M.known_mean(r["senders"], end, M.WINDOW) if r["senders"] else None
        snd_miss = M.known_sum(r["senders"], end, M.WINDOW)[1] if r["senders"] else M.WINDOW
        st = M.state_of(tx30, miss)
        v = r["vals"]
        known = [x for x in r["tx"] if x <= end]
        rows.append({
            "name": r["name"], "id": r["evm"] or None, "subnet": r["subnet"], "legacy": r["legacy"],
            "category": r["category"], "converted": r["converted"], "state": st, "tier": M.tier_of(st, snd, M.confirmed_mean(r["scan"], end)),
            "tx30": tx30 if st != M.NODATA else None, "tx30_change": change(r["tx"], end, 30) if tx30 else None,
            "tx7_change": change(r["tx"], end, 7) if tx30 else None,
            "senders30": snd if st != M.NODATA else None,
            "senders_days": M.WINDOW - snd_miss, "senders_min": M.confirmed_mean(r["scan"], end),
            "tx_per_sender": tx_per_sender(r, end),
            "validators": v["validators"] if not r["legacy"] else r.get("legacy_validators", 0),
            "registered": v["registered"], "balance": v["balance"], "runway_min": v["runway_min"],
            "runway_median": v["runway_median"], "under7": v["under7"], "under30": v["under30"],
            "missing_days": miss if st != M.NODATA else None, "through": max(known) if known else None,
            "tx_source": r["tx_src"], "senders_source": r["snd_src"],
            "senders_from_hub": bool(snd is not None and not r["evm"] == "" and sum(
                r["senders"].get(x) is not None and r["senders"][x] == r["hub_senders"].get(x)
                and r["senders"][x] != (r["scan"].get(x) or {}).get("senders") for x in S.day_range(S.add_days(end, -29), end)) > M.WINDOW / 2), "second_source": None, "second_diff": None})
    return rows


# ---------------------------------------------------------------- validation
def second_reading(r, day, routescan, cache):
    """(confirmed, text) for one chain's transactions on one day: Routescan first, then the count from the chain's own
    blocks. Routescan leaves out days with no transaction, so only the blocks can confirm a zero."""
    value, other = r["tx"].get(day), routescan.get(day)
    if value is None:
        return False, f"{day} no value"
    if other is not None and diff_pct(other, value) < 2:
        return True, f"{day} Routescan {other:.0f}"
    url = r["cfg"].get("count_rpc")
    if not url:
        return False, f"{day} Routescan {other}"
    if day not in cache:
        try:
            cache[day] = blockscan.count_tx(url, day)
        except FetchError as e:
            return False, f"{day} blocks not read: {str(e)[:80]}"
    return diff_pct(cache[day], value) < 0.5, f"{day} blocks {cache[day]}"


def check_legacy_moves(rep, r, series, name, routescan, end):
    """A 10x move of a chain outside the L1 totals is accepted only when a second reading confirms both days."""
    moves = S.jumps(series)
    rep._add("gunz_tx_jumps", f"{name}: day-over-day moves above 10x", "warn" if moves else "pass",
             detail=f"{len(moves)} total; those of the last 30 days are checked one by one")
    path = os.path.join(CACHE, "block_tx.json")
    cache = load_json(path, {})
    own = cache.setdefault(r["evm"], {})
    for day, a, b in S.jumps(S.cut(series, end, S.add_days(end, -30)), 10.0, floor=1000):
        got = [second_reading(r, x, routescan, own) for x in (S.add_days(day, -1), day)]
        rep.require(f"jump_{r['name'].lower().replace(' ', '_')}_{day}", f"{r['name']} moved 10x on {day} and a second reading confirms both days",
                    all(ok for ok, _ in got), f"{a:.0f} to {b:.0f}; " + ", ".join(t for _, t in got))
    if own:
        dump(path, cache, separators=(",", ":"), sort_keys=True)


def validate(rep, d, recs, rows, end, lcd, major, prev, unmapped, series):
    days30 = S.day_range(S.add_days(end, -29), end)
    by = {r["name"]: r for r in recs}
    row = {r["name"]: r for r in rows}
    majors = {r["name"] for r in major}

    # What came back
    n = len(d["overview"]["chains"])
    was = (prev or {}).get("coverage", {}).get("hub_chains")
    rep.require("hub_chain_count", "Builder Hub returns as many chains as last time (drop of 10% or more fails)",
                n >= 0.9 * was if was else n >= 50, f"now {n}, last time {was}")
    l1s = sum(1 for s in d["subnets"] if s["isL1"])
    was = (prev or {}).get("funnel", {}).get("l1s")
    rep.require("l1_count_monotone", "The number of converted L1s never goes down", l1s >= (was or 1), f"now {l1s}, last time {was}")
    pub = sum(1 for r in rows if r["state"] != M.NODATA)
    was = (prev or {}).get("coverage", {}).get("public_chains")
    rep.require("public_chain_count", "Chains with public data (drop of 10% or more fails)", pub >= 0.9 * (was or 1), f"now {pub}, last time {was}")
    rep.require("mapping", "Every Builder Hub chain maps to one P-Chain subnet record", not unmapped, str(unmapped))
    rep.require("fresh", f"Data reaches one of the last {MAX_LAG + 1} complete UTC days", end >= S.add_days(lcd, -MAX_LAG), end)
    if end != lcd:
        rep._add("lag", "All major chains have the last complete day", "warn", detail=f"page ends {end}, last complete day {lcd}")

    # P-Chain: Data API against a node, for every L1 with a funded validator
    glacier = {r["subnet"]: r["vals"] for r in recs}
    node_n = node_b = 0
    bad = []
    for sid, vs in d["rpc_validators"].items():
        f = [int(v["balance"]) for v in vs if int(v.get("balance") or 0) > 0]
        node_n += len(f)
        node_b += sum(f) / 1e9
        if sid in glacier and len(f) != glacier[sid]["validators"]:
            bad.append(f"{sid[:8]} {glacier[sid]['validators']} vs {len(f)}")
    api_n = sum(r["vals"]["validators"] for r in recs if not r["legacy"])
    api_b = sum(r["vals"]["balance"] for r in recs if not r["legacy"])
    rep.reconcile("validators_vs_node", "Active L1 validators: Data API vs P-Chain node", api_n, node_n, 1.0)
    rep.reconcile("balance_vs_node", "Prepaid validator balance (AVAX): Data API vs P-Chain node", api_b, node_b, 1.0)
    if bad:
        rep._add("validators_per_l1", "Validator count per L1 matches the node", "warn", detail="; ".join(bad[:6]))
    rep.require("legacy_not_converted", "Chains marked legacy have no conversion on the P-Chain",
                all(not A.is_converted(r["subnet"]) for r in recs if r["legacy"]))
    sample = sorted(d["rpc_validators"])[:: max(1, len(d["rpc_validators"]) // 8)]
    rep.require("l1_converted_sample", "Sampled L1s have a conversion ID on the P-Chain", all(A.is_converted(s) for s in sample), f"{len(sample)} checked")
    conv = {}
    for x in d["conversions"].values():
        conv[x] = conv.get(x, 0) + 1
    ops = {x: v["convert"] for x, v in d["ops"].items() if x <= lcd}
    rep.reconcile("conversions_vs_ops", "Conversions in the last 30 days: Data API vs Builder Hub", sum(conv.get(x, 0) for x in ops), sum(ops.values()), 5.0, hard=False)

    # Transactions: a second source for every chain that has one
    def second(name, label, a, b, tol, hard):
        ds = [x for x in days30 if x in a and x in b]
        if not ds:
            return
        x, y = sum(a[q] for q in ds), sum(b[q] for q in ds)
        rep.reconcile(f"tx_{label.split()[0].lower()}_{name.lower().replace(' ', '_')}",
                      f"{name} transactions, {len(ds)} days: page vs {label}", x, y, tol, hard=hard)
        if name in row and row[name]["second_source"] is None:
            row[name]["second_source"], row[name]["second_diff"] = f"{label}, {len(ds)} days", round(diff_pct(x, y), 3)

    for r in recs:
        hard = r["name"] in majors
        scan = {x: float(v["tx"]) for x, v in r["scan"].items()}
        rs = d["routescan"].get(r["evm"], {})
        rs = M.fill_known_zeros(rs, S.add_days(end, -34), min(max(rs), end)) if rs else {}
        if r["hub_tx"] and scan:
            second(r["name"], "Block count", S.cut(M.fill_known_zeros(r["hub_tx"], START, max(r["hub_tx"])), end), scan, 0.5, hard)
        own = r["hub_tx"] and r["tx"] or scan      # never compare Routescan with days that came from Routescan
        if rs and own:
            second(r["name"], "Routescan", own, rs, 1.0, hard)
        if d["blockscout"].get(r["evm"]):
            second(r["name"], "Blockscout", r["tx"], d["blockscout"][r["evm"]], 1.0, hard)
        if r["hub_tx_all"] and r["cum"]:
            rep.reconcile(f"cum_{r['name'].lower().replace(' ', '_')}", f"{r['name']}: daily transactions add up to the all-time counter",
                          sum(r["hub_tx_all"].values()), r["cum"][max(r["cum"])], 0.1, hard=hard)
        both = [x for x in days30 if x in r["hub_senders"] and x in r["scan"]]
        if both and hard:
            rep.reconcile(f"senders_{r['name'].lower().replace(' ', '_')}", f"{r['name']} senders: block count vs Builder Hub's broader count",
                          sum(r["scan"][x]["senders"] for x in both), sum(r["hub_senders"][x] for x in both), 5.0, hard=False)

    c = series["c_tx"]
    rep.compare_series("cchain_tx", "C-Chain transactions per day: Builder Hub vs Routescan", c, d["routescan"][CCHAIN], days30, 1.0)
    rep.compare_series("cchain_fees", "C-Chain fees per day (AVAX): Builder Hub vs Routescan", series["c_fees"], d["routescan_cfee"], days30, 1.0)
    if d["price"] and d["price2"]:
        rep.compare_series("price", "AVAX daily close: Coinbase vs Kraken", d["price"], d["price2"], days30, 3.0)
    icm = {x: float(sum(v["in"].values())) for x, v in d["icm_logs"].items()}
    ds = [x for x in days30 if x in icm and x in series["icm_hub"]]      # never compare the logs with themselves
    if ds:
        rep.compare_series("icm_in", "ICM messages received on the C-Chain: Builder Hub vs contract logs", series["icm_in"], icm, ds, 2.0, hard=False)
    lost = [x for x in days30 if x not in series["icm_hub"]]
    if lost:
        rep._add("icm_source", "Builder Hub returned the ICM series for the last 30 days", "warn",
                 detail=f"{len(lost)} days missing; {sum(x in series['icm_own'] for x in lost)} counted from contract logs, "
                        f"{sum(x in series['icm_in'] and x not in series['icm_own'] for x in lost)} kept from earlier runs")

    # Sanity
    for k in ("l1_tx", "l1_senders", "c_tx", "c_senders", "c_fees", "gunz_tx"):
        rep.sanity_nonneg(k, series[k], SERIES[k])
        rep.require(f"{k}_no_gaps", f"{SERIES[k]}: no missing day", not S.gaps(series[k]), str(S.gaps(series[k])[:5]))
        if k not in ("l1_senders", "gunz_tx"):
            rep.flag_jumps(k, series[k], SERIES[k])
    old = next((r for r in recs if r["legacy"]), None)
    if old:
        check_legacy_moves(rep, old, series["gunz_tx"], SERIES["gunz_tx"], d["routescan"].get(old["evm"], {}), end)
    # A 10x move in the sender total is accepted only when the chain behind it was read block by block on both days.
    l1 = [r for r in recs if not r["legacy"] and r["senders"]]
    for day, a, b in S.jumps(S.cut(series["l1_senders"], end, S.add_days(end, -30))):
        y = S.add_days(day, -1)
        lead = max(l1, key=lambda r: abs((r["senders"].get(day) or 0) - (r["senders"].get(y) or 0)))
        rep.require(f"jump_l1_senders_{day}", f"L1 senders moved 10x on {day} and the block count of {lead['name']} confirms it",
                    day in lead["scan"] and y in lead["scan"], f"{a:.0f} to {b:.0f}")
    for r in major:
        s = S.cut(r["tx"], end, S.add_days(end, -30))
        for day, a, b in S.jumps(s, 10.0, floor=1000):
            seen = [x.get(day) for x in (d["routescan"].get(r["evm"], {}), {q: v["tx"] for q, v in r["scan"].items()})]
            ok = any(x is not None and diff_pct(x, r["tx"][day]) < 2 for x in seen)
            rep.require(f"jump_{r['name'].lower().replace(' ', '_')}_{day}", f"{r['name']} moved 10x on {day} and a second reading confirms it", ok, f"{a} to {b}")
    f = series["funnel"]
    rep.require("funnel_adds_up", "Funnel steps add up", f["with_validators"] == f["with_tx"] + f["confirmed_zero"] + f["no_data"]
                and f["l1s"] >= f["with_validators"] >= f["with_tx"] >= f["with_users"], str(f))
    rep.reconcile("rows_vs_total", "L1 table transactions add up to the L1 total",
                  sum(r["tx30"] or 0 for r in rows if not r["legacy"]), sum(series["l1_tx"][x] for x in days30), 0.0001)
    rep.require("cohorts_add_up", "Conversion cohorts add up to all L1s", sum(v["converted"] for v in series["cohorts"].values()) == l1s)

    # Notes, not failures
    for k, e in {**d["soft_errors"], **d["scan_errors"]}.items():
        rep._add(f"source_{k.lower().replace(' ', '_')}", f"{k}: source did not answer this run", "warn", detail=e)
    miss = {r["name"]: r["missing_days"] for r in rows if r["missing_days"] and not r["legacy"]}
    if miss:
        rep._add("missing_days", "Small chains with unread days in the last 30 (left out of totals, not counted as zero)", "warn", detail=str(miss))


# ---------------------------------------------------------------- archive (starts with the first run; nothing is backfilled)
def read_csv(name):
    p = os.path.join(ARCHIVE, name)
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf8") as f:
        return list(csv.DictReader(f))


def upsert(rows, new, date):
    return [r for r in rows if r["date"] != date] + [{k: ("" if v is None else str(v)) for k, v in r.items()} for r in new]


def change_since(archive, col, value, today, n):
    r = next((r for r in archive if r["date"] == S.add_days(today, -n)), None)
    return None if r is None else value - float(r[col])


# ---------------------------------------------------------------- build
def build(now):
    lcd = S.last_complete_day(now)
    today = now.date().isoformat()
    rep = Report(lcd)
    cfg = load_json(os.path.join(ROOT, "config", "chains.json"))["chains"]
    prev = load_json(os.path.join(DATA, "summary.json"))
    d = fetch(now, lcd, cfg)

    recs, unmapped = index_chains(d, cfg)
    legacy_ids = {r["hub_id"]: r for r in recs if r["legacy"]}
    for h in d["overview"]["chains"]:
        if str(h["chainId"]) in legacy_ids:
            legacy_ids[str(h["chainId"])]["legacy_validators"] = int(h["validatorCount"])
    attach_series(recs, d, lcd)
    c = d["hub"][CCHAIN]
    ctx, csend, cfees = (S.cut(A.rows_to_map(c.get(k)), lcd, START) for k in ("txCount", "activeSenders", "feesPaid"))
    A.need(ctx and csend and cfees, "chain-stats 43114: activity or fees missing")
    end, major = pick_end(recs, ctx, lcd)
    for r in recs:
        r["tx"], r["senders"] = S.cut(r["tx"], end), S.cut(r["senders"], end)
    ctx, csend, cfees = S.cut(ctx, end), S.cut(csend, end), S.cut(cfees, end)
    rows = make_rows(recs, end, d)
    l1 = [r for r in recs if not r["legacy"] and r["tx"]]

    # Totals. all: every L1 with public data. long: those with a full record since ACP-77.
    all_from = max(contiguous_from(r["tx"], end) for r in major)
    A.need(all_from <= S.add_days(end, -29), f"a large L1 has fewer than 30 readable days (complete only since {all_from})")
    need = S.add_days(end, -59)
    snd_out = [r["name"] for r in major if (not r["senders"] or end not in r["senders"] or contiguous_from(r["senders"], end) > need)]
    snd_set = [r for r in l1 if r["name"] not in snd_out]
    snd_from = max([contiguous_from(r["senders"], end) for r in major if r["name"] not in snd_out] + [START])
    short = [r["name"] for r in l1 if contiguous_from(r["tx"], end) > START and r in major]
    long_ = [r for r in l1 if contiguous_from(r["tx"], end) == START]
    l1_tx, l1_snd = total(l1, "tx", all_from, end), total(snd_set, "senders", snd_from, end)
    long_tx = total(long_, "tx", START, end)
    gunz = next((r for r in recs if r["legacy"]), None)

    funnel = M.funnel(rows, sum(1 for s in d["subnets"] if s["isL1"]))
    coh = M.cohorts(d["conversions"], rows)

    # Fees
    fee_l1 = A.rows_to_map(c.get("validatorFeesDaily"))
    A.need(fee_l1, "chain-stats 43114: validatorFeesDaily missing")
    fee_l1.pop(max(fee_l1))                 # the newest day in this feed is partial
    fee_l1 = S.cut(fee_l1, end, START)
    fee_end = max(fee_l1)
    price = d["price"] or d["price2"]
    A.need(price.get(end), "no AVAX price for the last day")
    nval = funnel_validators = sum(r["validators"] for r in rows if not r["legacy"])
    rate_day = nval * d["fee_price"] * 86400 / 1e9
    c_fee_avg = M.known_mean(cfees, end, 30)

    # ICM
    icm_in, icm_out, icm_hub, icm_own = icm_series(A.rows(c.get("icmMessages")), load_json(os.path.join(DATA, "icm.json")), d["icm_logs"], end)
    A.need(icm_in, "no ICM data from Builder Hub, earlier runs or contract logs")
    hexname = {A.blockchain_hex(b["blockchainId"]): next((r["name"] for r in recs if r["blockchain"] == b["blockchainId"]), M.clean_name(b["blockchainName"]))
               for s in d["subnets"] for b in s["blockchains"]}
    icm_days = [x for x in S.day_range(S.add_days(end, -29), end) if x in d["icm_logs"]]
    peers = {}
    for x in icm_days:
        for side in ("in", "out"):
            for h, k in d["icm_logs"][x][side].items():
                peers.setdefault(hexname.get(h, "Unknown chain"), {"in": 0, "out": 0})[side] += k

    # Headline numbers
    conc = {"tx": M.concentration({r["name"]: r["tx30"] for r in rows if not r["legacy"]}),
            "senders": M.concentration({r["name"]: (r["senders30"] or 0) * 30 for r in rows if not r["legacy"] and r["name"] not in snd_out})}
    p_end = S.add_days(end, -30)
    if all_from <= S.add_days(end, -59):
        conc["tx_prev"] = M.concentration({r["name"]: M.known_sum(r["tx"], p_end, 30)[0] for r in l1})
    l1k = {"tx30": sum(l1_tx[x] for x in S.day_range(S.add_days(end, -29), end)), "change30": change(l1_tx, end, 30),
           "tx7": M.known_sum(l1_tx, end, 7)[0], "change7": change(l1_tx, end, 7)}
    ck = {"tx30": M.known_sum(ctx, end, 30)[0], "change30": change(ctx, end, 30), "tx7": M.known_sum(ctx, end, 7)[0],
          "change7": change(ctx, end, 7), "senders30": M.known_mean(csend, end, 30), "fees30": M.known_sum(cfees, end, 30)[0]}
    act = {k: active_count(recs, S.add_days(end, -n)) for k, n in (("value", 0), ("ago7", 7), ("ago30", 30))}
    fees = {"rate_day": rate_day, "rate_day_usd": rate_day * price[end], "price_navax_s": d["fee_price"],
            "share_pct": rate_day / c_fee_avg * 100, "l1_through": fee_end, "l1_30d": M.known_sum(fee_l1, fee_end, 30)[0],
            "l1_change30": change(fee_l1, fee_end, 30), "l1_change7": change(fee_l1, fee_end, 7),
            "l1_total": sum(fee_l1.values()), "c_day": c_fee_avg, "avax_usd": price[end], "c_median": median(cfees[x] for x in S.day_range(S.add_days(end, -29), end)),
            "c_peak": max(((cfees[x], x) for x in S.day_range(S.add_days(end, -29), end)))}

    stamp = now.isoformat(timespec="seconds").replace("+00:00", "Z")
    net_arch = read_csv("network.csv")
    net_row = {"date": today, "taken_at": stamp, "subnets": len(d["subnets"]), "l1s": funnel["l1s"], "l1s_with_validators": funnel["with_validators"],
               "validators": nval, "registered": sum(r["registered"] for r in rows if not r["legacy"]),
               "balance_avax": round(sum(r["balance"] for r in rows if not r["legacy"]), 4),
               "fee_navax_s": d["fee_price"], "fee_avax_day": round(rate_day, 4)}
    kv = {"value": nval, "d7": change_since(net_arch, "validators", nval, today, 7),
          "d30": change_since(net_arch, "validators", nval, today, 30),
          "since": min([r["date"] for r in net_arch] + [today])}
    net_arch = upsert(net_arch, [net_row], today)
    val_arch = upsert(read_csv("validators.csv"), [
        {"date": today, "subnet": r["subnet"], "name": r["name"], "registered": r["registered"], "validators": r["validators"],
         "balance_avax": round(r["balance"], 6), "runway_min_days": None if r["runway_min"] is None else round(r["runway_min"], 3),
         "runway_median_days": None if r["runway_median"] is None else round(r["runway_median"], 3)}
        for r in sorted(rows, key=lambda r: r["subnet"]) if not r["legacy"]], today)
    ops = load_json(os.path.join(ARCHIVE, "l1_ops.json"), {})
    ops.update({x: v for x, v in d["ops"].items() if x <= lcd})
    ops = dict(sorted(ops.items()))

    series = {"l1_tx": l1_tx, "l1_senders": l1_snd, "c_tx": ctx, "c_senders": csend, "c_fees": cfees, "gunz_tx": gunz["tx"] if gunz else {},
              "icm_in": icm_in, "icm_hub": icm_hub, "icm_own": icm_own, "funnel": funnel, "cohorts": coh}
    validate(rep, d, recs, rows, end, lcd, major, prev, unmapped, series)

    dates = S.day_range(START, end)
    top = [r["name"] for r in sorted((r for r in rows if not r["legacy"] and r["tx30"]), key=lambda r: -r["tx30"])[:10]]
    rec = {r["name"]: r for r in recs}
    fd = S.day_range(START, end)
    last_ops = S.day_range(max(S.add_days(end, -29), min(ops)), end)
    public = [r for r in rows if r["state"] != M.NODATA and not r["legacy"]]
    rows.sort(key=lambda r: (-(r["tx30"] if r["tx30"] is not None else -1), r["name"].lower()))
    out = {
        "summary": {
            "generated_at": stamp, "end": end, "last_complete_day": lcd, "start": START, "funnel": funnel,
            "threshold": M.ACTIVE_SENDERS, "window": M.WINDOW,
            "findings": M.findings(funnel, conc["tx"], rows, l1k, ck, fees),
            "kpis": {"active": act, "l1_tx": l1k, "c": ck,
                     "senders": {"avg30": M.known_mean(l1_snd, end, 30), "change30": change(l1_snd, end, 30),
                                 "avg7": M.known_mean(l1_snd, end, 7), "change7": change(l1_snd, end, 7)},
                     "validators": kv, "fees": fees},
            "concentration": conc,
            "coverage": {"hub_chains": len(d["overview"]["chains"]), "subnets": len(d["subnets"]),
                         "public_chains": sum(1 for r in rows if r["state"] != M.NODATA), "public_l1s": len(public),
                         "funded_l1s": funnel["with_validators"], "l1_total_from": all_from, "senders_from": snd_from, "senders_left_out": snd_out,
                         "short_history": short, "long_history": len(long_),
                         "single_source": [r["name"] for r in public if r["tx30"] and not r["second_source"]]},
            "archive_from": kv["since"]},
        "chains": {"rows": rows, "top": top,
                   "daily": {"dates": dates[-365:], "tx": {n: S.to_columns({"v": rec[n]["tx"]}, dates[-365:])["v"] for n in top}}},
        "activity": S.to_columns({"l1_all": l1_tx, "l1_long": long_tx, "cchain": ctx, "gunz": gunz["tx"] if gunz else {},
                                  "l1_senders": l1_snd, "c_senders": csend}, dates),
        "fees": {**S.to_columns({"l1": fee_l1, "l1_usd": {x: v * price[x] for x, v in fee_l1.items() if x in price},
                                 "c": cfees, "c_usd": {x: v * price[x] for x, v in cfees.items() if x in price}}, fd), "l1_last": fee_end},
        "icm": {**S.to_columns({"in": icm_in, "out": icm_out}, [x for x in S.day_range(min(icm_in), end)]),
                "peers": sorted(({"name": k, **v} for k, v in peers.items()), key=lambda r: -(r["in"] + r["out"])), "peer_days": len(icm_days)},
        "validators": {"cohorts": {"months": list(coh), **{k: [v[k] for v in coh.values()] for k in ("converted", "tx", "zero", "nodata", "none")}},
                       "ops": {"dates": last_ops, **{k: [ops.get(x, {}).get(k) for x in last_ops] for k in ("register", "topUp", "disable", "setWeight", "convert")}},
                       "archive": [{"date": r["date"], "validators": int(r["validators"]), "balance": float(r["balance_avax"])} for r in net_arch],
                       "balance": net_row["balance_avax"], "registered": net_row["registered"]},
    }
    assert funnel_validators == nval
    return out, rep, {"network.csv": net_arch, "validators.csv": val_arch, "l1_ops.json": ops}


# ---------------------------------------------------------------- publish
def rounded(o):
    if isinstance(o, float):
        return round(o, 6) if abs(o) < 1e6 else round(o, 2)
    if isinstance(o, dict):
        return {k: rounded(v) for k, v in o.items()}
    return [rounded(v) for v in o] if isinstance(o, (list, tuple)) else o


def dump(path, obj, **kw):
    with open(path, "w", encoding="utf8", newline="\n") as f:
        json.dump(obj, f, allow_nan=False, **kw)
        f.write("\n")


def publish(out, rep, archive):
    """Write everything to a staging folder first, then move it into place. Called only after validation passed."""
    stage = os.path.join(DATA, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    os.makedirs(ARCHIVE, exist_ok=True)
    for name, obj in out.items():
        dump(os.path.join(stage, f"{name}.json"), rounded(obj), separators=(",", ":"))
    dump(os.path.join(stage, "validation.json"), rounded(rep.as_dict()), indent=1)
    for name in os.listdir(stage):
        os.replace(os.path.join(stage, name), os.path.join(DATA, name))
    os.rmdir(stage)
    for name, rows in archive.items():
        p = os.path.join(ARCHIVE, name)
        if name.endswith(".json"):
            dump(p, rows, indent=0)
            continue
        with open(p + ".tmp", "w", newline="", encoding="utf8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[-1]), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        os.replace(p + ".tmp", p)


def write_health(status, rep, err=None, end=None):
    p = os.path.join(DATA, "health.json")
    prev = load_json(p, {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    checks = rep.checks if rep else []
    ok = status == "ok"
    dump(p, {"status": status, "checked_at": now, "last_success": now if ok else prev.get("last_success"),
             "data_through": end if ok else prev.get("data_through"),
             "passed": sum(1 for c in checks if c["status"] == "pass"),
             "warnings": sum(1 for c in checks if c["status"] == "warn"),
             "failed_checks": [c for c in checks if c["status"] == "fail"], "error": err}, indent=1)


def main():
    t, rep = time.time(), None
    try:
        out, rep, archive = build(datetime.now(timezone.utc))
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        write_health("error", rep, f"{type(e).__name__}: {str(e)[:300]}")
        return 1
    rep.print()
    failed = os.path.join(DATA, "validation_failed.json")
    if rep.failed():
        log("validation failed: keeping the last good data")
        dump(failed, rounded(rep.as_dict()), indent=1)
        write_health("failed", rep)
        return 2
    publish(out, rep, archive)
    if os.path.exists(failed):
        os.remove(failed)
    write_health("ok", rep, end=out["summary"]["end"])
    log(f"ok in {time.time() - t:.0f}s, data through {out['summary']['end']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
