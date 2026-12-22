"""HTTP and JSON-RPC helpers: timeouts, retries with exponential backoff, no third-party deps."""
import json
import random
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; l1-stats-pipeline/1.0)"
MAX_RETRY_AFTER = 60
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


class FetchError(RuntimeError):
    pass


def http_json(url, body=None, tries=5, timeout=60, base_delay=2.0):
    """GET (or POST when body is given) and parse JSON. Retries network errors and retryable statuses."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in RETRY_STATUS:
                break
            retry_after = e.headers.get("Retry-After") if e.headers else None
            if retry_after and retry_after.isdigit():
                if int(retry_after) > MAX_RETRY_AFTER:      # the server asked for a long pause: respect it
                    raise FetchError(f"{url}: {last}, asked to wait {retry_after}s") from None
                time.sleep(int(retry_after))
                continue
        except Exception as e:  # noqa: BLE001 (network, timeout, bad JSON)
            last = f"{type(e).__name__}: {e}"
        if attempt < tries - 1:
            time.sleep(base_delay * (2 ** attempt) + random.random())
    raise FetchError(f"{url}: {last}")


def rpc(url, method, params=None, tries=5, timeout=60):
    j = http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method,
                        "params": params if params is not None else {}}, tries=tries, timeout=timeout)
    if "error" in j:
        raise FetchError(f"{method}: {j['error']}")
    return j["result"]
