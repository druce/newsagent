"""Bluesky share state on `published_articles` (used by `lib.steps.bsky_share_v2`).

Writes the `bsky_status / bsky_uri / bsky_error / bsky_attempts` columns. A row
is postable while `selected=1 AND bsky_status='none'`; posting flips it to
'posted' or 'failed', so each row is tried at most once per run (no retry).
v1's `bsky_queue` table is not read or written here.

The `final_*` queue (used by `lib.steps.bsky_share_v3`) is the sent beehiiv issue:
rows with a `final_headline` (written by `edition --sync-sent`) stamped since a cutoff,
pending while Bluesky or (when X is on) X is still 'none'; older issue first, then
`final_order`. `mark_x_*` write the `x_status / x_id / x_error` columns.
"""
from __future__ import annotations

import sqlite3

_COLS = "id, url, title, short_summary, rating"
_WHERE = "session_id = ? AND bsky_status = 'none' AND selected = 1"
_ORDER = "rating DESC NULLS LAST, id"


def unposted(db_path: str, session_id: str) -> list[dict]:
    """Every postable row of the session, highest rating first."""
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT {_COLS} FROM published_articles WHERE {_WHERE} ORDER BY {_ORDER}",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def next_unposted(db_path: str, session_id: str) -> dict | None:
    """The highest-rated postable row of the session, or None."""
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT {_COLS} FROM published_articles WHERE {_WHERE} "
            f"ORDER BY {_ORDER} LIMIT 1",
            (session_id,),
        ).fetchone()
    return dict(row) if row else None


def mark_posted(db_path: str, row_id: int, uri: str) -> None:
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.execute(
            "UPDATE published_articles SET bsky_status='posted', bsky_uri=?, "
            "bsky_error=NULL, bsky_attempts=bsky_attempts+1 WHERE id=?",
            (uri, row_id),
        )


def mark_failed(db_path: str, row_id: int, error: str) -> None:
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.execute(
            "UPDATE published_articles SET bsky_status='failed', bsky_error=?, "
            "bsky_attempts=bsky_attempts+1 WHERE id=?",
            (str(error)[:2000], row_id),
        )


_FINAL_COLS = "id, url, final_headline, final_order, published_at, rating, bsky_status, x_status"
_FINAL_WHERE = ("final_headline IS NOT NULL AND final_headline != '' AND published_at >= ? "
                "AND (bsky_status = 'none' OR (? AND x_status = 'none'))")
_FINAL_ORDER = "published_at, final_order, id"


def final_unposted(db_path: str, since: str, x: bool = True) -> list[dict]:
    """Sent-issue rows stamped at/after `since` still pending on Bluesky (or X, if `x`)."""
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT {_FINAL_COLS} FROM published_articles WHERE {_FINAL_WHERE} "
            f"ORDER BY {_FINAL_ORDER}", (since, int(x))).fetchall()
    return [dict(r) for r in rows]


def next_final_unposted(db_path: str, since: str, x: bool = True) -> dict | None:
    rows = final_unposted(db_path, since, x)
    return rows[0] if rows else None


def newest_final_stamp(db_path: str) -> str | None:
    """published_at of the newest synced issue."""
    with sqlite3.connect(db_path, timeout=30) as conn:
        return conn.execute("SELECT MAX(published_at) FROM published_articles "
                            "WHERE final_headline IS NOT NULL").fetchone()[0]


def mark_x_posted(db_path: str, row_id: int, post_id: str) -> None:
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.execute(
            "UPDATE published_articles SET x_status='posted', x_id=?, x_error=NULL WHERE id=?",
            (post_id, row_id))


def mark_x_failed(db_path: str, row_id: int, error: str) -> None:
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.execute(
            "UPDATE published_articles SET x_status='failed', x_error=? WHERE id=?",
            (str(error)[:2000], row_id))
