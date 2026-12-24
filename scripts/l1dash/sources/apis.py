"""Public, keyless HTTP sources. Every function checks the shape it needs and raises ShapeError when it changed."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from ..net import FetchError, http_json, rpc
from ..series import utc_day

HUB = "https://build.avax.network/api"
GLACIER = "https://glacier-api.avax.network/v1/networks/mainnet"
ROUTESCAN = "https://api.routescan.io/v2/network/mainnet/evm/{}/etherscan/api"
P_RPCS = ["https://api.avax.network/ext/bc/P", "https://avalanche-p-chain-rpc.publicnode.com"]
CATEGORIES = "https://raw.githubusercontent.com/ava-labs/builders-hub/master/constants/l1-chains.json"
TELEPORTER = "0x253b2784c75e510dD0fF1da844684a1aC0aa5fcf"
SEND_TOPIC, RECEIVE_TOPIC = "0x2a211ad4", "0x292ee90b"


class ShapeError(RuntimeError):
    """A source answered, but not in the form this pipeline was written for."""


def need(cond, msg):
    if not cond:
        raise ShapeError(msg)


# ---------------------------------------------------------------- Builder Hub
def rows_to_map(obj, key="value"):
    """Builder Hub series in any of its wrappers -> {day: float}. Rows with no value are dropped, never zeroed."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        if isinstance(obj.get("data"), list):
            obj = obj["data"]
        elif "daily" in obj:
            return rows_to_map(obj["daily"], key)
        else:
            raise ShapeError(f"unknown series wrapper: {sorted(obj)[:5]}")
    return {r["date"]: float(r[key]) for r in obj if r.get("date") and r.get(key) is not None}


def rows(obj):
    """Row list of a Builder Hub series in any of its wrappers."""
    while isinstance(obj, dict):
        obj = obj["data"] if isinstance(obj.get("data"), list) else obj.get("daily")
    return obj or []


def hub_overview():
    j = http_json(f"{HUB}/overview-stats?timeRange=month", timeout=120)
    need(isinstance(j.get("chains"), list) and j.get("timeRange") == "month", "overview-stats: no chains or wrong range")
    for c in j["chains"]:
        need("chainId" in c and "chainName" in c and "validatorCount" in c, "overview-stats: chain fields changed")
    return j


def hub_chain(chain_id):
    j = http_json(f"{HUB}/chain-stats/{chain_id}?timeRange=all", timeout=120)
    need("last_updated" in j, f"chain-stats {chain_id}: unexpected answer")
    return fill_empty(j, chain_id)


def fill_empty(j, chain_id, waits=(0,)):
    """Ask alone for every needed series that came back empty: the combined answer sometimes holds an empty series.
    One round per entry in `waits` (seconds of pause before it). A series still empty after that stays empty."""
    keys = ["txCount", "activeSenders", "cumulativeTxCount"]
    if str(chain_id) == "43114":
        keys += ["feesPaid", "validatorFeesDaily", "icmMessages"]
    for wait in waits:
        empty = [k for k in keys if not rows(j.get(k))]
        if not empty:
            break
        time.sleep(wait)
        for k in empty:
            again = http_json(f"{HUB}/chain-stats/{chain_id}?metrics={k}&timeRange=all", timeout=120)
            if rows(again.get(k)):
                j[k] = again[k]
    return j


def hub_chains(ids, workers=3):
    with ThreadPoolExecutor(workers) as ex:
        return dict(zip(ids, ex.map(hub_chain, ids)))


def hub_l1_ops(today):
    """About 30 days of P-Chain L1 operations -> {day: {...}}. The API gives 'Nov 23' without a year."""
    j = http_json(f"{HUB}/pchain-l1-ops/mainnet", timeout=120)
    need(isinstance(j.get("ops"), list) and j["ops"], "pchain-l1-ops: no ops")
    t = date.fromisoformat(today)
    out = {}
    for r in j["ops"]:
        need(all(k in r for k in ("date", "register", "setWeight", "disable", "topUp", "convert")), "pchain-l1-ops: fields changed")
        d = datetime.strptime(f"{r['date']} {t.year}", "%b %d %Y").date()
        if d > t:
            d = d.replace(year=t.year - 1)
        out[d.isoformat()] = {k: int(r[k]) for k in ("register", "setWeight", "disable", "topUp", "convert")}
    return out


def hub_categories():
    """Category labels as maintained in the Builder Hub repository, by blockchainId and subnetId."""
    out = {}
    for c in http_json(CATEGORIES, timeout=60):
        if c.get("isTestnet") or not c.get("category"):
            continue
        for k in ("blockchainId", "subnetId", "chainId"):
            if c.get(k):
                out[str(c[k])] = str(c["category"])
    need(len(out) > 20, "l1-chains.json: categories missing")
    return out


# ---------------------------------------------------------------- Glacier (Avalanche Data API)
def _pages(path, key, max_pages=200):
    out, tok = [], None
    for _ in range(max_pages):
        j = http_json(f"{GLACIER}/{path}?pageSize=100" + (f"&pageToken={tok}" if tok else ""))
        need(key in j, f"glacier {path}: no {key}")
        out.extend(j[key])
        tok = j.get("nextPageToken")
        if not tok:
            return out
        time.sleep(0.2)
    raise FetchError(f"glacier {path}: more than {max_pages} pages")


def subnets():
    return _pages("subnets", "subnets")


def l1_validators():
    v = _pages("l1Validators", "validators")
    need(v and "remainingBalance" in v[0] and "subnetId" in v[0], "l1Validators: fields changed")
    return v


def conversion_days(subs, cache_path):
    """{subnetId: UTC day of its ConvertSubnetToL1Tx}. Conversion days never change, so they are cached."""
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf8") as f:
            cache = json.load(f)
    out = {}
    for s in subs:
        if not s.get("isL1"):
            continue
        h = s.get("l1ConversionTransactionHash")
        need(h, f"L1 {s['subnetId']} has no conversion transaction")
        if h not in cache:
            cache[h] = utc_day(http_json(f"{GLACIER}/blockchains/p-chain/transactions/{h}")["blockTimestamp"])
        out[s["subnetId"]] = cache[h]
    with open(cache_path + ".tmp", "w", encoding="utf8", newline="\n") as f:
        json.dump(cache, f, separators=(",", ":"), sort_keys=True)
    os.replace(cache_path + ".tmp", cache_path)
    return out


# ---------------------------------------------------------------- P-Chain RPC
def p_rpc(method, params=None):
    """Try the P-Chain nodes in order. The node that answers is asked first next time."""
    errors = []
    for u in list(P_RPCS):
        try:
            out = rpc(u, method, params, tries=2 if u == P_RPCS[0] else 4)
            P_RPCS.remove(u)
            P_RPCS.insert(0, u)
            return out
        except FetchError as e:
            errors.append(str(e)[:160])
    raise FetchError(" | ".join(errors))


def fee_state():
    r = p_rpc("platform.getValidatorFeeState")
    need("price" in r, "getValidatorFeeState: no price")
    return int(r["price"])


def subnet_validators(subnet_id):
    return p_rpc("platform.getCurrentValidators", {"subnetID": subnet_id})["validators"]


def is_converted(subnet_id):
    """True when the P-Chain itself holds a conversion ID for this subnet."""
    cid = p_rpc("platform.getSubnet", {"subnetID": subnet_id}).get("conversionID", "")
    return bool(cid) and not cid.startswith("11111111111111111111")


# ---------------------------------------------------------------- Routescan, Blockscout
def routescan_daily(chain_id, start, end, action="dailytx", field="transactionCount"):
    j = http_json(f"{ROUTESCAN.format(chain_id)}?module=stats&action={action}&startdate={start}&enddate={end}&sort=asc")
    need(j.get("status") == "1", f"routescan {chain_id} {action}: {str(j.get('message'))[:80]}")
    return {r["UTCDate"]: float(r[field]) for r in j["result"]}


def blockscout_daily(base):
    j = http_json(f"{base}/api/v2/stats/charts/transactions")
    need(isinstance(j.get("chart_data"), list), "blockscout: no chart_data")
    return {r["date"]: float(r["transactions_count"]) for r in j["chart_data"] if r.get("transactions_count") is not None}


# ---------------------------------------------------------------- ICM (Teleporter logs on the C-Chain)
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def blockchain_hex(cb58):
    """cb58 blockchain ID -> 0x + 64 hex (the form used in Teleporter topics)."""
    n = 0
    for ch in cb58:
        n = n * 58 + B58.index(ch)
    return "0x" + n.to_bytes(36, "big")[:32].hex()


def c_block_at(ts):
    r = http_json(f"{ROUTESCAN.format(43114)}?module=block&action=getblocknobytime&timestamp={ts}&closest=after")["result"]
    return int(r if isinstance(r, (str, int)) else r["blockNumber"])


def c_teleporter_day(b0, b1, chunk=12000):
    """Teleporter messages received on and sent from the C-Chain in blocks [b0, b1), by counterpart blockchain ID (hex)."""
    got = {"in": {}, "out": {}}

    def pull(lo, hi):
        j = http_json(f"{ROUTESCAN.format(43114)}?module=logs&action=getLogs&address={TELEPORTER}"
                      f"&fromBlock={lo}&toBlock={hi - 1}&page=1&offset=1000")
        r = j.get("result")
        if not isinstance(r, list):
            need("no records" in str(j.get("message", "")).lower() or "no logs" in str(j).lower(), f"routescan logs: {str(j)[:120]}")
            r = []
        if len(r) >= 1000:
            need(hi - lo > 1, "routescan logs: page full on one block")
            mid = (lo + hi) // 2
            pull(lo, mid)
            pull(mid, hi)
            return
        for log in r:
            t = log["topics"]
            side = "in" if t[0].startswith(RECEIVE_TOPIC) else "out" if t[0].startswith(SEND_TOPIC) else None
            if side:
                n = t[2].lower()
                got[side][n] = got[side].get(n, 0) + 1
        time.sleep(0.55)

    for lo in range(b0, b1, chunk):
        pull(lo, min(lo + chunk, b1))
    return got


# ---------------------------------------------------------------- Prices (USD per AVAX, UTC daily close)
def coinbase_close(start="2024-12-01"):
    out, now = {}, int(time.time())
    t0 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    while t0 < now:
        t1 = min(t0 + 299 * 86400, now)
        for row in http_json(f"https://api.exchange.coinbase.com/products/AVAX-USD/candles?granularity=86400&start={iso(t0)}&end={iso(t1)}"):
            out[utc_day(row[0])] = float(row[4])
        t0 = t1
    return out


def kraken_close():
    j = http_json("https://api.kraken.com/0/public/OHLC?pair=AVAXUSD&interval=1440")
    need(not j.get("error"), f"kraken: {j.get('error')}")
    rows = next(v for k, v in j["result"].items() if k != "last")
    return {utc_day(r[0]): float(r[4]) for r in rows}
