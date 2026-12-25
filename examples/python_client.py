"""Call the WingmanProtocol Agent Gateway over plain HTTP (free-tier key)."""
import json
import urllib.error
import urllib.request

BASE = "https://agent.wingmanprotocol.com"


def _post(path, payload, headers=None):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"content-type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"POST {path} failed: HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    except (OSError, ValueError) as e:  # unreachable, timed out, or not a JSON reply
        raise SystemExit(f"no usable answer from {BASE}{path}: {e}") from None


def main():
    key = _post("/keys/issue", {"email": "you@example.com", "tier": "free"})["api_key"]
    out = _post("/tools/mortgage",
                {"home_price": 400000, "annual_rate": 0.07, "down_payment": 80000},
                headers={"X-API-Key": key})
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
