"""Count transactions and unique senders per UTC day by reading every block of a chain over its public RPC.

Nothing is sampled or estimated. A day is stored only when every block number in it was returned and each
block's parentHash matches the block before it. A day with no block is a real zero: the block range on both
sides of it was read, or the chain head is older than the day.
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from ..net import FetchError, http_json, rpc
from ..series import add_days, day_range


def day_ts(day):
    return int(datetime.fromisoformat(day + "T00:00:00+00:00").timestamp())


def ts_day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


PROBES = 20
MAX_PART = 30       # days read in one part when a chain is nearly empty
FAST_PART_S = 60    # the next part doubles after a part faster than this, and halves after a slower one


class OutOfTime(FetchError):
    """The time limit passed while a part was being read. The part is dropped and read again on the next run."""


def block_times(url, numbers):
    """[timestamp or None] for block numbers, in one request without transactions."""
    body = [{"jsonrpc": "2.0", "id": i, "method": "eth_getBlockByNumber", "params": [hex(n), False]} for i, n in enumerate(numbers)]
    j = http_json(url, body, tries=5, timeout=60)
    if not isinstance(j, list):
        raise FetchError(f"{url}: batch answer is not a list")
    got = {int(r["result"]["number"], 16): int(r["result"]["timestamp"], 16) for r in j if r.get("result")}
    return [got.get(n) for n in numbers]


def first_block_at(url, ts, lo, hi, times=block_times, tries=4):
    """Smallest block number in [lo, hi] with timestamp >= ts. Returns hi + 1 when there is none.

    Some nodes have dropped their oldest blocks, and a node can answer null once. An absent block counts as older
    during the search, and the answer is accepted only when the block itself and the one before it confirm it."""
    lo0, hi0 = lo, hi
    for attempt in range(tries):
        lo, hi = lo0, hi0
        t = times(url, [hi])[0]
        if t is not None and t < ts:
            return hi + 1
        absent = t is None
        while lo < hi and t is not None:
            step = max(1, (hi - lo) // PROBES)
            ns = list(range(lo, hi, step))
            for n, v in zip(ns, times(url, ns)):
                absent = absent or v is None
                if v is not None and v >= ts:
                    hi = n
                    break
                lo = n + 1
        if not absent:
            return lo
        if t is not None and lo > 0:
            before, at = times(url, [lo - 1, lo])
            if before is not None and at is not None and before < ts <= at:
                return lo
        time.sleep(1 + 2 * attempt)
    raise FetchError(f"{url}: the first block of the day could not be confirmed near {lo}")


def get_blocks(url, numbers, tries=5, timeout=90):
    """Full blocks for `numbers`, in order. Answers are matched by the block number inside each block, because some
    gateways split a batch and hand back repeated ids. A block that is absent is asked for alone, then it is an error."""
    body = [{"jsonrpc": "2.0", "id": i, "method": "eth_getBlockByNumber", "params": [hex(n), True]} for i, n in enumerate(numbers)]
    j = http_json(url, body, tries=tries, timeout=timeout)
    if not isinstance(j, list):
        raise FetchError(f"{url}: batch answer is not a list")
    got = {int(r["result"]["number"], 16): r["result"] for r in j if r.get("result")}
    for n in numbers:
        for attempt in range(4):
            if n in got:
                break
            time.sleep(1 + 2 * attempt)
            b = rpc(url, "eth_getBlockByNumber", [hex(n), True], tries=tries, timeout=timeout)
            if b and int(b["number"], 16) == n:
                got[n] = b
        if n not in got:
            raise FetchError(f"{url}: block {n} stays empty")
    return [got[n] for n in numbers]


def reduce_blocks(blocks, prev_hash=None):
    """Blocks in ascending order -> {day: [blocks, tx, set(senders)]}, last hash. Raises on a broken chain."""
    out = {}
    for b in blocks:
        if prev_hash is not None and b["parentHash"] != prev_hash:
            raise FetchError(f"block {int(b['number'], 16)}: parentHash does not match the block before it")
        prev_hash = b["hash"]
        e = out.setdefault(ts_day(int(b["timestamp"], 16)), [0, 0, set()])
        e[0] += 1
        e[1] += len(b["transactions"])
        e[2].update(t["from"].lower() for t in b["transactions"])
    return out, prev_hash


class Pace:
    """Keeps all workers of one chain under a request rate, so a public node is never pushed over its limit."""

    def __init__(self, per_second):
        self.gap, self.next, self.lock = (1.0 / per_second if per_second else 0.0), 0.0, threading.Lock()

    def wait(self):
        if not self.gap:
            return
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at + self.gap
        time.sleep(max(0.0, at - now))


def scan(cfg, d0, d1, log=print, deadline=None):
    """Read days d0..d1 (inclusive) of one chain. Returns {day: {"blocks", "tx", "senders"}}.
    Raises OutOfTime once time.time() passes deadline."""
    url, size, workers = cfg["rpc"], cfg.get("batch", 40), cfg.get("workers", 3)
    urls = [url] + cfg.get("rpc_extra", [])
    stop, pace = threading.Event(), Pace(cfg.get("max_rps"))

    def in_time(what):
        if deadline and time.time() > deadline:
            raise OutOfTime(f"time limit passed at {what}")

    def times(u, ns):
        in_time("the search for the first block of a day")
        pace.wait()
        return block_times(u, ns)

    head = int(rpc(url, "eth_blockNumber", []), 16)
    b1 = first_block_at(url, day_ts(add_days(d1, 1)), 0, head, times)
    b0 = first_block_at(url, day_ts(d0), 0, min(b1, head), times) if b1 else 0
    b0 = min(b0, b1)
    starts = list(range(b0, b1, size))

    def work(i):
        if stop.is_set():
            raise FetchError("stopped after an earlier failure")
        k = starts[i]
        numbers = list(range(k, min(k + size, b1)))
        try:
            in_time(f"request {i + 1} of {len(starts)}")
            for n, u in enumerate(urls):
                try:
                    pace.wait()
                    res = get_blocks(u, numbers)
                    break
                except FetchError:
                    if n == len(urls) - 1:
                        raise
            days, last = reduce_blocks(res)
            return res[0]["parentHash"], last, days
        except Exception:
            stop.set()
            raise

    total, prev = {}, None
    with ThreadPoolExecutor(workers) as ex:
        for parent, last, days in ex.map(work, range(len(starts))):
            if prev is not None and parent != prev:
                raise FetchError("hash chain broken between batches")
            prev = last
            for d, (n, t, s) in days.items():
                e = total.setdefault(d, [0, 0, set()])
                e[0] += n
                e[1] += t
                e[2] |= s
    out = {}
    for d in day_range(d0, d1):
        n, t, s = total.get(d, (0, 0, ()))
        out[d] = {"blocks": n, "tx": t, "senders": len(s)}
    if set(total) - set(out):
        raise FetchError(f"blocks outside the requested days: {sorted(set(total) - set(out))[:3]}")
    return out


def count_tx(url, day, size=100, workers=2, max_rps=4, limit_s=600):
    """Transactions of one complete UTC day from the per-block counts of a node. Raises when any block has no answer."""
    pace, until = Pace(max_rps), time.time() + limit_s

    def times(u, ns):
        pace.wait()
        return block_times(u, ns)

    head = int(rpc(url, "eth_blockNumber", []), 16)
    b1 = first_block_at(url, day_ts(add_days(day, 1)), 0, head, times)
    b0 = min(b1, first_block_at(url, day_ts(day), 0, min(b1, head), times))

    def part(k):
        if time.time() > until:
            raise OutOfTime(f"{day}: time limit passed at block {k}")
        ns = range(k, min(k + size, b1))
        pace.wait()
        j = http_json(url, [{"jsonrpc": "2.0", "id": n, "method": "eth_getBlockTransactionCountByNumber", "params": [hex(n)]} for n in ns])
        got = {r["id"]: int(r["result"], 16) for r in j if r.get("result")} if isinstance(j, list) else {}
        if set(got) != set(ns):
            raise FetchError(f"{url}: {len(ns) - len(set(got) & set(ns))} of {len(ns)} blocks from {k} have no count")
        return sum(got.values())

    with ThreadPoolExecutor(workers) as ex:
        return sum(ex.map(part, range(b0, b1, size)))


def cache_path(cache_dir, chain_id):
    return os.path.join(cache_dir, f"{chain_id}.json")


def load(cache_dir, chain_id):
    p = cache_path(cache_dir, chain_id)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf8") as f:
        return json.load(f)


def save(cache_dir, chain_id, days):
    p = cache_path(cache_dir, chain_id)
    with open(p + ".tmp", "w", encoding="utf8", newline="\n") as f:
        json.dump(days, f, separators=(",", ":"), sort_keys=True)
    os.replace(p + ".tmp", p)


def next_part(missing, size):
    """Newest run of at most `size` consecutive days from the ascending list `missing`."""
    run = [missing[-1]]
    for d in reversed(missing[:-1]):
        if len(run) == size or add_days(d, 1) != run[-1]:
            break
        run.append(d)
    return run[::-1]


def update(cfg, cache_dir, start, end, log=print, budget_s=None, deadline=None):
    """Fill missing days between start and end, newest first, and cache each finished part. No part starts after
    budget_s, and a part still open at the deadline is dropped."""
    cid = str(cfg["chain_id"])
    days = load(cache_dir, cid)
    missing = [d for d in day_range(start, end) if d not in days]
    if not missing:
        return days
    t0 = time.time()
    size = 1 if cfg.get("dense") else 3
    while missing:
        part = next_part(missing, size)
        a, b = part[0], part[-1]
        if budget_s is not None and time.time() - t0 > budget_s:
            log(f"scan {cfg['name']}: time budget used, {b} and older left for the next run")
            break
        t = time.time()
        try:
            new = scan(cfg, a, b, log=log, deadline=deadline)
        except OutOfTime as e:
            log(f"scan {cfg['name']} {a}..{b}: {e}, left for the next run")
            break
        days = {**load(cache_dir, cid), **days, **new}
        save(cache_dir, cid, days)
        took = time.time() - t
        log(f"scan {cfg['name']} {a}..{b}: tx={sum(days[d]['tx'] for d in part)} in {took:.0f}s")
        missing = missing[:-len(part)]
        if not cfg.get("dense"):
            size = min(MAX_PART, size * 2) if took < FAST_PART_S else max(1, size // 2)
    return days
