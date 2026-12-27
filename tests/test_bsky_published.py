"""Tests for lib/bsky_queue/published.py — bsky_* helpers over published_articles."""
import sqlite3

from lib.bsky_queue.published import mark_failed, mark_posted, next_unposted, unposted
from lib.db import init_db

SID = "2026-11-15-18-00-07"
_n = 0


def _insert(db, **cols) -> int:
    global _n
    init_db(db)
    _n += 1
    row = {"session_id": SID, "url": f"https://ex.com/{_n}", "title": f"T{_n}",
           "short_summary": f"S{_n}", "selected": 1, "rating": 1.0}
    row.update(cols)
    keys = ", ".join(row)
    qs = ", ".join("?" for _ in row)
    with sqlite3.connect(db) as conn:
        return conn.execute(
            f"INSERT INTO published_articles ({keys}) VALUES ({qs})",
            tuple(row.values()),
        ).lastrowid


def _bsky(db, row_id):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT bsky_status, bsky_uri, bsky_error, bsky_attempts "
            "FROM published_articles WHERE id=?", (row_id,)).fetchone()


def test_next_unposted_picks_highest_rated_selected_none(tmp_db):
    _insert(tmp_db, rating=3.0)
    best = _insert(tmp_db, rating=9.0)
    _insert(tmp_db, rating=99.0, selected=0)
    _insert(tmp_db, rating=99.0, session_id="2026-11-15-07-00-14")
    _insert(tmp_db, rating=99.0, bsky_status="posted")
    _insert(tmp_db, rating=99.0, bsky_status="failed")
    row = next_unposted(tmp_db, SID)
    assert row["id"] == best
    assert set(row) >= {"id", "url", "title", "short_summary", "rating"}


def test_null_rating_sorts_last(tmp_db):
    _insert(tmp_db, rating=None)
    rated = _insert(tmp_db, rating=1.0)
    assert next_unposted(tmp_db, SID)["id"] == rated


def test_next_unposted_none_when_exhausted(tmp_db):
    init_db(tmp_db)
    assert next_unposted(tmp_db, SID) is None
    assert unposted(tmp_db, SID) == []


def test_unposted_lists_in_rating_order(tmp_db):
    a = _insert(tmp_db, rating=1.0)
    b = _insert(tmp_db, rating=5.0)
    assert [r["id"] for r in unposted(tmp_db, SID)] == [b, a]


def test_mark_posted_and_failed_update_row_and_drop_it_from_queue(tmp_db):
    a = _insert(tmp_db, rating=2.0)
    b = _insert(tmp_db, rating=1.0)
    mark_posted(tmp_db, a, "at://x/1")
    mark_failed(tmp_db, b, "boom" * 1000)
    assert _bsky(tmp_db, a) == ("posted", "at://x/1", None, 1)
    status, uri, err, attempts = _bsky(tmp_db, b)
    assert (status, uri, len(err), attempts) == ("failed", None, 2000, 1)
    assert unposted(tmp_db, SID) == []


# ── v3: sent-issue queue (final_headline) ─────────────────────────────────
from lib.bsky_queue.published import (final_unposted, mark_x_failed, mark_x_posted,
                                      next_final_unposted)

SINCE = "2026-12-19T00:00:00"
NEW = "2026-12-20T10:00:00"


def test_final_queue_order_and_filters(tmp_db):
    a = _insert(tmp_db, final_headline="A", final_order=2, published_at=NEW, rating=9.0)
    b = _insert(tmp_db, final_headline="B", final_order=1, published_at=NEW, rating=0.1)
    _insert(tmp_db, final_headline=None, final_order=3, published_at=NEW)
    _insert(tmp_db, final_headline="", final_order=3, published_at=NEW)
    _insert(tmp_db, final_headline="D", final_order=4, published_at=NEW,
            bsky_status="posted", x_status="posted")
    _insert(tmp_db, final_headline="E", final_order=5, published_at="2026-12-18T09:00:00")
    _insert(tmp_db, final_headline="F", final_order=6, published_at=None)
    assert [r["id"] for r in final_unposted(tmp_db, SINCE)] == [b, a]
    assert next_final_unposted(tmp_db, SINCE)["id"] == b


def test_final_queue_older_issue_first(tmp_db):
    late = _insert(tmp_db, final_headline="L", final_order=1, published_at=NEW)
    early = _insert(tmp_db, final_headline="E", final_order=9, published_at="2026-12-19T09:00:00")
    assert [r["id"] for r in final_unposted(tmp_db, SINCE)] == [early, late]


def test_final_row_pending_until_both_channels_done(tmp_db):
    b = _insert(tmp_db, final_headline="B", final_order=1, published_at=NEW)
    mark_posted(tmp_db, b, "at://b")
    row = next_final_unposted(tmp_db, SINCE)
    assert row["id"] == b and (row["bsky_status"], row["x_status"]) == ("posted", "none")
    assert next_final_unposted(tmp_db, SINCE, x=False) is None
    mark_x_posted(tmp_db, b, "buf1")
    assert next_final_unposted(tmp_db, SINCE) is None


def test_v2_posted_row_still_pending_for_x(tmp_db):
    r = _insert(tmp_db, final_headline="R", final_order=1, published_at=NEW, bsky_status="posted")
    assert [x["id"] for x in final_unposted(tmp_db, SINCE)] == [r]
    assert final_unposted(tmp_db, SINCE, x=False) == []


def test_mark_x_failed_and_posted(tmp_db):
    r = _insert(tmp_db, final_headline="R", final_order=1, published_at=NEW)
    mark_x_failed(tmp_db, r, "boom")
    with sqlite3.connect(tmp_db) as c:
        assert c.execute("SELECT x_status, x_error FROM published_articles WHERE id=?",
                         (r,)).fetchone() == ("failed", "boom")
    with sqlite3.connect(tmp_db) as c:
        c.execute("UPDATE published_articles SET x_status='none' WHERE id=?", (r,))
    mark_x_posted(tmp_db, r, "buf9")
    with sqlite3.connect(tmp_db) as c:
        assert c.execute("SELECT x_status, x_id, x_error FROM published_articles WHERE id=?",
                         (r,)).fetchone() == ("posted", "buf9", None)
