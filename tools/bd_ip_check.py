"""Reproduce the Bright Data "403: Access from this IP is not allowed" error
without the SDK, and produce a report you can paste into a support ticket.

Usage:
    .venv/bin/python tools/bd_ip_check.py [--url URL] [--zone ZONE] [--out FILE]

What it does (each step forced over IPv4 and, if available, IPv6, because
macOS rotates temporary IPv6 addresses and an IPv4-only allowlist will reject
requests that leave over IPv6):

  1. Egress IP: which public address Bright Data sees (api.ipify.org / api6.ipify.org).
  2. Account API: GET https://api.brightdata.com/zone/get_active_zones
     (the call the SDK makes at startup — tests the API token's IP allowlist).
  3. Web Unlocker: POST https://api.brightdata.com/request
     {"zone": ZONE, "url": URL, "format": "raw"} — the exact request the
     pipeline's download step makes (SDK default zone is "sdk_unlocker").

The API key is never printed; only its length and last 4 chars.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import sys

import httpx
from dotenv import load_dotenv

load_dotenv(".env")

API = "https://api.brightdata.com"
# Bright Data's own test page (returns plain text describing the exit node).
DEFAULT_URL = "https://geo.brdtest.com/welcome.txt"
FAMILIES = {"IPv4": "0.0.0.0", "IPv6": "::"}


def _client(local_address: str, timeout: float) -> httpx.Client:
    return httpx.Client(
        transport=httpx.HTTPTransport(local_address=local_address, retries=0),
        timeout=timeout,
    )


def _fmt_resp(r: httpx.Response, body_chars: int = 600) -> list[str]:
    lines = [f"    HTTP {r.status_code} {r.reason_phrase}  ({r.elapsed.total_seconds():.1f}s)"]
    for k, v in r.headers.items():
        if k.lower().startswith(("x-", "server", "date", "content-type")):
            lines.append(f"    {k}: {v}")
    body = r.text.strip().replace("\n", "\n      ")
    if len(body) > body_chars:
        body = body[:body_chars] + " …"
    lines.append(f"    body: {body}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--zone", default=os.environ.get("BRIGHTDATA_ZONE") or "sdk_unlocker")
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--out", default=None, help="also write the report to this file")
    args = ap.parse_args()

    key = os.environ.get("BRIGHTDATA_API_KEY")
    out: list[str] = []
    p = out.append

    p("Bright Data IP-allowlist diagnostic")
    p(f"  time (UTC): {dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}")
    p(f"  host:       {platform.system()} {platform.release()}, Python {platform.python_version()}, httpx {httpx.__version__}")
    p(f"  api key:    {'set, len=' + str(len(key)) + ', ends …' + key[-4:] if key else 'NOT SET'}")
    p(f"  zone:       {args.zone}")
    p(f"  test URL:   {args.url}")
    if not key:
        print("\n".join(out))
        return 2
    auth = {"Authorization": f"Bearer {key}"}

    # Zone configuration as Bright Data reports it (read-only). The zone
    # password is redacted so the report is safe to send to support.
    p("")
    p(f"=== zone '{args.zone}' configuration (read-only API) ===")
    with httpx.Client(timeout=30) as c:
        for path in (f"/zone/status?zone={args.zone}",
                     f"/zone/whitelist?zone={args.zone}",
                     f"/zone/blacklist?zone={args.zone}",
                     f"/zone?zone={args.zone}"):
            try:
                r = c.get(API + path, headers=auth)
                body = r.text
                try:
                    data = r.json()
                    if isinstance(data, dict) and "password" in data:
                        data["password"] = "<redacted>"
                    body = json.dumps(data)
                except ValueError:
                    pass
                p(f"  GET {path} -> HTTP {r.status_code}  {body[:500]}")
            except Exception as exc:  # noqa: BLE001
                p(f"  GET {path} -> failed: {type(exc).__name__}: {exc}")

    for fam, local in FAMILIES.items():
        p("")
        p(f"=== {fam} ===")
        try:
            c = _client(local, args.timeout)
        except Exception as exc:  # noqa: BLE001
            p(f"  (cannot bind {fam}: {exc})")
            continue
        with c:
            # 1. egress IP
            ip_url = "https://api.ipify.org" if fam == "IPv4" else "https://api6.ipify.org"
            try:
                ip = c.get(ip_url, timeout=15).text.strip()
                p(f"  1. egress IP: {ip}")
            except Exception as exc:  # noqa: BLE001
                p(f"  1. egress IP: unavailable ({type(exc).__name__}: {exc}) — skipping {fam}")
                continue

            # 2. account API
            p(f"  2. GET {API}/zone/get_active_zones")
            try:
                r = c.get(f"{API}/zone/get_active_zones", headers=auth)
                out.extend(_fmt_resp(r, 300))
            except Exception as exc:  # noqa: BLE001
                p(f"    request failed: {type(exc).__name__}: {exc}")

            # 3. web unlocker
            payload = {"zone": args.zone, "url": args.url, "format": "raw"}
            p(f"  3. POST {API}/request  {json.dumps(payload)}")
            try:
                r = c.post(f"{API}/request", headers=auth, json=payload)
                out.extend(_fmt_resp(r))
            except Exception as exc:  # noqa: BLE001
                p(f"    request failed: {type(exc).__name__}: {exc}")

    report = "\n".join(out)
    print(report)
    if args.out:
        with open(args.out, "w") as f:
            f.write(report + "\n")
        print(f"\n(report written to {args.out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
