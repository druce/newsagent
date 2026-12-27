"""Tests for lib/finish.py — the issue folder, the markdown and the stamps."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import lib.edition as edition_mod
import lib.finish as fin
from lib.round2 import Round2App
from lib.state import NewsletterAgentState
from tests.test_edition_md_to_html import conv
from tests.test_round2 import ISSUE, SID, _it, _titled, _write_result, run  # noqa: F401 — fixture

NOW = datetime(2026, 12, 26, 9, 0, 0)
WINDOW = "2026-12-25T12:00:00"


@pytest.fixture
def go(run, tmp_path, monkeypatch):  # noqa: F811
    db, rd = run
    monkeypatch.setattr(edition_mod, "embed_texts", lambda texts: [[1.0, 0.0] for _ in texts])
    imgs = tmp_path / "download" / "edition-images"
    imgs.mkdir(parents=True)

    def fake(urls, cache_dir):
        out = {}
        for i in urls:
            (imgs / f"{i}.jpg").write_bytes(b"x")
            out[i] = (None, "logo") if i == 5 else (imgs / f"{i}.jpg", "")
        return out
    monkeypatch.setattr(fin, "fetch_item_images", fake)

    def finish(**kw):
        state = NewsletterAgentState(session_id=SID, db_path=db).load_latest_from_db()
        return fin.finish_issue(state, rd, db, tmp_path / "out", WINDOW, kw.pop("now", NOW), **kw)
    return finish


def _app(run):  # noqa: F811
    return Round2App(SID, run[0], run[1], 5)


def _stamps(db):
    with sqlite3.connect(db) as conn:
        return dict(conn.execute("SELECT id, published_at FROM published_articles "
                                 "WHERE published_at IS NOT NULL"))


def test_folder_markdown_and_stamps(run, go, tmp_path):  # noqa: F811
    app = _app(run)
    app.check({"id": 3, "checked": False})
    app.check({"id": 7, "checked": True})
    app.done({})
    res = go()
    folder = tmp_path / "out" / "editions" / "2026-12-26-090000"
    assert res["path"] == folder / "issue.md"
    assert {p.name for p in folder.iterdir()} == {
        "issue.md", "round1.json", "issue-edit.json", "issue-final.json", "fixes.json"}
    latest = tmp_path / "out" / "latest-edition.md"
    assert latest.resolve() == res["path"].resolve() and not Path(latest.readlink()).is_absolute()
    md = res["path"].read_text()
    assert [i for i in range(1, 10) if f"x.com/{i})" in md] == [1, 2, 4, 5, 7]
    assert set(_stamps(run[0])) == {1, 2, 4, 5, 7}
    assert "[line 7](https://x.com/7) - _BBC News_" in md  # restored, no kicker typed
    notes = [l for l in md.splitlines() if l.startswith("- ")]
    assert notes == ['- Check: possible duplicate of "Kicker 1"',
                     "- Check: no content: summary from headline only"]
    assert res["missing_images"] == {5: "logo"} and "logo" not in md


def test_every_image_is_found_by_the_importer(run, go, tmp_path):  # noqa: F811
    _app(run).done({})
    html, n = conv.convert(go()["path"].read_text(), str(tmp_path))
    srcs = [s.split("'")[0] for s in html.split("src='file://")[1:]]
    assert n["items"] == 5 and n["imgs"] == 4 and all(Path(s).is_file() for s in srcs)


def test_record_files(run, go):  # noqa: F811
    issue = _titled(ISSUE)
    issue["clusters"][0]["items"][0]["summary"] = "It’s out"
    _write_result(run[1], issue)
    app = _app(run)
    app.edit({"id": 2, "field": "summary", "value": "The U.S. says no"})
    app.dismiss({"id": 2, "key": "flag"})
    app.done({})
    res = go()
    folder = res["path"].parent
    assert res["fixes"] == 2  # ...but the report counts only this issue's stories
    read = lambda n: json.loads((folder / n).read_text())  # noqa: E731
    assert read("issue-edit.json")["benched"][0]["reason"] == "Regional: no wider stake"
    assert read("issue-final.json")["clusters"][0]["items"][1]["summary"] == "The U.S. says no"
    f = read("fixes.json")
    assert [x["old"] for x in f["before_round2"] if x["where"] == "summary"] == ["It’s out"]
    assert [x["new"] for x in f["at_finish"]] == ["The US says no"]
    assert len(f["before_round2"]) > 1  # the passed-over stories' labels too...
    assert [x["id"] for x in f["unresolved"]["stories"]] == [4]
    r1 = {r["id"]: r for r in read("round1.json")}
    assert len(r1) == 9 and r1[9]["rating"] == 9.0 and {"mmr", "picked", "section"} <= set(r1[9])


def test_finish_twice_moves_the_stamps(run, go, tmp_path):  # noqa: F811
    _app(run).done({})
    go()
    app = _app(run)
    app.check({"id": 1, "checked": False})
    app.done({})
    res = go(now=datetime(2026, 12, 26, 9, 30))
    assert res["stamped"]["released"] == 1
    assert _stamps(run[0]) == {i: "2026-12-26T09:30:00" for i in (2, 3, 4, 5)}
    assert len(list((tmp_path / "out" / "editions").iterdir())) == 2


def test_refuses_without_round2_or_after_a_new_issue_edit(run, go, tmp_path):  # noqa: F811
    with pytest.raises(ValueError, match="run --round2 first"):
        go()
    _app(run).done({})
    _write_result(run[1], {**_titled(ISSUE), "subtitle": "Newer"})
    with pytest.raises(ValueError, match="run --round2 first"):
        go()
    assert _stamps(run[0]) == {} and not (tmp_path / "out").exists()
    res = go(as_edited=True)
    assert res["issue"]["subtitle"] == "Newer" and set(_stamps(run[0])) == {1, 2, 3, 4, 5}


def test_deleted_story_is_named(run, go):  # noqa: F811
    _app(run).done({})
    with sqlite3.connect(run[0]) as conn:
        conn.execute("DELETE FROM published_articles WHERE id = 2")
    with pytest.raises(ValueError, match=r"\[2\]"):
        go()


def test_gc_leaves_the_issue_folder(run, go, tmp_path, monkeypatch):  # noqa: F811
    from click.testing import CliRunner

    from lib.steps.gc import cli as gc_cli
    _app(run).done({})
    path = go(images=False)["path"]
    with sqlite3.connect(run[0]) as conn:
        conn.execute("UPDATE agent_state SET updated_at = '2026-01-01T00:00:00'")
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(gc_cli, ["--db", run[0], "--older-than", "30", "--yes"])
    assert res.exit_code == 0, res.output
    assert not run[1].exists() and path.exists()


def _url(db, i):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT url FROM published_articles WHERE id=?", (i,)).fetchone()[0]


def test_edited_link_is_rendered_and_stored(run, go, monkeypatch):  # noqa: F811
    seen, fake = {}, fin.fetch_item_images
    monkeypatch.setattr(fin, "fetch_item_images",
                        lambda urls, cache_dir: seen.update(urls) or fake(urls, cache_dir=cache_dir))
    app = _app(run)
    app.edit({"id": 1, "field": "url", "value": "https://ap.org/new"})
    app.done({})
    md = go()["path"].read_text()
    assert "(https://ap.org/new)" in md and "x.com/1)" not in md
    assert seen[1] == "https://ap.org/new"  # the image comes from the new article
    assert _url(run[0], 1) == "https://ap.org/new"  # sync-sent matches sent stories by URL
    assert 1 in _stamps(run[0])
    go()  # re-running is a no-op
    assert _url(run[0], 1) == "https://ap.org/new"


def test_edited_link_taken_since_round2_stops_finish(run, go, tmp_path):  # noqa: F811
    app = _app(run)
    app.edit({"id": 1, "field": "url", "value": "https://ap.org/new"})
    app.done({})
    with sqlite3.connect(run[0]) as conn:
        conn.execute("INSERT INTO published_articles (id, session_id, url, title) "
                     "VALUES (50, 's', 'https://ap.org/new', 'T50')")
    with pytest.raises(ValueError, match="https://ap.org/new"):
        go()
    assert _stamps(run[0]) == {} and not (tmp_path / "out").exists()
    assert _url(run[0], 1) == "https://x.com/1"
