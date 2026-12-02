"""Tests for lib/cut_review.py — edition MMR cut review page + server."""
import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import httpx
import pytest

from lib.cut_review import (drafting_started, mmr_baseline, render_page, review_model,
                            start_server)
from lib.db import init_db
from lib.state import NewsletterAgentState

SID = "edition-2026-12-02-08-00-00"


@pytest.fixture
def run(tmp_db, tmp_path):
    """Six stories (ratings 6..1; A = 0-2, B = 3-5; 5 pinned); MMR kept 0, 1, 5."""
    init_db(tmp_db)
    st = NewsletterAgentState(session_id=SID, db_path=tmp_db)
    st.headline_data = [{
        "title": f"T{i}", "url": f"https://x.com/{i}", "site_name": "X",
        "short_summary": f"s{i}", "summary": f"S{i}", "rating": float(6 - i),
        "cluster_name": "A" if i < 3 else "B", "pa_id": 100 + i, "pinned": i == 5,
    } for i in range(6)]
    from lib.steps.select import _set_sections
    _set_sections(st, [0, 1, 5])
    for s in ("cluster", "select"):
        st.start_step(s)
        st.complete_step(s)
    st.save_checkpoint("select")
    rd = tmp_path / "runs" / SID
    rd.mkdir(parents=True)
    (rd / "mmr-kept.json").write_text(json.dumps([0, 1, 5]))
    (rd / "mmr-cut.json").write_text(json.dumps([{"idx": i} for i in (2, 3, 4)]))
    return tmp_db, rd


def _load(db):
    return NewsletterAgentState(session_id=SID, db_path=db).load_latest_from_db()


def _stories(model):
    return {s["idx"]: s for sec in model["sections"] for s in sec["stories"]}


@contextmanager
def _server(db, rd):
    server = start_server(SID, db, rd, 0)
    try:
        yield server, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        ThreadingHTTPServer.shutdown(server)


def _done(base, keep, origin=None):
    headers = {"Origin": origin or base}
    return httpx.post(f"{base}/done", json={"keep": keep}, headers=headers, timeout=5)


def test_model_initial_checks_and_order(run):
    db, rd = run
    model = review_model(_load(db), rd)
    assert model["mmr_count"] == 3
    assert [s["label"] for s in model["sections"]] == ["A", "B"]
    assert [s["idx"] for s in model["sections"][0]["stories"]] == [0, 1, 2]
    st = _stories(model)
    assert (st[2]["mmr_kept"], st[2]["checked"]) == (False, False)
    assert (st[5]["pinned"], st[5]["checked"]) == (True, True)
    assert st[0]["url"] == "https://x.com/0"


def test_model_resumes_prior_review(run):
    db, rd = run
    (rd / "cut-review.json").write_text(json.dumps({"keep": [0, 2, 5]}))
    st = _stories(review_model(_load(db), rd))
    assert st[2]["checked"] and not st[1]["checked"]


def test_baseline_falls_back_without_mmr_kept(run):
    db, rd = run
    (rd / "mmr-kept.json").unlink()
    state = _load(db)
    assert mmr_baseline(state, rd) == [r["id"] for r in state.newsletter_section_data]


def test_page_escapes_text(run):
    db, rd = run
    state = _load(db)
    state.headline_data[0]["title"] = '<b>&"x"'
    page = render_page(review_model(state, rd))
    assert "&lt;b&gt;&amp;&quot;x&quot;" in page
    assert '<b>&"x"' not in page
    for i in range(6):
        assert f'data-idx="{i}"' in page


def test_drafting_started(run, tmp_path):
    _, rd = run
    assert not drafting_started(rd)
    (rd / "edition-draft-results").mkdir()
    (rd / "edition-draft-results" / "batch-000.json").write_text("{}")
    assert drafting_started(rd)


def test_done_applies_and_shuts_down(run):
    db, rd = run
    with _server(db, rd) as (server, base):
        assert "T3" in httpx.get(base + "/", timeout=5).text
        r = _done(base, [0, 2, 5])
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["restored"], body["dropped"]) == (1, 1)
        assert body["message"].startswith("Cut review applied: 3 selected")
        server.thread.join(timeout=5)
        assert not server.thread.is_alive()
        assert server.applied_summary["selected"] == 3
    assert json.loads((rd / "cut-review.json").read_text())["keep"] == [0, 2, 5]
    assert [r["id"] for r in _load(db).newsletter_section_data] == [0, 5, 2]
    assert (rd / "final-cut.json").exists()


def test_done_rejects_cross_origin(run):
    db, rd = run
    with _server(db, rd) as (_, base):
        assert _done(base, [0], origin="https://evil.example").status_code == 403
    assert not (rd / "cut-review.json").exists()


@pytest.mark.parametrize("keep", [[99], ["x"], [], [True], "0,1"])
def test_done_rejects_bad_keep(run, keep):
    db, rd = run
    with _server(db, rd) as (server, base):
        assert _done(base, keep).status_code == 400
        assert server.applied_summary is None
    assert not (rd / "cut-review.json").exists()


def test_done_refuses_after_drafting_started(run):
    db, rd = run
    (rd / "edition-draft-batches").mkdir()
    (rd / "edition-draft-batches" / "batch-000.json").write_text("{}")
    with _server(db, rd) as (_, base):
        r = _done(base, [0, 2, 5])
        assert r.status_code == 409
        assert "drafting" in r.json()["error"]
    assert [r["id"] for r in _load(db).newsletter_section_data] == [0, 1, 5]


def test_second_done_is_409(run):
    db, rd = run
    with _server(db, rd) as (server, base):
        server.shutdown = lambda: None  # keep serving after the first Done
        assert _done(base, [0, 2, 5]).status_code == 200
        r = _done(base, [0, 1, 5])
        assert r.status_code == 409
        assert "already applied" in r.json()["error"]
    assert [r["id"] for r in _load(db).newsletter_section_data] == [0, 5, 2]
