"""Unit tests for the pipeline. No network."""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from l1dash import build as B  # noqa: E402
from l1dash import model as M  # noqa: E402
from l1dash import series as S  # noqa: E402
from l1dash.net import FetchError  # noqa: E402
from l1dash.sources import apis as A  # noqa: E402
from l1dash.sources import blockscan as K  # noqa: E402
from l1dash.validate import Report  # noqa: E402

END = "2026-03-31"


def flat(value, days=60, end=END):
    return {d: float(value) for d in S.day_range(S.add_days(end, -(days - 1)), end)}


def row(**kw):
    r = {"name": "X", "subnet": "s", "legacy": False, "validators": 5, "state": M.ACTIVE, "senders30": 500.0, "tx30": 1000.0}
    r.update(kw)
    r.setdefault("senders_min", r["senders30"] or 0.0)
    return r


def rec(name, tx, senders, legacy=False):
    return {"name": name, "tx": tx, "senders": senders, "legacy": legacy, "scan": {d: {"senders": v} for d, v in senders.items()}}


class States(unittest.TestCase):
    """Active, confirmed zero and no public data are three different things."""

    def test_states(self):
        self.assertEqual(M.state_of(10.0, 0), M.ACTIVE)
        self.assertEqual(M.state_of(0.0, 0), M.ZERO)
        self.assertEqual(M.state_of(None, 30), M.NODATA)

    def test_unread_days_are_never_a_confirmed_zero(self):
        self.assertEqual(M.state_of(0.0, 1), M.NODATA)

    def test_no_data_is_not_called_inactive(self):
        self.assertEqual(M.tier_of(M.NODATA, None), "No public data")
        self.assertEqual(M.tier_of(M.ZERO, 0.0), "Inactive")

    def test_tier_border(self):
        self.assertEqual(M.tier_of(M.ACTIVE, 100.0, 100.0), "Active")
        self.assertEqual(M.tier_of(M.ACTIVE, 250.0, 40.0), "Not confirmed")
        self.assertEqual(M.tier_of(M.ACTIVE, 99.9), "Low activity")
        self.assertEqual(M.tier_of(M.ACTIVE, None), "Transactions seen, senders not read")


class Merging(unittest.TestCase):
    def test_interior_gap_is_zero_and_trailing_gap_is_unknown(self):
        out, used = M.merge_tx({"2026-03-28": 5, "2026-03-30": 7}, {}, {}, "2026-03-27", END)
        self.assertEqual(out["2026-03-29"], 0)
        self.assertEqual(out["2026-03-27"], 0)
        self.assertNotIn(END, out)
        self.assertEqual(used, ["Builder Hub"])

    def test_block_count_fills_only_what_the_hub_lacks(self):
        scan = {"2026-03-30": {"tx": 99, "senders": 1}, END: {"tx": 3, "senders": 2}}
        out, used = M.merge_tx({"2026-03-30": 7}, {}, scan, "2026-03-30", END)
        self.assertEqual((out["2026-03-30"], out[END]), (7, 3))
        self.assertEqual(used, ["Builder Hub", "block count"])

    def test_senders_prefer_the_block_count(self):
        out, used = M.merge_senders({END: {"tx": 3, "senders": 2}}, {END: 50.0, "2026-03-30": 40.0}, "2026-03-30", END)
        self.assertEqual((out[END], out["2026-03-30"]), (2, 40))
        self.assertEqual(used, ["blocks", "hub"])

    def test_senders_do_not_mix_two_definitions(self):
        hub = {d: 50.0 for d in S.day_range(S.add_days(END, -59), END)}
        few = {d: {"senders": 2} for d in S.day_range(S.add_days(END, -8), END)}
        most = {d: {"senders": 2} for d in S.day_range(S.add_days(END, -27), END)}
        start = S.add_days(END, -89)
        self.assertEqual(set(M.merge_senders(few, hub, start, END)[0].values()), {50.0})
        self.assertEqual(M.merge_senders(most, hub, start, END)[0][END], 2)
        self.assertEqual(M.merge_senders(few, {}, start, END)[0][END], 2)

    def test_window_reports_missing_days(self):
        s = flat(10, 30)
        del s["2026-03-15"]
        self.assertEqual(M.known_sum(s, END, 30), (290.0, 1))
        self.assertEqual(M.known_mean(s, END, 30), 10.0)
        self.assertIsNone(B.change(s, END, 30))


class Funnel(unittest.TestCase):
    rows = [row(), row(senders30=60.0), row(state=M.ZERO, senders30=0.0, tx30=0.0), row(state=M.NODATA, senders30=None, tx30=None),
            row(legacy=True, senders30=9e4), row(validators=0)]

    def test_counts_and_legacy_left_out(self):
        f = M.funnel(self.rows, 10)
        self.assertEqual((f["l1s"], f["with_validators"], f["with_tx"], f["with_users"]), (10, 4, 2, 1))
        self.assertEqual((f["confirmed_zero"], f["no_data"], f["unconfirmed"]), (1, 1, 0))
        more = M.funnel(self.rows + [row(senders30=300.0, senders_min=20.0), row(senders30=None, senders_min=0.0)], 10)
        self.assertEqual((more["with_users"], more["unconfirmed"]), (1, 2))
        self.assertEqual(f["with_validators"], f["with_tx"] + f["confirmed_zero"] + f["no_data"])
        self.assertEqual(f["sensitivity"], {"50": 2, "100": 1, "1000": 0})

    def test_cohorts(self):
        rows = [row(subnet="a"), row(subnet="b", state=M.NODATA), row(subnet="c", state=M.ZERO)]
        c = M.cohorts({"a": "2025-01-05", "b": "2025-01-09", "c": "2025-02-01", "gone": "2025-02-02"}, rows)
        self.assertEqual(c["2025-01"], {"converted": 2, "tx": 1, "zero": 0, "nodata": 1, "none": 0})
        self.assertEqual(c["2025-02"], {"converted": 2, "tx": 0, "zero": 1, "nodata": 0, "none": 1})


class Validators(unittest.TestCase):
    def test_runway_units(self):
        # 512 nAVAX a second is 0.0442368 AVAX a day, so 4.42368 AVAX lasts 100 days.
        self.assertAlmostEqual(M.runway_days(4_423_680_000, 512), 100.0)

    def test_summary_ignores_validators_without_balance(self):
        v = M.validator_summary([{"remainingBalance": 0}, {"remainingBalance": 44_236_800}, {"remainingBalance": 4_423_680_000}], 512)
        self.assertEqual((v["registered"], v["validators"], v["under7"], v["under30"]), (3, 2, 1, 1))
        self.assertAlmostEqual(v["runway_min"], 1.0)
        self.assertAlmostEqual(v["balance"], 4.4679168)


class Totals(unittest.TestCase):
    def test_concentration(self):
        c = M.concentration({"a": 60, "b": 30, "c": 10, "d": None, "e": 0})
        self.assertEqual((c["total"], c["top1"], c["top3"]), (100, 60, 100))
        self.assertIsNone(M.concentration({})["top1"])

    def test_active_count_window(self):
        recs = [rec("a", flat(9), flat(150)), rec("b", flat(9), flat(99)), rec("g", flat(9), flat(1e4), legacy=True), rec("n", {}, {})]
        self.assertEqual(B.active_count(recs, END), 1)

    def test_active_count_unknown_when_a_relevant_chain_has_gaps(self):
        s = flat(101)
        del s["2026-03-20"]
        self.assertIsNone(B.active_count([rec("a", flat(9), s)], END))      # 97.6 if the unread day was empty
        few = {END: 9000.0}
        self.assertEqual(B.active_count([rec("a", flat(9), few)], END), 1)   # 300 a day even if the rest was empty
        hub_only = rec("a", flat(9), flat(250))
        hub_only["scan"] = {END: {"senders": 120}}
        self.assertIsNone(B.active_count([hub_only], END))      # a broader count alone does not settle it
        tiny = {d: 1.0 for d in s}
        self.assertEqual(B.active_count([rec("a", flat(9), tiny)], END), 0)

    def test_page_end_waits_for_major_chains_but_not_tiny_ones(self):
        big, tiny = flat(1000), flat(1)
        del big[END]
        del tiny[END], tiny["2026-03-30"]
        end, major = B.pick_end([rec("big", big, big), rec("tiny", tiny, tiny)], flat(5), END)
        self.assertEqual(end, "2026-03-30")
        self.assertEqual([r["name"] for r in major], ["big"])

    def test_stale_major_chain_fails(self):
        big = {d: v for d, v in flat(1000).items() if d < "2026-03-28"}
        with self.assertRaises(FetchError):
            B.pick_end([rec("big", big, big)], flat(5), END)


class Words(unittest.TestCase):
    base = dict(f={"with_tx": 28, "l1s": 356, "with_users": 8, "with_validators": 70, "no_data": 40}, conc={"top1": 60.0, "top3": 80.0},
                rows=[row(name="Dex", tx30=100.0, senders30=37.0)], fees={"rate_day": 20.0, "share_pct": 1.0})

    def text(self, a, b):
        return " ".join(M.findings(l1={"tx30": 200, "change30": a}, c={"tx30": 100, "change30": b}, **self.base))

    def test_direction_follows_data(self):
        self.assertIn("L1 transactions rose 12%", self.text(12.0, -5.0))
        self.assertIn("C-Chain transactions fell 5%", self.text(12.0, -5.0))
        self.assertIn("L1 transactions fell 12%", self.text(-12.0, 5.0))
        self.assertIn("L1 transactions barely changed against", self.text(0.4, 5.0))

    def test_no_dashes_or_causes(self):
        t = self.text(3.0, -3.0)
        for bad in ("\u2014", "\u2013", "because", "due to", "!"):
            self.assertNotIn(bad, t)

    def test_validator_finding(self):
        self.assertIn("286 of 356 L1s (80%) have no active validator today. Of the 70 that do, 40 publish", self.text(1.0, 1.0))

    def test_names_are_data(self):
        self.assertEqual(M.clean_name("<img src=x onerror=alert(1)>"), "img srcx onerroralert(1)")
        self.assertEqual(M.clean_name("\u202e"), "Unnamed")
        self.assertLessEqual(len(M.clean_name("a" * 500)), 40)


class Sources(unittest.TestCase):
    def test_hub_wrappers_and_nulls(self):
        rows = [{"date": "2026-01-01", "value": 3}, {"date": "2026-01-02", "value": None}]
        for o in (rows, {"data": rows}, {"daily": {"data": rows}}):
            self.assertEqual(A.rows_to_map(o), {"2026-01-01": 3.0})
        with self.assertRaises(A.ShapeError):
            A.rows_to_map({"something": 1})

    def test_ops_year(self):
        op = {k: 1 for k in ("register", "setWeight", "disable", "topUp", "convert")}
        with mock.patch.object(A, "http_json", return_value={"ops": [{"date": "Dec 30", **op}, {"date": "Jan 2", **op}]}):
            self.assertEqual(list(A.hub_l1_ops("2027-01-02")), ["2026-12-30", "2027-01-02"])

    def test_changed_shape_is_an_error(self):
        with mock.patch.object(A, "http_json", return_value={"rows": []}):
            for fn in (A.hub_overview, A.subnets, A.l1_validators):
                with self.assertRaises(A.ShapeError):
                    fn()

    def test_blockchain_hex(self):
        # C-Chain blockchain ID, as published in the Avalanche docs
        self.assertEqual(A.blockchain_hex("2q9e4r6Mu3U68nU1fYjgbR6JvwrRx36CohpAX5UQxse55x1Q5"),
                         "0x0427d4b22a2a78bcddd456742caf91b56badbff985ee19aef14573e7343fd652")


def block(n, ts, senders, parent=None):
    return {"number": hex(n), "timestamp": hex(ts), "hash": f"h{n}", "parentHash": parent or f"h{n - 1}",
            "transactions": [{"from": s} for s in senders]}


D0 = K.day_ts("2026-03-29")
FAKE_CHAIN = [block(0, D0 - 90000, [])] + [block(n, D0 + (n - 1) * 30000, ["0xA", "0xa", f"0x{n}"]) for n in range(1, 8)]


class BlockCount(unittest.TestCase):
    """The day split, the sender set and the hash chain, on a small fake chain."""

    def scan(self, a, b, chain=None):
        chain = chain or FAKE_CHAIN
        with mock.patch.object(K, "rpc", side_effect=lambda u, m, p, **k: hex(len(chain) - 1) if m == "eth_blockNumber" else None), \
                mock.patch.object(K, "block_times", side_effect=lambda u, ns: [int(chain[n]["timestamp"], 16) for n in ns]), \
                mock.patch.object(K, "get_blocks", side_effect=lambda u, numbers, **k: [chain[n] for n in numbers]):
            return K.scan({"rpc": "x", "batch": 2, "workers": 2}, a, b)

    def test_days(self):
        out = self.scan("2026-03-29", "2026-03-31")
        self.assertEqual([out[d]["blocks"] for d in sorted(out)], [3, 3, 1])
        self.assertEqual([out[d]["tx"] for d in sorted(out)], [9, 9, 3])
        self.assertEqual([out[d]["senders"] for d in sorted(out)], [4, 4, 2])

    def test_quiet_day_is_a_real_zero(self):
        self.assertEqual(self.scan("2026-04-01", "2026-04-01")["2026-04-01"], {"blocks": 0, "tx": 0, "senders": 0})

    def test_broken_hash_chain_fails(self):
        bad = list(FAKE_CHAIN)
        bad[4] = block(4, D0 + 90000, ["0x4"], parent="other")
        with self.assertRaises(FetchError):
            self.scan("2026-03-29", "2026-03-31", bad)

    def test_update_reads_only_missing_days(self):
        with tempfile.TemporaryDirectory() as t:
            K.save(t, 1, {"2026-03-30": {"blocks": 1, "tx": 1, "senders": 1}})
            seen = []

            def fake(cfg, a, b, log=None, deadline=None):
                seen.append((a, b))
                return {d: {"blocks": 0, "tx": 0, "senders": 0} for d in S.day_range(a, b)}
            with mock.patch.object(K, "scan", side_effect=fake):
                out = K.update({"chain_id": 1, "name": "x"}, t, "2026-03-29", "2026-03-31", log=lambda *a: None)
            self.assertEqual(sorted(seen), [("2026-03-29", "2026-03-29"), ("2026-03-31", "2026-03-31")])
            self.assertEqual(len(out), 3)


class ScanOrder(unittest.TestCase):
    def test_recent_days_of_every_chain_come_before_old_days(self):
        chains = [{"chain_id": 1, "name": "big", "rpc": "https://h/1", "scan_from": "2026-01-01", "dense": True},
                  {"chain_id": 2, "name": "small", "rpc": "https://h/2", "scan_from": "2026-01-01"},
                  {"chain_id": 3, "name": "down", "rpc": "https://h/3", "scan_from": "2026-01-01"}]
        seen = []

        def update(c, cache, start, end, log=None, budget_s=None, deadline=None):
            self.assertIsNotNone(deadline)
            seen.append((c["name"], start, budget_s is None))
            if c["name"] == "down":
                raise FetchError("429")
        with mock.patch.object(B, "rpc", side_effect=lambda u, *a, **k: hex(int(u[-1]))), mock.patch.object(B.blockscan, "update", side_effect=update), \
                mock.patch.object(B.blockscan, "load", return_value={}), mock.patch.object(B, "log"):
            days, errors = B.scan_all(chains, END, None)
        self.assertEqual(seen, [("small", "2026-03-29", True), ("down", "2026-03-29", True), ("big", "2026-03-29", True),
                                ("small", "2026-01-01", False), ("big", "2026-01-01", False)])
        self.assertEqual((list(errors), set(days)), (["down"], {"1", "2", "3"}))


class ScanParts(unittest.TestCase):
    CFG = {"chain_id": 9, "name": "x", "rpc": "https://h"}

    def run_update(self, scan, start="2026-01-01", end="2026-01-31", **kw):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(K, "scan", side_effect=scan):
            return K.update(self.CFG, d, start, end, log=lambda *a: None, **kw)

    def test_parts_go_newest_first_and_grow_while_fast(self):
        seen = []

        def scan(c, a, b, log=None, deadline=None):
            seen.append((a, b))
            return {x: {"blocks": 0, "tx": 0, "senders": 0} for x in S.day_range(a, b)}
        self.assertEqual(len(self.run_update(scan)), 31)
        self.assertEqual(seen, [("2026-01-29", "2026-01-31"), ("2026-01-23", "2026-01-28"),
                                ("2026-01-11", "2026-01-22"), ("2026-01-01", "2026-01-10")])

    def test_finished_parts_survive_the_time_limit(self):
        def scan(c, a, b, log=None, deadline=None):
            if a < "2026-01-29":
                raise K.OutOfTime("limit")
            return {x: {"blocks": 1, "tx": 1, "senders": 1} for x in S.day_range(a, b)}
        self.assertEqual(sorted(self.run_update(scan, deadline=1)), ["2026-01-29", "2026-01-30", "2026-01-31"])

    def test_scan_stops_inside_a_part(self):
        with mock.patch.object(K, "rpc", return_value="0x64"), mock.patch.object(K, "first_block_at", side_effect=[90, 0]), \
                mock.patch.object(K, "get_blocks") as g:
            with self.assertRaises(K.OutOfTime):
                K.scan(self.CFG, "2026-01-01", "2026-01-30", deadline=1)
        g.assert_not_called()


class BuilderHub(unittest.TestCase):
    def test_an_empty_series_is_asked_for_alone(self):
        full = {"last_updated": 1, "txCount": {"data": []}, "activeSenders": {"daily": {"data": [{"date": END, "value": 1}]}},
                "cumulativeTxCount": {"data": [{"date": END, "value": 9}]}}
        with mock.patch.object(A, "http_json", side_effect=[full, {"txCount": {"data": [{"date": END, "value": 7}]}}]) as h:
            self.assertEqual(A.rows_to_map(A.hub_chain("1")["txCount"]), {END: 7.0})
        self.assertEqual(h.call_count, 2)

    def test_a_series_that_stays_empty_is_asked_again_after_a_pause(self):
        row = {"data": [{"date": END, "value": 1}]}
        j = {"txCount": row, "activeSenders": row, "cumulativeTxCount": row, "feesPaid": row, "validatorFeesDaily": row, "icmMessages": {"data": []}}
        full = {"icmMessages": {"data": [{"date": END, "incomingCount": 5, "outgoingCount": 2}]}}
        with mock.patch.object(A, "http_json", side_effect=[{"icmMessages": {"data": []}}, full]) as h, mock.patch.object(A.time, "sleep") as z:
            self.assertEqual(A.fill_empty(j, "43114", waits=(0, 30, 90))["icmMessages"], full["icmMessages"])
        self.assertEqual((h.call_count, [x.args[0] for x in z.call_args_list]), (2, [0, 30]))


class Icm(unittest.TestCase):
    D = [S.add_days(END, -n) for n in (3, 2, 1, 0)]
    OLD = {"dates": D[:2], "in": [10.0, 11.0], "out": [1.0, 2.0]}
    LOGS = {D[1]: {"in": {"0xa": 6, "0xb": 5}, "out": {"0xa": 2}}, D[2]: {"in": {"0xa": 7}, "out": {}},
            S.add_days(END, 1): {"in": {"0xa": 99}, "out": {}}}

    def test_an_empty_hub_series_keeps_history_and_counts_new_days_from_logs(self):
        got_in, got_out, hub, own = B.icm_series([], self.OLD, self.LOGS, END)
        self.assertEqual(got_in, {self.D[0]: 10.0, self.D[1]: 11.0, self.D[2]: 7.0})     # the last day is missing, not zero
        self.assertEqual(got_out, {self.D[0]: 1.0, self.D[1]: 2.0, self.D[2]: 0.0})
        self.assertEqual((hub, own), (set(), {self.D[2]}))

    def test_the_hub_value_wins_and_rows_without_a_count_are_ignored(self):
        rows = [{"date": self.D[2], "incomingCount": 8, "outgoingCount": 3}, {"date": END, "incomingCount": None, "outgoingCount": 1}]
        got_in, _, hub, own = B.icm_series(rows, self.OLD, self.LOGS, END)
        self.assertEqual((got_in[self.D[2]], END in got_in, hub, own), (8.0, False, {self.D[2]}, set()))

    def test_nothing_anywhere_gives_nothing(self):
        self.assertEqual(B.icm_series([], None, {}, END)[0], {})


class Batches(unittest.TestCase):
    def test_blocks_are_matched_by_number_not_by_id(self):
        mixed = [{"id": 0, "result": block(6, 1, [])}, {"id": 0, "result": block(5, 1, [])}]     # repeated ids, wrong order
        with mock.patch.object(K, "http_json", return_value=mixed):
            self.assertEqual([b["number"] for b in K.get_blocks("u", [5, 6])], ["0x5", "0x6"])

    def test_block_search(self):
        calls = []

        def times(u, ns, lost=()):
            calls.append(len(ns))
            return [None if n < 40 or n in lost else n * 10 for n in ns]      # blocks 0 to 39 were dropped
        with mock.patch.object(K.time, "sleep"):
            self.assertEqual(K.first_block_at("u", 605, 0, 100000, times), 61)
            self.assertLess(len(calls), 9)
            self.assertEqual(K.first_block_at("u", 10 ** 7, 0, 1000, times), 1001)
            once = [61]

            def flaky(u, ns):
                return times(u, ns, (once.pop(),) if once and once[0] in ns else ())
            self.assertEqual(K.first_block_at("u", 605, 0, 1000, flaky), 61)      # one null answer does not move the day
            for bad in (395, 5):
                with self.assertRaises(FetchError):
                    K.first_block_at("u", bad, 0, 1000, times)

    def test_empty_block_is_asked_again_and_never_skipped(self):
        half = [{"id": 0, "result": block(5, 1, [])}, {"id": 1, "result": None}]
        with mock.patch.object(K, "http_json", return_value=half), mock.patch.object(K.time, "sleep"):
            with mock.patch.object(K, "rpc", side_effect=[None, block(6, 1, [])]):
                self.assertEqual(len(K.get_blocks("u", [5, 6])), 2)
            with mock.patch.object(K, "rpc", return_value=None), self.assertRaises(FetchError):
                K.get_blocks("u", [5, 6])


class CountTx(unittest.TestCase):
    """Three days: blocks 0 to 4 on the first, none on the second, blocks 5 to 7 on the third."""
    def run_day(self, day, answer):
        t0 = K.day_ts("2026-03-29")
        ts = [t0 + 60 * n for n in range(5)] + [t0 + 2 * 86400 + 60 * n for n in range(3)]
        with mock.patch.object(K, "block_times", side_effect=lambda u, ns: [ts[n] for n in ns]), mock.patch.object(K, "rpc", return_value="0x7"), \
                mock.patch.object(K, "http_json", side_effect=answer), mock.patch.object(K.time, "sleep"):
            return K.count_tx("u", day, size=2)

    def test_counts_and_a_day_without_blocks(self):
        full = lambda u, body: [{"id": q["id"], "result": hex(q["id"] + 1)} for q in body]  # noqa: E731
        self.assertEqual([self.run_day(d, full) for d in ("2026-03-29", "2026-03-30", END)], [15, 0, 21])

    def test_a_block_without_an_answer_is_an_error(self):
        with self.assertRaises(FetchError):
            self.run_day(END, lambda u, body: [{"id": q["id"], "result": "0x1"} for q in body[1:]])


class Pacing(unittest.TestCase):
    def test_request_rate_cap(self):
        waits, clock = [], [100.0]
        with mock.patch.object(K.time, "monotonic", side_effect=lambda: clock[0]), mock.patch.object(K.time, "sleep", side_effect=waits.append):
            p = K.Pace(2)
            for _ in range(3):
                p.wait()
        self.assertEqual(waits, [0.0, 0.5, 1.0])


class Validation(unittest.TestCase):
    def test_hard_failures(self):
        for bad in (lambda r: r.reconcile("a", "a", 100, 110, 1.0), lambda r: r.sanity_nonneg("a", {END: -1}),
                    lambda r: r.compare_series("a", "a", {END: 1}, {}, [END], 1.0),
                    lambda r: r.flag_jumps("a", {"2026-03-30": 10, END: 200})):
            r = Report(END)
            bad(r)
            self.assertTrue(r.failed())

    def legacy_run(self, tx, routescan, count):
        r = Report(END)
        rec = {"name": "GUNZ", "evm": "43419", "tx": tx, "cfg": {"count_rpc": "u"}}
        with tempfile.TemporaryDirectory() as t, mock.patch.object(B, "CACHE", t), mock.patch.object(B.blockscan, "count_tx", side_effect=count) as c:
            B.check_legacy_moves(r, rec, tx, "GUNZ transactions", routescan, END)
            B.check_legacy_moves(Report(END), rec, tx, "GUNZ transactions", routescan, END)     # second run reads the cache
        return r, c

    def test_a_halted_chain_passes_when_its_blocks_confirm_it(self):
        tx = {"2026-03-28": 200000.0, "2026-03-29": 24157.0, "2026-03-30": 0.0, END: 439214.0}
        r, c = self.legacy_run(tx, {"2026-03-28": 200100.0, "2026-03-29": 24139.0, END: 432719.0}, lambda u, d: 0)
        self.assertFalse(r.failed())
        self.assertEqual(sum(x["id"].startswith("jump_gunz_") for x in r.checks), 2)
        self.assertEqual([x.args[1] for x in c.call_args_list], ["2026-03-30"])

    def test_an_unconfirmed_move_still_blocks_publishing(self):
        tx = {"2026-03-30": 200000.0, END: 0.0}
        for count in (lambda u, d: 180000, FetchError("node down")):
            self.assertTrue(self.legacy_run(tx, {"2026-03-30": 200000.0}, count)[0].failed())

    def test_soft_check_warns(self):
        r = Report(END)
        r.reconcile("a", "a", 100, 110, 1.0, hard=False)
        self.assertFalse(r.failed())
        self.assertEqual(r.as_dict()["summary"]["warn"], 1)

    def test_failed_run_keeps_the_last_good_data(self):
        r = Report(END)
        r.require("x", "x", False)
        with tempfile.TemporaryDirectory() as t, mock.patch.object(B, "DATA", t), mock.patch.object(B, "build", return_value=({"summary": {"end": END}}, r, {})), \
                mock.patch.object(B, "publish") as pub, mock.patch("builtins.print"):
            self.assertEqual(B.main(), 2)
            pub.assert_not_called()
            h = B.load_json(os.path.join(t, "health.json"))
            self.assertEqual((h["status"], h["last_success"], len(h["failed_checks"])), ("failed", None, 1))

    def test_archive_upsert_keeps_one_row_per_day(self):
        a = B.upsert([{"date": "2026-03-30", "v": "1"}, {"date": END, "v": "2"}], [{"date": END, "v": 3}], END)
        self.assertEqual(a, [{"date": "2026-03-30", "v": "1"}, {"date": END, "v": "3"}])
        self.assertEqual(B.change_since(a, "v", 5, "2026-04-06", 7), 4.0)
        self.assertIsNone(B.change_since(a, "v", 5, "2026-04-20", 7))


if __name__ == "__main__":
    unittest.main()
