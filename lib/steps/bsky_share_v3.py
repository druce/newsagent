"""Post the sent beehiiv issue's stories to Bluesky and X (via Buffer) on a timer, then exit.

Run after `newsagent:sync-sent` (or `edition --sync-sent --yes`), which writes each sent
story's `final_headline` ("Kicker: headline", as the issue ran it) and `final_order`.
Each round takes the next story — older issue first, then issue order — among rows with
a `final_headline` stamped in the last `--hours` (36) and posts it to every channel still
'none' on it:

- Bluesky: `final_headline` (fitted to 300) as a link-preview card (v2's `post_item`);
- X: `final_headline` (fitted to 256) + " " + url, via Buffer's `createPost` shareNow.
  Needs BUFFER_API_KEY and BUFFER_CHANNEL_ID; without them (or with --no-x) X is skipped.

A failure on one channel marks only that channel failed (never retried). A network error
that kept the request from reaching the server (DNS, connection refused, connect timeout)
leaves that channel 'none' and the run moves on to the next story; rerun to retry it.
A Buffer rate limit leaves the row's X 'none' and turns X off for the rest of the run. Replaces the
deprecated `bsky_share_v2` and shares its lock, so only one poster runs per database.

    .venv/bin/python -m lib.steps.bsky_share_v3 --dry-run     # list, flag LONG, don't post
    .venv/bin/python -m lib.steps.bsky_share_v3               # every 300s until done
"""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import click
import httpx

from lib.bluesky.api import bsky_login
from lib.bsky_queue.poster import post_item
from lib.bsky_queue.published import (final_unposted, mark_failed, mark_posted, mark_x_failed,
                                      mark_x_posted, next_final_unposted)
from lib.bsky_queue.text import fit_post_text
from lib.buffer_api import BufferRateLimited, buffer_post
from lib.db import init_db
from lib.steps.bsky_share import _IMAGE_DIR, _is_auth_error
from lib.steps.bsky_share_v2 import _acquire_lock

BSKY_LIMIT = 300
X_LIMIT = 256   # X free = 280; X counts a URL as 23, plus the space before it
# The request never reached the server, so nothing was posted: safe to leave queued.
# A read timeout or dropped response is not here: that post may have gone out.
_NETWORK_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)


def x_text(row: dict) -> tuple[str, bool]:
    text, cut = fit_post_text(row["final_headline"], X_LIMIT)
    return f"{text} {row['url']}", cut


def _record(mark, db_path: str, row_id: int, value: str, what: str, tries: int = 5) -> None:
    """Record a live post, hard: an unrecorded row would be posted again next run.
    Retries a locked DB and finishes the write even if Ctrl-C lands mid-write."""
    for attempt in range(tries):
        try:
            mark(db_path, row_id, value)
            return
        except KeyboardInterrupt:
            mark(db_path, row_id, value)
            raise
        except sqlite3.OperationalError as exc:
            if attempt == tries - 1:
                col = "bsky_status='posted', bsky_uri" if what == "bsky" else "x_status='posted', x_id"
                raise click.ClickException(
                    f"Posted {value} but could not record it on published_articles id={row_id} "
                    f"({exc}). Run: UPDATE published_articles SET {col}='{value}' WHERE id={row_id};"
                ) from exc
            time.sleep(2)


def _post_bsky(db_path, row, session, relogin, image_dir) -> dict:
    text, cut = fit_post_text(row["final_headline"], BSKY_LIMIT)
    item = {"url": row["url"], "title": text}
    try:
        try:
            uri = post_item(session, item, image_dir)
        except Exception as exc:  # noqa: BLE001
            if relogin is None or not _is_auth_error(exc):
                raise
            session.update(relogin())
            uri = post_item(session, item, image_dir)
    except _NETWORK_ERRORS as exc:
        return {"ok": False, "network": True, "error": str(exc), "text": text, "truncated": cut}
    except Exception as exc:  # noqa: BLE001 — record any failure on the row
        mark_failed(db_path, row["id"], str(exc))
        return {"ok": False, "error": str(exc), "text": text, "truncated": cut}
    _record(mark_posted, db_path, row["id"], uri, "bsky")
    return {"ok": True, "uri": uri, "text": text, "truncated": cut}


def _post_x(db_path, row, x: dict) -> dict:
    text, cut = x_text(row)
    try:
        pid = buffer_post(text, api_key=x["api_key"], channel_id=x["channel_id"])
    except BufferRateLimited as exc:
        return {"ok": False, "rate_limited": True, "retry_after": exc.retry_after,
                "error": str(exc), "text": text, "truncated": cut}
    except _NETWORK_ERRORS as exc:
        return {"ok": False, "network": True, "error": str(exc), "text": text, "truncated": cut}
    except Exception as exc:  # noqa: BLE001
        mark_x_failed(db_path, row["id"], str(exc))
        return {"ok": False, "error": str(exc), "text": text, "truncated": cut}
    _record(mark_x_posted, db_path, row["id"], pid, "x")
    return {"ok": True, "id": pid, "text": text, "truncated": cut}


def post_next(db_path: str, since: str, session: dict, relogin=None, x: dict | None = None,
              image_dir: str | Path = _IMAGE_DIR, skip: set[int] | None = None) -> dict | None:
    """Post the next pending story (id not in `skip`) to each channel still 'none' on it;
    None when done.

    Returns the row plus `bsky` / `x` results (`None` = channel not attempted).
    """
    row = next((r for r in final_unposted(db_path, since, x=bool(x))
                if r["id"] not in (skip or ())), None)
    if row is None:
        return None
    out = {**row, "bsky": None, "x": None}
    if row["bsky_status"] == "none":
        out["bsky"] = _post_bsky(db_path, row, session, relogin, image_dir)
    if x and row["x_status"] == "none":
        out["x"] = _post_x(db_path, row, x)
    return out


def _long_flags(row: dict) -> str:
    n = len(row["final_headline"])
    flags = []
    if n > BSKY_LIMIT:
        flags.append(f"LONG bsky ({n} chars, truncated)")
    if n > X_LIMIT:
        flags.append(f"LONG X ({n} chars, truncated)")
    return ("  " + "; ".join(flags)) if flags else ""


def _x_config(no_x: bool) -> dict | None:
    if no_x:
        return None
    key, chan = os.environ.get("BUFFER_API_KEY"), os.environ.get("BUFFER_CHANNEL_ID")
    if not key or not chan:
        click.echo("X disabled: BUFFER_API_KEY / BUFFER_CHANNEL_ID not set.")
        return None
    return {"api_key": key, "channel_id": chan}


def _report(res: dict, left: int) -> None:
    head = res["final_headline"]
    for ch, name in (("bsky", "Bluesky"), ("x", "X")):
        r = res[ch]
        if r is None:
            continue
        cut = " (truncated)" if r["truncated"] else ""
        if r["ok"]:
            click.echo(f'{name}: posted #{res["final_order"]} "{head}"{cut}')
        elif r.get("network"):
            click.echo(f'{name}: network error #{res["final_order"]} "{head}": {r["error"]} '
                       "(left queued)")
        elif r.get("rate_limited"):
            click.echo(f"{name}: rate-limited (retry after {r['retry_after']}s); X off for this run.")
        else:
            click.echo(f'{name}: FAILED #{res["final_order"]} "{head}": {r["error"]}')
    click.echo(f"  {left} left.")


@click.command()
@click.option("--interval", default=300, show_default=True, help="Seconds between posts.")
@click.option("--hours", default=36, show_default=True,
              help="Only stories stamped (published_at) in the last N hours.")
@click.option("--db", "db_path", default="newsletter_agent.db", show_default=True)
@click.option("--dry-run", is_flag=True, help="List what would be posted, in order, and exit.")
@click.option("--no-x", is_flag=True, help="Post to Bluesky only.")
def cli(interval: int, hours: int, db_path: str, dry_run: bool, no_x: bool) -> None:
    """Post the sent issue's stories to Bluesky and X, in issue order."""
    init_db(db_path)
    since = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    x = _x_config(no_x)
    todo = final_unposted(db_path, since, x=bool(x))
    chans = "Bluesky + X" if x else "Bluesky"
    click.echo(f"{len(todo)} to post since {since} ({chans}), every {interval}s.")
    if not todo:
        click.echo("Nothing to post. (Run newsagent:sync-sent after the issue is sent.)")
        return
    if dry_run:
        for r in todo:
            pending = [c for c, s in (("bsky", r["bsky_status"]), ("x", r["x_status"]))
                       if s == "none" and (c == "bsky" or x)]
            click.echo(f'{r["final_order"]:>3}  [{",".join(pending)}]  {r["final_headline"]}'
                       f"{_long_flags(r)}")
        return

    username = os.environ.get("BSKY_USERNAME")
    secret = os.environ.get("BSKY_SECRET")
    if not username or not secret:
        raise click.ClickException("BSKY_USERNAME and BSKY_SECRET env vars are required.")

    def login() -> dict:
        return bsky_login(username, secret)

    lock = _acquire_lock(db_path)  # held (open) until the process exits
    session = login()
    skip: set[int] = set()  # rows that hit a network error: still queued, not retried this run
    try:
        while (res := post_next(db_path, since, session, relogin=login, x=x, skip=skip)):
            if res["x"] and res["x"].get("rate_limited"):
                x = None
            if any(r and r.get("network") for r in (res["bsky"], res["x"])):
                skip.add(res["id"])
            left = sum(r["id"] not in skip for r in final_unposted(db_path, since, x=bool(x)))
            _report(res, left)
            if not left:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        click.echo("\nStopped.")
    finally:
        lock.close()
    if skip:
        n = len(skip)
        click.echo(f"{n} {'story' if n == 1 else 'stories'} left queued after network errors; "
                   "rerun to retry.")


if __name__ == "__main__":
    cli()
