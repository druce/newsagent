"""newsagent:check — each draft item's source facts, for the review's fact-check pass.

Joins every linked item in a beehiiv draft dump to its `published_articles` row by URL
(tracking-stripped, trailing slash ignored, as edition --sync-sent does) and returns the
row's title, its bullet `summary` (the facts summarize extracted) and the start of the
downloaded article text (`text_path`). Items added by hand in beehiiv have no row.

Kept out of lib/check.py because lib.sent_sync imports lib.check.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from lib.check import DEFAULT_DB, parse
from lib.sent_sync import url_key

ROOT = Path(__file__).resolve().parents[1]
CHARS = 2500  # article text per item: enough for the lede and key numbers


def _key(url: str) -> str:
    return url_key(url).rstrip("/")


def _excerpt(path: Optional[str], chars: int) -> Optional[str]:
    if not path:
        return None
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    try:
        text = " ".join(p.read_text(errors="replace").split())
    except OSError:
        return None
    if not text:
        return None
    return text if len(text) <= chars else text[:chars].rstrip() + "…"


def item_sources(dump: dict, db_path: str = DEFAULT_DB, chars: int = CHARS) -> list[dict]:
    """One row per draft item: {n, kicker, summary, source, href, found, title, facts, text}."""
    items = parse(dump)["items"]
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT url, title, summary, text_path FROM published_articles").fetchall()
    by_key = {_key(u): (t, s, tp) for u, t, s, tp in rows if u}
    out = []
    for it in items:
        row = by_key.get(_key(it["href"])) if it["href"] else None
        out.append({"n": it["n"], "kicker": it["kicker"], "summary": it["summary"], "source": it["source"],
                    "href": it["href"], "found": row is not None,
                    "title": row[0] if row else None, "facts": (row[1] or "").strip() if row else None,
                    "text": _excerpt(row[2], chars) if row else None})
    return out


def render_sources(rows: list[dict]) -> str:
    """sources.md: per item, the draft line, then the source's title, facts and text excerpt."""
    lines = ["Source facts per item, for the fact-check pass. The article text is cut to its start;",
             "a fact absent here may still be further down the article, so flag it rather than fix it.", ""]
    for r in rows:
        k = f"{r['kicker']} :: " if r["kicker"] else "(no kicker) :: "
        lines.append(f"#{r['n']} {k}{r['summary']} - {r['source']}")
        if not r["found"]:
            lines += ["   (not in published_articles: added in beehiiv or its link changed; no source facts)", ""]
            continue
        lines.append(f"   title: {r['title']}")
        if r["facts"]:
            lines.append("   facts:")
            lines += [f"     {ln}" for ln in r["facts"].splitlines() if ln.strip()]
        lines.append(f"   text: {r['text']}" if r["text"] else
                     "   (no article text: the summary may be from the headline only)")
        lines.append("")
    return "\n".join(lines)
