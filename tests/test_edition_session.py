"""Tests for lib/edition_session.py — synthetic session from curated rows."""
import sqlite3
from datetime import datetime

import pytest

import lib.edition_session as es
from lib.db import init_db
from lib.edition_session import (backfill_text_paths, build_edition_session,
                                 pool_rows)
from lib.embeddings import body_embedding_text
from lib.gui import list_sessions
from lib.state import NewsletterAgentState, StepStatus

SINCE = "2026-11-28-12-00-00"
SID_IN = "2026-11-29-07-00-00"
NOW = datetime(2026, 11, 29, 9, 0)


def _insert(db, **cols) -> int:
    init_db(db)
    row = {"session_id": SID_IN, "title": "Title", "selected": 1,
           "short_summary": "short", "summary": "bullets", "cat": "AI",
           "rating": 1.0}
    row.update(cols)
    keys = ", ".join(row)
    qs = ", ".join("?" for _ in row)
    with sqlite3.connect(db) as conn:
        return conn.execute(
            f"INSERT INTO published_articles ({keys}) VALUES ({qs})",
            tuple(row.values())).lastrowid


@pytest.fixture
def embedded(monkeypatch):
    seen: list[str] = []

    def fake(texts):
        seen.extend(texts)
        return [[float(len(t)), 1.0] for t in texts]
    monkeypatch.setattr(es, "embed_texts", fake)
    return seen


def _load(db, sid):
    return NewsletterAgentState(session_id=sid, db_path=db).load_latest_from_db()


def test_body_embedding_text(tmp_path):
    f = tmp_path / "b.txt"
    f.write_text("BODY")
    assert body_embedding_text("T", str(f), "fb") == "T\n\nBODY"
    assert body_embedding_text("T", str(f), "fb", max_chars=4) == "T\n\nB"
    assert body_embedding_text("T", str(tmp_path / "no.txt"), "fb") == "T\nfb"
    assert body_embedding_text("T", None, "fb") == "T\nfb"
    f.write_text("")
    assert body_embedding_text("T", str(f), "fb") == "T\nfb"


def test_pool_is_every_rated_story_an_earlier_edition_did_not_run(tmp_db):
    _insert(tmp_db, url="A")
    _insert(tmp_db, url="B", published_at="2026-11-28T09:00")
    _insert(tmp_db, url="C", published_at="2026-11-29T09:10")
    _insert(tmp_db, url="D", selected=0)
    _insert(tmp_db, url="E", selected=0, rating=None)            # never rated
    _insert(tmp_db, url="F", manual=1, rating=None)              # added by hand
    _insert(tmp_db, url="G", session_id="2026-11-28-07-00-00")   # before the window
    rows = pool_rows(tmp_db, SINCE, "2026-11-28T12:00:00")
    assert {r["url"] for r in rows} == {"A", "C", "D", "F"}


def test_hand_added_story_the_editor_deselected_is_not_pinned(tmp_db, embedded):
    _insert(tmp_db, url="on", manual=1)
    _insert(tmp_db, url="off", manual=1, selected=0)
    sid, _ = build_edition_session(tmp_db, NOW, since=SINCE)
    assert {h["url"]: h["pinned"] for h in _load(tmp_db, sid).headline_data} == {
        "on": True, "off": False}


def test_backfill_text_paths_from_agent_state(tmp_db):
    rid = _insert(tmp_db, url="https://x/1")
    st = NewsletterAgentState(session_id=SID_IN, db_path=tmp_db)
    st.headline_data = [{"url": "https://other", "text_path": "download/o.txt"},
                        {"url": "https://orig", "final_url": "https://x/1",
                         "text_path": "download/x.txt"}]
    st.save_checkpoint("rate")
    rows = pool_rows(tmp_db, SINCE, "2026-11-28T12:00:00")
    assert backfill_text_paths(tmp_db, rows) == 1
    assert rows[0]["text_path"] == "download/x.txt"
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT text_path FROM published_articles WHERE id=?",
                            (rid,)).fetchone()[0] == "download/x.txt"
    assert backfill_text_paths(tmp_db, rows) == 0


def test_build_session_manual_row_gets_summary_and_rating(tmp_db, embedded):
    _insert(tmp_db, url="r1", rating=1.0)
    _insert(tmp_db, url="r3", rating=3.0)
    mid = _insert(tmp_db, url="man", manual=1, summary="", rating=None,
                  short_summary="S")
    sid, rows = build_edition_session(tmp_db, NOW, since=SINCE)
    assert sid == "edition-2026-11-29-09-00-00" and len(rows) == 3
    hs = _load(tmp_db, sid).headline_data
    h = next(x for x in hs if x["url"] == "man")
    assert h["summary"] == "S" and h["rating"] == 2.0 and h["pinned"] is True
    assert h["pa_id"] == mid and h["final_url"] == "man" and h["embedding"]
    assert next(x for x in hs if x["url"] == "r1")["pinned"] is False


def test_build_session_uses_body_text_when_file_exists(tmp_db, tmp_path, embedded):
    f = tmp_path / "b.txt"
    f.write_text("BODY")
    _insert(tmp_db, url="u", text_path=str(f))
    build_edition_session(tmp_db, NOW, since=SINCE)
    assert embedded == ["Title\n\nBODY"]


def test_build_session_missing_text_file_falls_back(tmp_db, tmp_path, embedded):
    _insert(tmp_db, url="u", text_path=str(tmp_path / "gone.txt"))
    build_edition_session(tmp_db, NOW, since=SINCE)
    assert embedded == ["Title\nbullets"]


def test_build_session_marks_start_through_rate_complete(tmp_db, embedded):
    _insert(tmp_db, url="u")
    sid, _ = build_edition_session(tmp_db, NOW, since=SINCE)
    st = _load(tmp_db, sid)
    ids = [s.id for s in st.steps]
    for s in st.steps[: ids.index("rate") + 1]:
        assert s.status == StepStatus.COMPLETE
        assert s.status_message == "edition: built from published_articles"
    assert st.get_step("cluster").status == StepStatus.NOT_STARTED


def test_build_session_empty_pool_raises(tmp_db):
    init_db(tmp_db)
    with pytest.raises(ValueError, match="no rated articles"):
        build_edition_session(tmp_db, NOW)


def test_list_recent_sessions_skips_edition(tmp_db):
    init_db(tmp_db)
    for sid in ("2026-11-29-07-00-00", "edition-2026-11-29-09-00-00"):
        NewsletterAgentState(session_id=sid, db_path=tmp_db).save_checkpoint("start")
    assert NewsletterAgentState.list_recent_sessions(tmp_db, limit=1) == [
        "2026-11-29-07-00-00"]
    assert NewsletterAgentState.list_recent_sessions(
        tmp_db, limit=1, include_edition=True) == ["edition-2026-11-29-09-00-00"]


def test_gui_list_sessions_flags_edition(tmp_db):
    init_db(tmp_db)
    for sid in ("2026-11-29-07-00-00", "edition-2026-11-29-09-00-00"):
        NewsletterAgentState(session_id=sid, db_path=tmp_db).save_checkpoint("start")
    flags = {r["session_id"]: r["edition"] for r in list_sessions(tmp_db)}
    assert flags == {"2026-11-29-07-00-00": False,
                     "edition-2026-11-29-09-00-00": True}
