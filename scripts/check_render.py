"""Open the page in headless Chrome or Edge and confirm every block draws, in several views.

Serves the repo on localhost and loads index.html with ?render=all (no lazy loading). Fails when a block shows an
error, never draws, or the page has fewer blocks than index.html declares. Python and a browser only.

Usage: python scripts/check_render.py [--browser PATH]
"""
import argparse
import functools
import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWS = [("daily 1Y", "grain=d&range=365", 1280), ("weekly all USD", "grain=w&range=0&cur=usd", 1280),
         ("daily 30D", "grain=d&range=30", 1280), ("phone, weekly 90D", "grain=w&range=90", 500)]
CANDIDATES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]


def find_browser(explicit):
    for c in ([explicit] if explicit else []) + CANDIDATES:
        p = shutil.which(c) or (c if os.path.isfile(c) else None)
        if p:
            return p
    sys.exit("no Chrome, Chromium or Edge found; pass --browser")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def dump(browser, url, width):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as prof:
        r = subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
                            f"--user-data-dir={prof}", f"--window-size={width},900",
                            "--virtual-time-budget=20000", "--dump-dom", url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return r.stdout


def expected():
    with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
        src = f.read()
    ids = set(re.findall(r'<article class="card[^"]*" id="c-(\w+)"', src))
    for g in re.findall(r'data-charts="([^"]+)"', src):
        ids |= set(g.split(","))
    return ids


def check(dom):
    """-> {block id: 'drawn' | 'error' | 'stuck'}"""
    out = {}
    for m in re.finditer(r'<article\b([^>]*\bid="c-(\w+)"[^>]*)>(.*?)</article>', dom, re.S):
        out[m.group(2)] = "error" if "chart-error" in m.group(3) else "drawn" if 'data-drawn="1"' in m.group(1) else "stuck"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser")
    browser = find_browser(ap.parse_args().browser)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    want, bad = expected() | {f"mini{i}" for i in range(10)}, False

    def run(v):
        return v[0], check(dump(browser, f"http://127.0.0.1:{srv.server_address[1]}/?render=all&{v[1]}", v[2]))
    try:
        with ThreadPoolExecutor(2) as ex:
            for name, got in ex.map(run, VIEWS):
                wrong = {k: got.get(k, "missing") for k in sorted(want) if got.get(k) != "drawn"}
                bad |= bool(wrong)
                print(f"{'FAIL' if wrong else 'PASS'}  {name:18} {sum(v == 'drawn' for v in got.values())}/{len(want)} drawn {wrong or ''}")
    finally:
        srv.shutdown()
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
