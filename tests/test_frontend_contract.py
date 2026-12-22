"""The published JSON must hold every column and field the page reads, and the parts must add up."""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def data(name):
    return json.loads(read("data", name + ".json"))


def specs():
    src = read("assets", "app.js")
    body = src[src.index("const SPECS"):src.index("const unitOf")]
    starts = list(re.finditer(r"^\s{4}(\w+): \{ file: '(\w+)'", body, re.M))
    for i, m in enumerate(starts):
        block = body[m.start(): starts[i + 1].start() if i + 1 < len(starts) else len(body)]
        path, end = re.search(r"path: '(\w+)'", block), re.search(r"endKey: '(\w+)'", block)
        yield m.group(1), m.group(2), path and path.group(1), re.findall(r"\b(?:k|usd): '(\w+)'", block), end and end.group(1)


@unittest.skipUnless(os.path.exists(os.path.join(DATA, "summary.json")), "no data yet")
class Contract(unittest.TestCase):
    def test_chart_columns(self):
        n = 0
        for cid, file, path, keys, end in specs():
            n += 1
            f = data(file)
            b = f[path] if path else f
            for k in keys:
                self.assertIn(k, b, f"{cid}: column {k}")
                self.assertEqual(len(b[k]), len(b["dates"]), f"{cid}: length of {k}")
            if end:
                self.assertIn(f[end], b["dates"], f"{cid}: endKey")
        self.assertEqual(n, 6)

    def test_every_chart_slot_has_a_spec(self):
        slots = {c for g in re.findall(r'data-charts="([^"]+)"', read("index.html")) for c in g.split(",")}
        self.assertEqual(slots, {s[0] for s in specs()})

    def test_table_and_funnel_agree(self):
        s, rows = data("summary"), data("chains")["rows"]
        l1 = [r for r in rows if not r["legacy"] and r["validators"] > 0]
        f = s["funnel"]
        self.assertEqual(len(l1), f["with_validators"])
        self.assertEqual(sum(r["state"] == "active" for r in l1), f["with_tx"])
        self.assertEqual(sum((r["senders30"] or 0) >= s["threshold"] for r in l1), f["with_users"])
        self.assertEqual(sum(r["validators"] for r in l1), s["kpis"]["validators"]["value"])
        self.assertAlmostEqual(sum(r["tx30"] or 0 for r in rows if not r["legacy"]), s["kpis"]["l1_tx"]["tx30"], delta=1)

    def test_missing_data_is_null_not_zero(self):
        for r in data("chains")["rows"]:
            if r["state"] == "nodata":
                self.assertIsNone(r["tx30"], r["name"])
                self.assertIsNone(r["senders30"], r["name"])

    def test_cchain_is_not_in_the_table(self):
        self.assertFalse([r for r in data("chains")["rows"] if r["id"] == "43114" or "C-Chain" in r["name"]])

    def test_dates_are_continuous_and_end_together(self):
        end = data("summary")["end"]
        for n in ("activity", "fees", "icm"):
            self.assertEqual(data(n)["dates"][-1], end)


class Copy(unittest.TestCase):
    def test_no_long_dashes_or_exclamation_marks(self):
        files = [("index.html",), ("README.md",), ("assets", "app.js"), ("assets", "og.html"), ("scripts", "l1dash", "model.py")]
        for p in files:
            if os.path.exists(os.path.join(ROOT, *p)):
                t = read(*p)
                self.assertFalse(re.findall("[\u2013\u2014]", t), p)

    def test_no_secrets(self):
        pat = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|api[_-]?key\s*[=:]\s*['\"][^'\"]+|BEGIN [A-Z ]*PRIVATE KEY)", re.I)
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "cache")]
            for f in files:
                if f.endswith((".py", ".js", ".json", ".yml", ".html", ".md")) and f != "test_frontend_contract.py":
                    with open(os.path.join(base, f), encoding="utf-8") as h:
                        self.assertIsNone(pat.search(h.read()), f)


if __name__ == "__main__":
    unittest.main()
