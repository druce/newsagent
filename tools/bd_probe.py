"""Probe a URL through Bright Data exactly as lib.fetch.brightdata does, and
dump everything the pipeline normally throws away.

Usage:
    .venv/bin/python tools/bd_probe.py [URL] [--timeout 90] [--html-chars 2000]

Mirrors scrape_single_url_brightdata(): same SyncBrightDataClient kwargs
(token, timeout, web_unlocker_zone, auto_create_zones=True, validate_token=False),
same zone resolution (BRIGHTDATA_ZONE or None), same scrape_url() call. But
instead of collapsing the ScrapeResult to "bright data status=error", it prints
every attribute of the raw result, then the (text, html, final_url, error)
tuple that _interpret_result() would hand the pipeline, plus full tracebacks.
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import time
import traceback

from dotenv import load_dotenv

load_dotenv(".env")

from lib.fetch import brightdata as bd  # noqa: E402


def _dump_obj(obj, html_chars: int) -> None:
    print(f"  type: {type(obj).__module__}.{type(obj).__name__}")
    if dataclasses.is_dataclass(obj):
        fields = {f.name: getattr(obj, f.name, None) for f in dataclasses.fields(obj)}
    elif hasattr(obj, "model_dump"):
        fields = obj.model_dump()
    elif hasattr(obj, "__dict__"):
        fields = dict(vars(obj))
    else:
        fields = {n: getattr(obj, n) for n in dir(obj) if not n.startswith("_")
                  and not callable(getattr(obj, n, None))}
    for k, v in fields.items():
        if isinstance(v, (str, bytes)) and len(v) > html_chars:
            print(f"  {k}: <{type(v).__name__} len={len(v)}> {v[:html_chars]!r} …")
        else:
            print(f"  {k}: {v!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?", default="https://www.wsj.com/tech/ai")
    ap.add_argument("--timeout", type=int, default=bd._DEFAULT_TIMEOUT)
    ap.add_argument("--html-chars", type=int, default=2000,
                    help="truncate long string fields to this many chars")
    args = ap.parse_args()

    api_key = os.environ.get("BRIGHTDATA_API_KEY")
    zone = os.environ.get("BRIGHTDATA_ZONE") or None
    print(f"URL:      {args.url}")
    print(f"api key:  {'set (' + str(len(api_key)) + ' chars)' if api_key else 'NOT SET'}")
    print(f"zone:     {zone!r}")
    print(f"timeout:  {args.timeout}s")
    print(f"sdk:      SyncBrightDataClient={'present' if bd.SyncBrightDataClient else 'MISSING'}")
    try:
        import brightdata
        print(f"sdk ver:  {getattr(brightdata, '__version__', '?')}")
    except Exception:
        pass
    if not api_key or bd.SyncBrightDataClient is None:
        return

    result = None
    t0 = time.monotonic()
    try:
        with bd.SyncBrightDataClient(
            token=api_key,
            timeout=args.timeout,
            web_unlocker_zone=zone,
            auto_create_zones=True,
            validate_token=False,
        ) as c:
            try:
                result = c.scrape_url(args.url, zone=zone) if zone else c.scrape_url(args.url)
            except Exception:
                print(f"\n=== scrape_url RAISED after {time.monotonic() - t0:.1f}s ===")
                traceback.print_exc()
    except Exception:
        print(f"\n=== client setup/teardown RAISED after {time.monotonic() - t0:.1f}s ===")
        traceback.print_exc()
    elapsed = time.monotonic() - t0

    if result is not None:
        print(f"\n=== raw ScrapeResult ({elapsed:.1f}s) ===")
        _dump_obj(result, args.html_chars)

        print("\n=== _interpret_result() → what the pipeline sees ===")
        try:
            text, html, final_url, error = bd._interpret_result(args.url, result)
            print(f"  text:      {('len=' + str(len(text))) if text else None}")
            print(f"  html:      {('len=' + str(len(html))) if html else None}")
            print(f"  final_url: {final_url!r}")
            print(f"  error:     {error!r}")
        except Exception:
            traceback.print_exc()


if __name__ == "__main__":
    main()
