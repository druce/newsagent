import sqlite3
from datetime import datetime

import pytest

from lib import edition
from lib.db import init_db
from lib.republish import rebuild_published


def _item(url, text="Kick: Thing \\[x\\]"):
    return f"[{text}]({url}) - _Src_\n- Alt kickers: a | b | c\n"


def _md(tmp_path, name, *urls):
    body = "# T\n\n![](../download/x.jpg)\n[Pic](https://img.com/i.jpg)\n" + "\n".join(_item(u) for u in urls)
    (tmp_path / name).write_text(body)


def _row(db, url, pub=None):
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO published_articles(session_id,url,title,short_summary,published_at)"
                  " VALUES('s',?,'t','s',?)", (url, pub))


def _pub(db, url):
    with sqlite3.connect(db) as c:
        return c.execute("SELECT published_at, embedding FROM published_articles WHERE url=?",
                         (url,)).fetchone()


@pytest.fixture(autouse=True)
def _embed(monkeypatch):
    monkeypatch.setattr(edition, "embed_texts", lambda ts: [[1.0] for _ in ts])


@pytest.fixture
def db(tmp_db):
    init_db(tmp_db)
    return tmp_db


NOW = datetime(2026, 11, 29)


def test_rebuild_dry_run_writes_nothing(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x")
    _row(db, "https://a.com/x")
    r = rebuild_published(db, tmp_path, NOW)
    assert r["stamped"] == 1
    assert _pub(db, "https://a.com/x") == (None, None)


def test_rebuild_stamps_edition_urls_and_clears_send_only(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x?utm_source=y")
    _row(db, "https://a.com/x", "2026-11-27T18:30:00")
    _row(db, "https://b.com/z", "2026-11-27T18:30:00")
    _row(db, "https://old.com/o", "2026-01-01T00:00:00")
    r = rebuild_published(db, tmp_path, NOW, write=True)
    assert _pub(db, "https://a.com/x") == ("2026-11-28T10:07:29", "[1.0]")
    assert _pub(db, "https://b.com/z")[0] is None
    assert _pub(db, "https://old.com/o")[0] == "2026-01-01T00:00:00"
    assert r["stamped"] == 1 and r["cleared"] == 1


def test_rebuild_earliest_edition_wins_and_keeps_older_stamp(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x", "https://c.com/c")
    _md(tmp_path, "edition-2026-11-27-090000.md", "https://a.com/x")
    _row(db, "https://a.com/x")
    _row(db, "https://c.com/c", "2026-01-01T00:00:00")
    rebuild_published(db, tmp_path, NOW, write=True)
    assert _pub(db, "https://a.com/x")[0] == "2026-11-27T09:00:00"
    assert _pub(db, "https://c.com/c")[0] == "2026-01-01T00:00:00"


def test_rebuild_ignores_image_links_and_old_files(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x")
    _md(tmp_path, "edition-2026-10-01-100000.md", "https://old.com/o")
    r = rebuild_published(db, tmp_path, NOW)
    assert list(r["editions"]) == ["edition-2026-11-28-100729.md"]
    assert r["editions"]["edition-2026-11-28-100729.md"] == 1


def test_rebuild_reports_unmatched_urls_and_unescapes(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x%28y%29", "https://nope.com/n")
    _row(db, "https://a.com/x(y)")
    r = rebuild_published(db, tmp_path, NOW)
    assert r["unmatched_urls"] == ["https://nope.com/n"] and r["stamped"] == 1


def test_rebuild_uses_only_last_file_per_date(db, tmp_path):
    _md(tmp_path, "edition-2026-11-28-070000.md", "https://a.com/x", "https://b.com/test")
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/x")
    _row(db, "https://a.com/x")
    _row(db, "https://b.com/test")
    r = rebuild_published(db, tmp_path, NOW, write=True)
    assert r["skipped_files"] == ["edition-2026-11-28-070000.md"]
    assert list(r["editions"]) == ["edition-2026-11-28-100729.md"]
    assert _pub(db, "https://a.com/x")[0] == "2026-11-28T10:07:29"
    assert _pub(db, "https://b.com/test")[0] is None


def test_rebuild_matches_literal_percent_urls_without_decoding(db, tmp_path):
    # the md carries the href form; a db url with a literal %28 matches it as-is
    # (decoding the md side would turn it into "(" and miss).
    _md(tmp_path, "edition-2026-11-28-100729.md", "https://a.com/p%28q")
    _row(db, "https://a.com/p%28q")
    r = rebuild_published(db, tmp_path, NOW, write=True)
    assert r["stamped"] == 1 and r["unmatched_urls"] == []
