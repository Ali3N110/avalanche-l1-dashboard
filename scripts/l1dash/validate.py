"""Validation report: hard checks (fail the build) and soft checks (logged as warnings or info)."""
from . import series as S


def diff_pct(a, b):
    if a is None or b is None:
        return None
    if a == b:
        return 0.0
    base = max(abs(a), abs(b))
    return abs(a - b) / base * 100.0 if base else 0.0


class Report:
    def __init__(self, last_day):
        self.last_day = last_day
        self.checks = []

    def _add(self, cid, name, status, **kw):
        self.checks.append({"id": cid, "name": name, "status": status, **kw})

    def require(self, cid, name, ok, detail=""):
        self._add(cid, name, "pass" if ok else "fail", detail=detail)

    def reconcile(self, cid, name, a, b, tol_pct, hard=True):
        d = diff_pct(a, b)
        if d is None:
            status = "fail" if hard else "warn"
        else:
            status = "pass" if d <= tol_pct else ("fail" if hard else "warn")
        self._add(cid, name, status, a=a, b=b, diff_pct=None if d is None else round(d, 4), tolerance_pct=tol_pct)

    def compare_series(self, cid, name, a, b, days, tol_pct, hard=True):
        """Every day in `days` must exist in both series and differ by at most tol_pct."""
        rows, missing = [], []
        for d in days:
            if a.get(d) is None or b.get(d) is None:
                missing.append(d)
                continue
            rows.append((d, a[d], b[d], diff_pct(a[d], b[d])))
        worst = max(rows, key=lambda r: r[3]) if rows else None
        over = [r for r in rows if r[3] > tol_pct]
        ok = not over and not missing
        status = "pass" if ok else ("fail" if hard else "warn")
        self._add(cid, name, status, days=len(rows), missing_days=len(missing), days_over_tolerance=len(over),
                  tolerance_pct=tol_pct, max_diff_pct=None if not worst else round(worst[3], 4),
                  worst_day=None if not worst else {"date": worst[0], "a": worst[1], "b": worst[2]},
                  mean_abs_diff_pct=None if not rows else round(sum(r[3] for r in rows) / len(rows), 4),
                  first_over=[{"date": r[0], "a": r[1], "b": r[2], "diff_pct": round(r[3], 3)} for r in over[:10]])

    def sanity_nonneg(self, cid, s, name=None):
        neg = [(d, v) for d, v in s.items() if v is not None and v < 0]
        self._add(f"{cid}_nonneg", f"{name or cid}: no negative values", "pass" if not neg else "fail", detail=str(neg[:5]))

    def flag_jumps(self, cid, s, name=None, factor=10.0):
        j = S.jumps(s, factor=factor)
        recent = [x for x in j if x[0] >= S.add_days(self.last_day, -30)]
        # A 10x move inside the last 30 days blocks publishing until a human looks; older ones are history.
        self._add(f"{cid}_jumps", f"{name or cid}: day-over-day moves above {factor:g}x", "fail" if recent else ("warn" if j else "pass"),
                  detail=f"{len(j)} total, recent={recent[:3]}, first={j[:3]}")

    def failed(self):
        return any(c["status"] == "fail" for c in self.checks)

    def as_dict(self):
        return {"last_complete_day": self.last_day,
                "summary": {s: sum(1 for c in self.checks if c["status"] == s) for s in ("pass", "warn", "fail")},
                "checks": self.checks}

    def print(self):
        for c in self.checks:
            extra = c.get("max_diff_pct", c.get("diff_pct", ""))
            print(f"  [{c['status']:4}] {c['id']}: {extra} {c.get('detail', '')[:140] if c.get('detail') else ''}")
