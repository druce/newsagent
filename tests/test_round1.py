"""Tests for lib/round1.py — the edition's round 1 page (pick stories)."""
import json
import sqlite3

import pytest

import lib.round1 as r1
from lib.db import init_db
from lib.review_server import ReviewError
from lib.round1 import Round1App, drafting_started, mmr_baseline, render_page, round1_model
from lib.state import NewsletterAgentState

SID = "edition-2026-12-26-08-00-00"


@pytest.fixture
def run(tmp_db, tmp_path, monkeypatch):
    """Six stories, ratings 6..1 (A = 0-2, B = 3-5), 4 added by hand; MMR kept 0, 1, 4."""
    monkeypatch.setattr(r1, "embed_texts", lambda texts: [[1.0, 0.0] if "s0" in t or "s3" in t
                                                          else [0.0, 1.0 + i] if "s1" in t
                                                          else [-1.0, -1.0 * i]
                                                          for i, t in enumerate(texts)])
    init_db(tmp_db)
    ids = []
    with sqlite3.connect(tmp_db) as conn:
        for i in range(6):
            ids.append(conn.execute(
                "INSERT INTO published_articles (session_id, url, title, short_summary, summary, "
                "site_name, cat, rating, selected) VALUES ('2026-12-26-07-00-11', ?, ?, ?, ?, "
                "'X', 'A', ?, 0)", (f"https://x.com/{i}", f"T{i}", f"s{i}", f"- b{i}", 6.0 - i)
            ).lastrowid)
    st = NewsletterAgentState(session_id=SID, db_path=tmp_db)
    st.headline_data = [{
        "title": f"T{i}", "url": f"https://x.com/{i}", "final_url": f"https://x.com/{i}",
        "site_name": "X", "short_summary": f"s{i}", "summary": f"- b{i}\n- c{i}",
        "rating": float(6 - i), "cluster_name": "A" if i < 3 else "B", "pa_id": ids[i],
        "pinned": i == 4,
    } for i in range(6)]
    from lib.steps.select import _set_sections
    _set_sections(st, [0, 1, 4])
    for s in ("cluster", "select"):
        st.start_step(s)
        st.complete_step(s)
    st.save_checkpoint("select")
    rd = tmp_path / "runs" / SID
    rd.mkdir(parents=True)
    (rd / "mmr-kept.json").write_text(json.dumps([0, 1, 4]))
    return tmp_db, rd


def _load(db):
    return NewsletterAgentState(session_id=SID, db_path=db).load_latest_from_db()


def _app(run, **kw):
    return Round1App(SID, run[0], run[1], min_rating=kw.pop("min_rating", 1.5))


def _stories(app):
    m = app.model()
    return {s["idx"]: s for sec in m["sections"] for s in sec["stories"]}


def _db_row(db, url):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        r = conn.execute("SELECT * FROM published_articles WHERE url=?", (url,)).fetchone()
        return dict(r) if r else None


def _err(fn, *a):
    with pytest.raises(ReviewError) as e:
        fn(*a)
    return e.value


def test_default_checks_order_and_low_flag(run):
    app = _app(run)
    m = app.model()
    assert m["total"] == 6 and m["mmr_count"] == 3
    assert [s["label"] for s in m["sections"]] == ["A", "B"]
    st = _stories(app)
    assert [i for i in st if st[i]["checked"]] == [0, 1, 4]
    assert [i for i in st if st[i]["low"]] == [5]
    assert st[4]["pinned"] and st[0]["url"] == "https://x.com/0"
    assert not any(s["low"] for s in _stories(_app(run, min_rating=0.5)).values())


def test_pinned_story_is_never_low(run):
    db, rd = run
    st = _load(db)
    st.headline_data[4]["rating"] = 0.1
    st.save_checkpoint("select")
    assert not _stories(_app(run))[4]["low"]


def test_choices_survive_restart(run):
    app = _app(run)
    assert app.choose({"idx": 3, "checked": True}) == {"idx": 3, "checked": True}
    app.choose({"idx": 0, "checked": False})
    st = _stories(_app(run))
    assert [i for i in st if st[i]["checked"]] == [1, 3, 4]
    assert json.loads((run[1] / "round1.json").read_text())["choices"] == {"3": True, "0": False}


@pytest.mark.parametrize("body", [{}, {"idx": 9, "checked": True}, {"idx": -1, "checked": True},
                                  {"idx": True, "checked": True}, {"idx": 1, "checked": 1}])
def test_choose_rejects_bad_input(run, body):
    assert _err(_app(run).choose, body).status == 400
    assert not (run[1] / "round1.json").exists()


def test_page_shows_line_and_bullets_escaped(run):
    db, _ = run
    st = _load(db)
    st.headline_data[0].update(short_summary='<b>&"x"', summary="- <i>one\n- two")
    st.headline_data[1].update(short_summary="no content", summary="- no content")
    st.save_checkpoint("select")
    page = _app(run).page()
    assert "&lt;b&gt;&amp;&quot;x&quot;" in page and "<b>&" not in page
    assert "- &lt;i&gt;one<br>- two" in page
    assert ">T1</a>" in page and "no content" not in page
    for i in range(6):
        assert f'data-idx="{i}"' in page
    assert "rated &lt; 1.5" in page and "kicker" not in page.lower()


def test_similar_pairs_go_both_ways(run):
    st = _stories(_app(run))
    assert st[0]["similar"] == [3] and 0 in st[3]["similar"]
    assert 'data-sim="3"' in _app(run).page()


def test_page_opens_when_embedding_fails(run, monkeypatch):
    def boom(texts):
        raise RuntimeError("no network")
    monkeypatch.setattr(r1, "embed_texts", boom)
    app = _app(run)
    assert all(s["similar"] == [] for s in _stories(app).values())
    assert "s0" in app.page()


def test_edit_changes_db_and_session(run):
    db, _ = run
    res = _app(run).update({"idx": 2, "url": "https://y.com/new", "short_summary": "New  line",
                            "site_name": "Y"})
    assert "New line" in res["html"] and 'data-idx="2"' in res["html"]
    row = _db_row(db, "https://y.com/new")
    assert (row["short_summary"], row["site_name"]) == ("New line", "Y")
    h = _load(db).headline_data[2]
    assert (h["final_url"], h["url"], h["short_summary"], h["site_name"]) == (
        "https://y.com/new", "https://y.com/new", "New line", "Y")


def test_edit_errors(run):
    app = _app(run)
    e = _err(app.update, {"idx": 2, "url": "ftp://x", "short_summary": "a", "site_name": ""})
    assert e.status == 400
    e = _err(app.update, {"idx": 2, "url": "https://x.com/0", "short_summary": "a"})
    assert e.status == 409
    assert _load(run[0]).headline_data[2]["url"] == "https://x.com/2"


def test_add_story_lands_checked_in_its_section(run):
    db, _ = run
    app = _app(run)
    res = app.create({"url": "https://new.com/a", "short_summary": "Fresh", "site_name": "",
                      "section": "B"})
    assert res == {"idx": 6}
    s = _stories(_app(run))[6]
    assert s["checked"] and s["pinned"] and s["rating"] == 3.5 and s["site"] == "new.com"
    h = _load(db).headline_data[6]
    row = _db_row(db, "https://new.com/a")
    assert h["cluster_name"] == "B" and h["pa_id"] == row["id"]
    assert row["manual"] == 1 and row["selected"] == 1
    app.choose({"idx": 6, "checked": False})
    app.done({})
    assert 6 not in [r["id"] for r in _load(db).newsletter_section_data]


def test_add_story_errors(run):
    app = _app(run)
    new = {"url": "https://new.com/a", "short_summary": "Fresh", "section": "B"}
    assert _err(app.create, {**new, "section": "Nope"}).status == 400
    e = _err(app.create, {**new, "url": "https://x.com/3"})
    assert e.status == 409 and "already in this list" in str(e) and "s3" in str(e)
    assert _db_row(run[0], "https://new.com/a") is None
    assert len(_load(run[0]).headline_data) == 6


def test_done_applies_saved_choices(run):
    db, rd = run
    app = _app(run)
    app.choose({"idx": 3, "checked": True})
    app.choose({"idx": 1, "checked": False})
    res = app.done({"keep": [0]})  # a stale tab's own list is ignored
    assert res["message"] == ("Round 1 applied: 3 of 6 selected (MMR 3, +1 added, "
                              "−1 removed).")
    st = _load(db)
    assert sorted(r["id"] for r in st.newsletter_section_data) == [0, 3, 4]
    assert res["sections"] == {"A": 1, "B": 2}
    assert (rd / "final-cut.json").exists()


def test_done_with_nothing_checked(run):
    app = _app(run)
    for i in (0, 1, 4):
        app.choose({"idx": i, "checked": False})
    e = _err(app.done, {})
    assert e.status == 400 and "at least one" in str(e)
    assert len(_load(run[0]).newsletter_section_data) == 3


def test_refuses_changes_after_drafting_started(run):
    app = _app(run)
    assert not drafting_started(run[1])
    d = run[1] / "edition-draft-results"
    d.mkdir()
    (d / "batch-000.json").write_text("{}")
    assert drafting_started(run[1])
    for fn, body in ((app.choose, {"idx": 1, "checked": False}), (app.done, {}),
                     (app.create, {"url": "https://n.com", "short_summary": "a", "section": "A"}),
                     (app.update, {"idx": 1, "url": "https://n.com", "short_summary": "a"})):
        e = _err(fn, body)
        assert e.status == 409 and "drafting" in str(e)


def test_baseline_falls_back_without_mmr_kept(run):
    (run[1] / "mmr-kept.json").unlink()
    assert mmr_baseline(_load(run[0]), run[1]) == [0, 1, 4]
