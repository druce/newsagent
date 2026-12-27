"""Synthetic `edition-<stamp>` session built from published_articles rows.

The edition runs the real `cluster` and `select` steps over every rated story, so
this builds a session that looks to them like a normal one whose `rate` step
finished: headline_data carries summaries, ratings and body embeddings.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import datetime

from lib.curate import _ORDER, _WHERE, window_start
from lib.embeddings import body_embedding_text, embed_texts
from lib.state import NewsletterAgentState

_POOL_COLS = ("id", "session_id", "url", "title", "short_summary", "summary",
              "site_name", "cat", "rating", "text_path", "manual", "selected", "published_at")

_STEP_MESSAGE = "edition: built from published_articles"


def pool_rows(db_path: str, since: str, window_start_iso: str) -> list[dict]:
    """Every rated or hand-added row in the session window, whatever its `selected`
    value (round 1 picks from all of them), in curate order. Rows already stamped by an earlier edition (published_at before the window) are
    out; stamps from this window's earlier runs stay in."""
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT {', '.join(_POOL_COLS)} FROM published_articles "
            f"WHERE {_WHERE} AND (rating IS NOT NULL OR manual = 1) "
            f"AND (published_at IS NULL OR published_at >= ?) "
            f"ORDER BY {_ORDER}", (since, window_start_iso)
        ).fetchall()
    return [dict(zip(_POOL_COLS, r)) for r in rows]


def backfill_text_paths(db_path: str, rows: list[dict]) -> int:
    """Fill NULL `text_path` from each row's session's latest checkpoint
    (matching the row url against a headline's final_url or url). Writes the DB
    and the row dicts; returns the number filled."""
    by_session: dict[str, list[dict]] = {}
    for r in rows:
        if not r.get("text_path"):
            by_session.setdefault(r["session_id"], []).append(r)
    filled = 0
    with sqlite3.connect(db_path) as conn:
        for sid, todo in by_session.items():
            rec = conn.execute(
                "SELECT state_data FROM agent_state WHERE session_id=? "
                "ORDER BY updated_at DESC, id DESC LIMIT 1", (sid,)).fetchone()
            if rec is None:
                continue
            paths: dict[str, str] = {}
            for h in json.loads(rec[0]).get("headline_data", []):
                tp = h.get("text_path")
                if tp:
                    for key in (h.get("final_url"), h.get("url")):
                        if key:
                            paths.setdefault(key, tp)
            for r in todo:
                tp = paths.get(r["url"])
                if tp:
                    conn.execute(
                        "UPDATE published_articles SET text_path=? WHERE id=?",
                        (tp, r["id"]))
                    r["text_path"] = tp
                    filled += 1
    return filled


def build_edition_session(
    db_path: str, now: datetime, since: str | None = None,
) -> tuple[str, list[dict]]:
    """Create and checkpoint the edition session; return (sid, pool rows)."""
    since = since or window_start(now)
    window_iso = datetime.strptime(since, "%Y-%m-%d-%H-%M-%S").isoformat()
    rows = pool_rows(db_path, since, window_iso)
    if not rows:
        raise ValueError(f"no rated articles since {since}")
    backfill_text_paths(db_path, rows)

    rated = [r["rating"] for r in rows if r["rating"] is not None]
    median = statistics.median(rated) if rated else 0.0
    texts = [body_embedding_text(r["title"] or "", r["text_path"],
                                 r["summary"] or r["short_summary"] or "")
             for r in rows]
    vectors = embed_texts(texts)

    sid = f"edition-{now:%Y-%m-%d-%H-%M-%S}"
    state = NewsletterAgentState(session_id=sid, db_path=db_path)
    state.headline_data = [{
        "pa_id": r["id"],
        "pinned": bool(r["manual"] and r["selected"]),
        "title": r["title"],
        "url": r["url"],
        "final_url": r["url"],
        "site_name": r["site_name"],
        "summary": r["summary"] or r["short_summary"] or "",
        "short_summary": r["short_summary"],
        "rating": median if r["rating"] is None else r["rating"],
        "text_path": r["text_path"],
        "cat": r["cat"],
        "embedding": v,
    } for r, v in zip(rows, vectors)]
    for step in state.steps:
        state.start_step(step.id)
        state.complete_step(step.id, message=_STEP_MESSAGE)
        if step.id == "rate":
            break
    state.save_checkpoint("rate")
    return sid, rows
