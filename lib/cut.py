"""newsagent:cut — the deterministic half of proposing cuts from the live beehiiv draft.

The session running /newsagent:cut does the judging (house-style §5). This module gives it:

- `cut_count`: how many to propose (`/cut n` → exactly n; `/cut` → max(N-50, 5), keeping ≥40);
- `build_context`: the draft's items, numbered by `lib.check.parse` (so #N matches /check),
  joined by URL to `published_articles` rows from the last `days` days (rating, cat,
  manual/pipeline/missing), plus the last `issues` sent issues before this draft's own
  edition (each distinct `published_at` stamp is one issue; `edition --sync-sent` keeps those
  stamps equal to what the sent beehiiv issues carried), URL repeats, stored-embedding
  story neighbours in those issues, and within-draft duplicate candidates;
- `archive_dump`: a running archive of draft dumps named by local fetch time.

Everything here is a hint for the session; nothing here decides a cut.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np

from lib.check import DEFAULT_DB, parse
from lib.sent_sync import url_key as _sync_key

TARGET = 50          # /cut aims for this many items
FLOOR = 40           # ... but the default never leaves fewer than this
MIN_CUT = 5          # ... and proposes at least this many when it can
DAYS = 7             # DB rows considered for the draft's metadata
ISSUES = 7           # prior sent issues checked for repeats
PRIOR_COS = 0.70     # story-neighbour floor (crossdedupe's shortlist threshold)
DRAFT_COS = 0.75     # within-draft duplicate floor
ARCHIVE_DIR = Path(__file__).resolve().parents[1] / "beehiiv-dumps"


def cut_count(n_items: int, n: Optional[int] = None) -> int:
    """Number of cuts to propose for a draft of `n_items` linked items."""
    if n is not None:
        if n < 0:
            raise ValueError("n must be >= 0")
        return min(n, n_items)
    return max(0, min(max(n_items - TARGET, MIN_CUT), n_items - FLOOR))


def archive_dump(dump: dict, archive_dir: Path = ARCHIVE_DIR) -> Path:
    """Copy the dump to <archive_dir>/YYYY-MM-DD-HH-MM.json (local time of the fetch)."""
    fetched = dump.get("fetched_at")
    try:
        ts = datetime.fromisoformat(fetched.replace("Z", "+00:00")).astimezone() if fetched else datetime.now()
    except ValueError:
        ts = datetime.now()
    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    p = archive_dir / f"{ts:%Y-%m-%d-%H-%M}.json"
    p.write_text(json.dumps(dump, ensure_ascii=False, indent=1))
    return p


def url_key(url: str) -> str:
    """sent_sync's key (tracking-stripped, href-encoded) without a trailing slash."""
    return _sync_key(url).rstrip("/")


def _vec(s: Optional[str]) -> Optional[np.ndarray]:
    if not s:
        return None
    v = np.asarray(json.loads(s), dtype=float)
    n = np.linalg.norm(v)
    return v / n if n else None


_COLS = ("url", "title", "short_summary", "site_name", "cat", "rating", "selected", "manual",
         "published_at", "session_id", "embedding")


def _rows(conn: sqlite3.Connection, where: str, args: tuple) -> list[dict]:
    return [dict(zip(_COLS, r)) for r in
            conn.execute(f"SELECT {', '.join(_COLS)} FROM published_articles WHERE {where}", args)]


def build_context(dump: dict, db_path: str = DEFAULT_DB, *, n: Optional[int] = None,
                  now: Optional[datetime] = None, days: int = DAYS, issues: int = ISSUES) -> dict:
    now = now or datetime.now()
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    parsed = parse(dump)
    secs = {s["n"]: s["headline"] for s in parsed["sections"]}
    with sqlite3.connect(db_path) as conn:
        recent = _rows(conn, "published_at >= ? OR substr(session_id, 1, 10) >= ?", (since, since[:10]))
        by_key = {url_key(r["url"]): r for r in recent}
        items = []
        for it in parsed["items"]:
            url = it["href"]
            row = by_key.get(url_key(url)) if url else None
            items.append({
                "n": it["n"], "section": it["section"], "headline": secs.get(it["section"]),
                "kicker": it["kicker"], "summary": it["summary"], "source": it["source"],
                "host": it["host"], "url": url,
                "db": "missing" if row is None else ("manual" if row["manual"] else "pipeline"),
                "rating": row["rating"] if row else None, "cat": row["cat"] if row else None,
                "published_at": row["published_at"] if row else None,
                "_vec": _vec(row["embedding"]) if row else None})

        stamps = Counter(i["published_at"] for i in items if i["published_at"])
        edition = stamps.most_common(1)[0][0] if stamps else None
        prior_stamps = [r[0] for r in conn.execute(
            "SELECT DISTINCT published_at FROM published_articles WHERE published_at IS NOT NULL "
            "AND selected = 1 AND (? IS NULL OR published_at < ?) ORDER BY published_at DESC LIMIT ?",
            (edition, edition, issues))]
        prior = _rows(conn, f"selected = 1 AND published_at IN ({','.join('?' * len(prior_stamps))})",
                      tuple(prior_stamps)) if prior_stamps else []

    prior.sort(key=lambda r: (r["published_at"], r["url"]), reverse=True)
    pv = [(r, _vec(r["embedding"])) for r in prior]
    pv = [(r, v) for r, v in pv if v is not None]
    prior_keys = {url_key(r["url"]): r["published_at"] for r in prior}
    for i in items:
        i["ran"] = prior_keys.get(url_key(i["url"])) if i["url"] else None
        sims = []
        if i["_vec"] is not None:
            for r, v in pv:
                c = float(i["_vec"] @ v)
                if c >= PRIOR_COS and url_key(r["url"]) != url_key(i["url"]):
                    sims.append({"cos": round(c, 2), "published_at": r["published_at"], "url": r["url"],
                                 "title": r["short_summary"] or r["title"], "site": r["site_name"]})
        i["prior_similar"] = sorted(sims, key=lambda s: -s["cos"])[:3]

    pairs = []
    for a in range(len(items)):
        for b in range(a + 1, len(items)):
            A, B = items[a], items[b]
            same = bool(A["url"] and B["url"] and url_key(A["url"]) == url_key(B["url"]))
            cos = float(A["_vec"] @ B["_vec"]) if A["_vec"] is not None and B["_vec"] is not None else None
            if same or (cos is not None and cos >= DRAFT_COS):
                pairs.append({"a": A["n"], "b": B["n"], "same_link": same,
                              "cos": round(cos, 2) if cos is not None else None})
    for i in items:
        del i["_vec"]

    N = len(items)
    k = cut_count(N, n)
    return {"N": N, "cut": k, "left": N - k, "explicit_n": n is not None,
            "post": dump.get("post") or {}, "fetched_at": dump.get("fetched_at"),
            "edition": edition, "days": days,
            "prior_issues": [{"published_at": s, "items": sum(r["published_at"] == s for r in prior)}
                             for s in prior_stamps],
            "items": items, "draft_similar": pairs,
            "prior_rows": [{k2: r[k2] for k2 in ("published_at", "url", "title", "short_summary", "site_name")}
                           for r in prior]}


def render_view(ctx: dict) -> str:
    """Compact view for the session: header, one line per item, then the prior issues."""
    L = [f"Cut {ctx['cut']} of {ctx['N']} → {ctx['left']} left"
         + (" (explicit n)" if ctx["explicit_n"] else ""),
         f"draft: {ctx['post'].get('title')!r} fetched {ctx['fetched_at']} | edition stamp: {ctx['edition']}",
         "prior issues: " + (", ".join(f"{p['published_at']} ({p['items']})" for p in ctx["prior_issues"])
                             or "none"), ""]
    sec = None
    for it in ctx["items"]:
        if it["section"] != sec:
            sec = it["section"]
            L.append(f"## S{sec} {it['headline'] or '(no headline)'}")
        tags = []
        if it["db"] == "missing":
            tags.append("NOT IN DB")
        else:
            if it["db"] == "manual":
                tags.append("MANUAL")
            tags.append(f"rating {it['rating']:.1f}" if it["rating"] is not None else "rating -")
            if it["cat"]:
                tags.append(it["cat"])
        if it["ran"]:
            tags.append(f"RAN {it['ran']}")
        for s in it["prior_similar"]:
            tags.append(f"~{s['cos']} {s['published_at'][:10]} {s['title']!r} ({s['site']})")
        k = f"{it['kicker']} :: " if it["kicker"] else "(no kicker) :: "
        L.append(f"#{it['n']} {k}{it['summary']} - {it['source']} <{it['host']}> | " + " | ".join(tags))
    L.append("")
    L.append("## Possible duplicates in this draft")
    for p in ctx["draft_similar"]:
        L.append(f"#{p['a']} / #{p['b']}: " + ("same link" if p["same_link"] else f"cos {p['cos']}"))
    if not ctx["draft_similar"]:
        L.append("none found by link or stored embedding")
    L.append("")
    L.append("## Prior issues (selected rows, newest first)")
    cur = None
    for r in ctx["prior_rows"]:
        if r["published_at"] != cur:
            cur = r["published_at"]
            L.append(f"### {cur}")
        L.append(f"- {r['short_summary'] or r['title']} ({r['site_name']}) <{r['url']}>")
    return "\n".join(L) + "\n"
