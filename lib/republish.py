"""One-time history correction: make `published_articles.published_at` mean "ran in an
edition", rebuilt from the out/edition-*.md files on disk."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from lib.edition import _href, embed_missing_published
from lib.utilities import strip_tracking_params

_FILE_RE = re.compile(r"^edition-(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})(\d{2})\.md$")
# `_item_line` shape: [text](href) - _source_ ; images start with `!`, notes with `- `.
_ITEM_RE = re.compile(r"^\[(?:\\.|[^\]\\])*\]\((https?://\S+?)\) - _")


def rebuild_published(db_path: str, out_dir: Path, now: datetime, days: int = 14,
                      write: bool = False) -> dict:
    """Stamp rows whose url ran in an edition (earliest edition's time) and clear
    in-span rows that no edition carried. Writes only when `write=True`. When several
    edition files share a date (same-day re-runs / test renders) only the last by
    filename stamp counts; the others are listed under `skipped_files`. URLs are
    compared in their md (href-encoded, tracking-stripped) form, never decoded."""
    start_iso = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    editions: dict[str, int] = {}
    url_ts: dict[str, str] = {}
    by_date: dict[str, list[Path]] = {}
    for p in sorted(Path(out_dir).glob("edition-*.md")):
        m = _FILE_RE.match(p.name)
        if m:
            by_date.setdefault(m.group(1), []).append(p)
    skipped = [q.name for ps in by_date.values() for q in ps[:-1]]
    for p in sorted(ps[-1] for ps in by_date.values()):
        m = _FILE_RE.match(p.name)
        assert m
        ts = f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}"
        if ts < start_iso:
            continue
        urls = set()
        for line in p.read_text(encoding="utf-8").splitlines():
            im = _ITEM_RE.match(line)
            if im:
                urls.add(strip_tracking_params(im.group(1)))
        editions[p.name] = len(urls)
        for u in urls:
            if u not in url_ts or ts < url_ts[u]:
                url_ts[u] = ts

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT id, url, published_at FROM published_articles").fetchall()
        stamp: list[tuple[int, str]] = []
        clear: list[int] = []
        seen: set[str] = set()
        for rid, url, pub in rows:
            key = _href(strip_tracking_params(url))
            if key in url_ts:
                seen.add(key)
                # an older stamp from before the span (an older edition) stays
                if pub and pub < start_iso:
                    continue
                stamp.append((rid, url_ts[key]))
            elif pub and pub >= start_iso:
                clear.append(rid)
        result = {"editions": editions, "stamped": len(stamp), "cleared": len(clear),
                  "unmatched_urls": sorted(set(url_ts) - seen),
                  "skipped_files": sorted(skipped)}
        if write:
            with conn:
                for rid, ts in stamp:
                    conn.execute("UPDATE published_articles SET published_at=? WHERE id=?",
                                 (ts, rid))
                for rid in clear:
                    conn.execute("UPDATE published_articles SET published_at=NULL WHERE id=?",
                                 (rid,))
                embed_missing_published(conn, [r for r, _ in stamp])
        return result
    finally:
        conn.close()
