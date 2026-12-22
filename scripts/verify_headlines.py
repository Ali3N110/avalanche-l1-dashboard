"""Compare the published headline numbers with fresh direct queries, through a second code path.

Uses only urllib and its own arithmetic; it does not import the pipeline. Reads the live page data by default.

Usage: python scripts/verify_headlines.py [--data URL_OR_FOLDER]
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import date, timedelta

LIVE = "https://ali3n110.github.io/avalanche-l1-dashboard/data"
ROUTESCAN = "https://api.routescan.io/v2/network/mainnet/evm/{}/etherscan/api?module=stats&action={}&startdate={}&enddate={}&sort=asc"
GLACIER = "https://glacier-api.avax.network/v1/networks/mainnet"
P_NODE = "https://avalanche-p-chain-rpc.publicnode.com"
HUB = "https://build.avax.network/api/chain-stats/{}?metrics={}&timeRange=all"


def get(url, body=None):
    for n in range(4):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                         headers={"User-Agent": "Mozilla/5.0 (compatible; l1-stats-pipeline/1.0)", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.loads(r.read())
        except Exception:  # noqa: BLE001
            if n == 3:
                raise
            time.sleep(3 * (n + 1))


def published(base, name):
    if base.startswith("http"):
        return get(f"{base}/{name}.json?t={int(time.time())}")
    with open(os.path.join(base, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def pages(path, key):
    out, tok = [], ""
    while True:
        j = get(f"{GLACIER}/{path}?pageSize=100" + (f"&pageToken={tok}" if tok else ""))
        out += j[key]
        tok = j.get("nextPageToken")
        if not tok:
            return out


def hub(chain, metric):
    """{day: value}, whatever wrapper the answer uses."""
    o = get(HUB.format(chain, metric))[metric]
    while isinstance(o, dict):
        o = o["data"] if isinstance(o.get("data"), list) else o["daily"]
    return {r["date"]: float(r["value"]) for r in o if r.get("value") is not None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=LIVE)
    base = ap.parse_args().data
    s, chains = published(base, "summary"), {r["name"]: r for r in published(base, "chains")["rows"]}
    end = date.fromisoformat(s["end"])
    d0, d1 = (end - timedelta(days=29)).isoformat(), end.isoformat()
    rows, ok = [], True

    def line(name, page, fresh, how, tol):
        nonlocal ok
        diff = 0.0 if page == fresh else abs(page - fresh) / max(abs(page), abs(fresh)) * 100
        ok &= diff <= tol
        rows.append((name, page, fresh, diff, tol, how))

    subs = pages("subnets", "subnets")
    line("L1s launched", s["funnel"]["l1s"], sum(1 for x in subs if x["isL1"]), "Data API, fresh count", 1)

    vals = pages("l1Validators", "validators")
    funded = {v["subnetId"] for v in vals if int(v["remainingBalance"]) > 0}
    line("L1s with active validators", s["funnel"]["with_validators"], len(funded), "Data API, fresh count", 3)
    n = 0
    for sid in sorted(funded):
        r = get(P_NODE, {"jsonrpc": "2.0", "id": 1, "method": "platform.getCurrentValidators", "params": {"subnetID": sid}})
        n += sum(1 for v in r["result"]["validators"] if int(v.get("balance") or 0) > 0)
    line("Active L1 validators", s["kpis"]["validators"]["value"], n, "P-Chain node, one call per L1", 3)
    price = int(get(P_NODE, {"jsonrpc": "2.0", "id": 1, "method": "platform.getValidatorFeeState", "params": {}})["result"]["price"])
    line("L1 validator fees a day, AVAX", s["kpis"]["fees"]["rate_day"], n * price * 86400 / 1e9, "node count x node fee price", 3)

    total = 0
    for name, r in chains.items():
        if r["legacy"] or not r["tx30"]:
            continue
        fresh = None
        if name in ("Dexalot", "Henesys", "Beam", "StraitsX", "FIFA", "Titan", "Playa3ull"):
            j = get(ROUTESCAN.format(r["id"], "dailytx", d0, d1))
            fresh = sum(int(x["transactionCount"]) for x in j["result"])
            line(f"{name} transactions, 30D", r["tx30"], fresh, "Routescan", 1)
            time.sleep(0.6)
        elif name == "Apertum":
            j = get("https://explorer.apertum.io/api/v2/stats/charts/transactions")
            have = {x["date"]: int(x["transactions_count"] or 0) for x in j["chart_data"]}
            if all((end - timedelta(days=i)).isoformat() in have for i in range(30)):
                fresh = sum(have[(end - timedelta(days=i)).isoformat()] for i in range(30))
                line(f"{name} transactions, 30D", r["tx30"], fresh, "Apertum Blockscout", 1)
        total += fresh if fresh is not None else r["tx30"]
    line("L1 transactions, 30D", s["kpis"]["l1_tx"]["tx30"], total, "second sources above, page value for the rest", 1)
    c = get(ROUTESCAN.format(43114, "dailytx", d0, d1))["result"]
    line("C-Chain transactions, 30D", s["kpis"]["c"]["tx30"], sum(int(x["transactionCount"]) for x in c), "Routescan", 1)
    c = get(ROUTESCAN.format(43114, "dailytxnfee", d0, d1))["result"]
    line("C-Chain fees, 30D, AVAX", s["kpis"]["c"]["fees30"], sum(float(x["transactionFee_Eth"]) for x in c), "Routescan", 1)

    snd = [v for x, v in hub("3USaEfTcoUhHxpKXvpAG916UKCUEyjrtkg2hBArBG3JyDP7my", "activeSenders").items() if d0 <= x <= d1]
    line("Kite AI daily senders, 30D", chains["Kite AI"]["senders30"], sum(snd) / 30, "Builder Hub (page: blocks)", 1)
    l1f = {x: v for x, v in hub("43114", "validatorFeesDaily").items() if "2024-12-16" <= x <= s["kpis"]["fees"]["l1_through"]}
    line("L1 validator fees, all time, AVAX", s["kpis"]["fees"]["l1_total"], sum(l1f.values()), "Builder Hub, own sum (same source)", 1)
    px = {time.strftime("%Y-%m-%d", time.gmtime(int(r[0]))): float(r[4]) for r in next(
        v for k, v in get("https://api.kraken.com/0/public/OHLC?pair=AVAXUSD&interval=1440")["result"].items() if k != "last")}
    line("AVAX price, USD", s["kpis"]["fees"]["avax_usd"], px[d1], "Kraken daily close (page: Coinbase)", 3)

    print(f"Page data through {d1}\n")
    print("| Number | Page | Fresh query | Difference | Limit | Fresh source |\n|---|---|---|---|---|---|")
    for name, a, b, diff, tol, how in rows:
        f = (lambda v: f"{v:,.2f}" if isinstance(v, float) and v % 1 else f"{v:,.0f}")
        print(f"| {name} | {f(a)} | {f(b)} | {diff:.3f}% | {tol}% | {how} |")
    print("\n" + ("All within limits" if ok else "OUTSIDE LIMITS, see above"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
