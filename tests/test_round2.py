"""Tests for lib/round2.py — the edition's round 2 page (final pick from finished items)."""
import json
import sqlite3

import pytest

from lib.db import init_db
from lib.review_server import ReviewError
from lib.round2 import FINAL_FILE, Round2App
from lib.state import NewsletterAgentState

SID = "edition-2026-12-26-08-00-00"
LOOP = {"iterations": 0, "scores": [8.5], "feedbacks": [""], "accepted": True}


def _it(i, **kw):
    return {"id": i, "kicker": f"Kicker {i}", "summary": f"Company {i} ships a product to buyers",
            "source": "Reuters", "alt_kickers": [f"alt {i}a", f"alt {i}b"], "flag": None, **kw}


ISSUE = {
    "subtitle": "Born to be wild", "subtitle_alts": ["Home alone", "Wild things"], "notes": [],
    "clusters": [
        {"cat": "Agents", "title": "Out of control group", "title_alts": ["Rogues' gallery"],
         "items": [_it(1), _it(2, flag='possible duplicate of "Kicker 1"'), _it(3, flag="weak: rating 2")]},
        {"cat": "Chips", "title": "Gray market gold rush", "title_alts": ["Chip shot"],
         "items": [_it(4, flag="no content: summary from headline only"), _it(5)]}],
    "benched": [_it(6, cat="Chips", reason="Regional: no wider stake")], **LOOP}


@pytest.fixture
def run(tmp_db, tmp_path):
    """Stories 1-6 went to the issue edit (6 benched); 7-9 were not picked in round 1."""
    init_db(tmp_db)
    with sqlite3.connect(tmp_db) as conn:
        for i in range(1, 10):
            conn.execute("INSERT INTO published_articles (id, session_id, url, title, short_summary) "
                         "VALUES (?, 's', ?, ?, ?)", (i, f"https://x.com/{i}", f"T{i}", f"line {i}"))
    names = {7: "Agents", 8: "Chips raw", 9: "Nowhere"}
    st = NewsletterAgentState(session_id=SID, db_path=tmp_db)
    st.headline_data = [{
        "pa_id": i, "title": f"T{i}", "url": f"https://x.com/{i}", "final_url": f"https://x.com/{i}",
        "site_name": "BBC", "short_summary": f"line {i}", "summary": "- b", "rating": float(i),
        "cluster_name": names.get(i, "Chips raw" if i > 3 else "Agents")} for i in range(1, 10)]
    st.start_step("select")
    st.complete_step("select")
    st.save_checkpoint("select")
    rd = tmp_path / "runs" / SID
    for d in ("edition-issue-batches", "edition-issue-results"):
        (rd / d).mkdir(parents=True)
    (rd / "edition-issue-batches" / "batch-000.json").write_text(json.dumps(
        {"kind": "edition-issue-loop", "ids": [1, 2, 3, 4, 5, 6], "kicker_count": 2,
         "max_items": 5, "pinned_ids": []}))
    _write_result(rd, _titled(ISSUE))
    (rd / "sections.json").write_text(json.dumps([
        {"cat": "Agents", "items": [{"id": 1}, {"id": 2}, {"id": 3}]},
        {"cat": "Chips raw", "items": [{"id": 4}, {"id": 5}, {"id": 6}]}]))
    return tmp_db, rd


def _titled(issue):
    return {**issue, "subtitle_alts": [*issue["subtitle_alts"], "s3", "s4", "s5"], "clusters": [
        {**c, "title_alts": [*c["title_alts"], "Spare"]} for c in issue["clusters"]]}


def _write_result(rd, issue):
    (rd / "edition-issue-results" / "batch-000.json").write_text(json.dumps(issue))


def _app(run):
    return Round2App(SID, run[0], run[1], max_items=5)


def _rows(app):
    return {r["id"]: r for c in app.model()["sections"] for r in c["rows"]}


def _order(app):
    return [[r["id"] for r in c["rows"]] for c in app.model()["sections"]]


def _flags(app, i):
    return [f["text"] for f in app.model()["view"]["flags"].get(str(i), [])]


def _final(run):
    return json.loads((run[1] / FINAL_FILE).read_text())


def _err(fn, *a):
    with pytest.raises(ReviewError) as e:
        fn(*a)
    return e.value


def test_default_rows_checks_and_sections(run):
    app = _app(run)
    rows = _rows(app)
    assert [i for i, r in rows.items() if r["checked"]] == [1, 2, 3, 4, 5]
    assert {i for i, r in rows.items() if not r["round1"]} == {7, 8, 9}
    # benched under its cat; round 1 rejects where most of their section went, else last
    assert _order(app) == [[1, 2, 3, 7], [4, 5, 6, 9, 8]]
    assert rows[6]["note"] == "left out by the edit: Regional: no wider stake"
    assert rows[9]["note"] == "not picked in round 1 (Nowhere)"
    assert (rows[7]["kicker"], rows[7]["summary"], rows[7]["source"]) == ("", "line 7", "BBC News")
    assert app.model()["max_items"] == 5


def test_only_live_flags_show(run):
    app = _app(run)
    assert _flags(app, 2) == ['possible duplicate of "Kicker 1"']
    assert _flags(app, 3) == []  # keeping it settled the cut suggestion
    assert _flags(app, 4) == ["no content: summary from headline only"]
    app.edit({"id": 1, "field": "kicker", "value": "Renamed"})
    assert _flags(app, 2) == ['possible duplicate of "Renamed"']
    res = app.check({"id": 1, "checked": False})
    assert "2" not in res["view"]["flags"] and _flags(app, 2) == []


def test_benched_duplicate_is_flagged_once_restored(run):
    issue = _titled(ISSUE)
    issue["benched"] = [_it(6, cat="Chips", reason='duplicate of "Kicker 5"')]
    _write_result(run[1], issue)
    app = _app(run)
    assert _flags(app, 6) == []
    app.check({"id": 6, "checked": True})
    assert _flags(app, 6) == ['duplicate of "Kicker 5"']


def test_dismiss(run):
    app = _app(run)
    key = app.model()["view"]["flags"]["4"][0]["key"]
    app.dismiss({"id": 4, "key": key})
    assert _flags(app, 4) == [] == _flags(_app(run), 4)
    app.edit({"id": 5, "field": "kicker", "value": "Bye bye"})
    key = app.model()["view"]["flags"]["5"][0]["key"]
    app.dismiss({"id": 5, "key": key})
    assert _flags(app, 5) == []
    app.edit({"id": 5, "field": "kicker", "value": "No no"})
    assert len(_flags(app, 5)) == 1


def test_swap_kicker_title_subtitle(run):
    app = _app(run)
    res = app.swap({"id": 1, "alt": "alt 1b"})
    assert (res["value"], res["alts"]) == ("alt 1b", ["alt 1a", "Kicker 1"])
    res = app.swap({"section": 0, "alt": "Rogues' gallery"})
    assert (res["value"], res["alts"][0]) == ("Rogues' gallery", "Out of control group")
    res = app.swap({"subtitle": True, "alt": "Home alone"})
    assert res["value"] == "Home alone" and "Born to be wild" in res["alts"]
    assert _err(app.swap, {"id": 1, "alt": "gone"}).status == 409


def test_typed_kicker_keeps_the_original_on_offer(run):
    app = _app(run)
    app.edit({"id": 1, "field": "kicker", "value": "My"})
    res = app.edit({"id": 1, "field": "kicker", "value": "  My   own\njoke "})
    assert res["value"] == "My own joke" and res["alts"] == ["alt 1a", "alt 1b", "Kicker 1"]
    res = app.edit({"id": 1, "field": "kicker", "value": "Kicker 1"})
    assert res["alts"] == ["alt 1a", "alt 1b"]
    assert app.edit({"id": 1, "field": "kicker", "value": ""})["value"] == ""


def test_edit_other_fields(run):
    app = _app(run)
    app.edit({"id": 1, "field": "summary", "value": "New headline"})
    app.edit({"id": 1, "field": "source", "value": "AP"})
    app.title({"section": 1, "value": "Chips ahoy"})
    app.subtitle({"value": "New sub"})
    m = _app(run).model()  # survived a restart
    r = _rows(app)[1]
    assert (r["summary"], r["source"]) == ("New headline", "AP")
    assert m["sections"][1]["title"] == "Chips ahoy" and m["subtitle"] == "New sub"


@pytest.mark.parametrize("body", [
    {"id": 1, "field": "summary", "value": "  "}, {"id": 1, "field": "source", "value": ""},
    {"id": 1, "field": "url", "value": "x"}, {"id": 99, "field": "kicker", "value": "x"},
    {"id": True, "field": "kicker", "value": "x"}, {"id": 1, "field": "kicker", "value": 3}])
def test_edit_rejects(run, body):
    assert _err(_app(run).edit, body).status == 400


def test_bad_sections_and_checks(run):
    app = _app(run)
    assert _err(app.title, {"section": 5, "value": "x"}).status == 400
    assert _err(app.check, {"id": 1, "checked": 1}).status == 400
    assert _err(app.move, {"id": 1, "section": -1}).status == 400
    assert _err(app.move, {"id": 1, "section": 0, "before": 4}).status == 400


def test_move(run):
    app = _app(run)
    assert app.move({"id": 3, "section": 0, "before": 1})["order"] == [3, 1, 2, 7]
    assert app.move({"id": 3, "section": 0, "after": 2})["order"] == [1, 2, 3, 7]
    # to another section: after its last selected story, ahead of the unselected ones
    assert app.move({"id": 1, "section": 1})["order"] == [4, 5, 1, 6, 9, 8]
    assert _order(app)[0] == [2, 3, 7]
    assert app.move({"id": 1, "section": 1, "before": 1})["order"] == [4, 5, 1, 6, 9, 8]


def test_stale_title_and_subtitle_hints(run):
    app = _app(run)
    v = app.model()["view"]
    assert v["titles"] == [[], []] and v["subtitle"] == []
    app.check({"id": 1, "checked": False})
    assert "first story" in app.model()["view"]["titles"][0][0]
    app.title({"section": 0, "value": "Fresh title here"})
    assert app.model()["view"]["titles"][0] == []
    for i in (2, 3):
        app.check({"id": i, "checked": False})
    v = app.model()["view"]
    assert "lead section" in v["subtitle"][0] and v["titles"][0] == []


def test_done_writes_final_issue(run):
    app = _app(run)
    app.check({"id": 3, "checked": False})
    app.check({"id": 7, "checked": True})
    app.check({"id": 6, "checked": True})
    app.edit({"id": 7, "field": "kicker", "value": "Typed"})
    res = app.done({"keep": [1]})
    assert res["message"] == "Round 2 saved: 6 stories (2 restored, 1 removed)."
    f = _final(run)
    assert [[i["id"] for i in c["items"]] for c in f["clusters"]] == [[1, 2, 7], [4, 5, 6]]
    assert f["clusters"][0]["items"][2]["kicker"] == "Typed"
    assert [b["id"] for b in f["benched"]] == [3]
    # the agents' version is untouched beside it
    raw = json.loads((run[1] / "edition-issue-results" / "batch-000.json").read_text())
    assert raw["clusters"][0]["items"][2]["id"] == 3


def test_empty_section_is_left_out_of_final(run):
    app = _app(run)
    for i in (4, 5):
        app.check({"id": i, "checked": False})
    app.done({})
    assert [c["cat"] for c in _final(run)["clusters"]] == ["Agents"]


def test_done_with_nothing_selected(run):
    app = _app(run)
    for i in range(1, 6):
        app.check({"id": i, "checked": False})
    assert _err(app.done, {}).status == 400 and not (run[1] / FINAL_FILE).exists()


def test_new_issue_edit_starts_over_and_keeps_old_choices(run):
    app = _app(run)
    app.edit({"id": 1, "field": "kicker", "value": "Mine"})
    issue = _titled(ISSUE)
    issue["subtitle"] = "Another edit"
    _write_result(run[1], issue)
    again = _app(run)
    assert _rows(again)[1]["kicker"] == "Kicker 1" and again.restarted
    assert "Mine" in (run[1] / "round2-old.json").read_text()
    assert not _app(run).restarted


def test_issue_is_tidied_before_the_page(run):
    issue = _titled(ISSUE)
    issue["clusters"][0]["items"][0]["summary"] = "The U.S. says it’s fine."
    _write_result(run[1], issue)
    app = _app(run)
    assert _rows(app)[1]["summary"] == "The US says it's fine"
    assert app.doc["fixes"][0]["old"] == "The U.S. says it’s fine."


def test_invalid_issue_result_is_refused(run):
    issue = _titled(ISSUE)
    issue["benched"] = []
    _write_result(run[1], issue)
    with pytest.raises(ValueError, match="missing ids"):
        _app(run)


def test_page_is_safe_and_shows_no_ratings_or_images(run):
    app = _app(run)
    app.edit({"id": 1, "field": "kicker", "value": '</script><b>"x"</b>'})
    page = app.page()
    assert "</script><b>" not in page and "<img" not in page and "rating" not in page.lower()
    assert "Kicker 2" in page and "https://x.com/2" in page


# ── editing a story's link ───────────────────────────────────────────────────

def test_edit_url_survives_restart_and_reaches_final(run):
    app = _app(run)
    res = app.edit({"id": 1, "field": "url", "value": " https://ap.org/story?utm_source=x&id=7 "})
    assert res["value"] == "https://ap.org/story?id=7"  # tracking parameters go right away
    again = _app(run)
    assert _rows(again)[1]["url"] == "https://ap.org/story?id=7"
    assert _rows(again)[2]["url"] == "https://x.com/2"
    again.done({})
    items = {i["id"]: i for c in _final(run)["clusters"] for i in c["items"]}
    assert items[1]["url"] == "https://ap.org/story?id=7" and "url" not in items[2]
    with sqlite3.connect(run[0]) as conn:  # the database waits for --finish
        assert conn.execute("SELECT url FROM published_articles WHERE id=1").fetchone()[0] == "https://x.com/1"


@pytest.mark.parametrize("value", ["", "ap.org/story", "javascript:alert(1)", "https://", "https://a.com/b c"])
def test_edit_url_rejects_bad_links(run, value):
    app = _app(run)
    assert _err(app.edit, {"id": 1, "field": "url", "value": value}).status == 400
    assert _rows(app)[1]["url"] == "https://x.com/1"


def test_edit_url_rejects_another_storys_link(run):
    app = _app(run)
    e = _err(app.edit, {"id": 1, "field": "url", "value": "https://x.com/9"})
    assert e.status == 409 and "line 9" in str(e)
    app.edit({"id": 1, "field": "url", "value": "https://ap.org/new"})
    e = _err(app.edit, {"id": 2, "field": "url", "value": "https://ap.org/new"})  # not in the database yet
    assert e.status == 409 and "Kicker 1" in str(e)
    # its own link, and going back to the original, are fine
    app.edit({"id": 1, "field": "url", "value": "https://ap.org/new"})
    assert app.edit({"id": 1, "field": "url", "value": "https://x.com/1"})["value"] == "https://x.com/1"


def test_page_has_a_link_editor(run):
    page = _app(run).page()
    assert "edit link" in page and "at('url')" in page
