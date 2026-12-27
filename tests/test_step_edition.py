"""Tests for the pipeline-based edition CLI (lib/steps/edition.py)."""
import json
import sqlite3
from datetime import datetime, timedelta

import pytest
from click.testing import CliRunner

import lib.edition as edition_mod
import lib.edition_session as es
import lib.round1 as round1_mod
import lib.steps.edition as step
from lib.db import init_db
from lib.round2 import Round2App
from lib.state import NewsletterAgentState, StepStatus

SINCE = "2026-11-28-12-00-00"
WINDOW_ISO = "2026-11-28T12:00:00"
SID_IN = "2026-11-29-07-00-00"


def _insert(db, **cols) -> int:
    init_db(db)
    row = {"session_id": SID_IN, "title": "Title", "selected": 1,
           "short_summary": "short", "summary": "bullets", "cat": "AI",
           "rating": 1.0, "site_name": "Example"}
    row.update(cols)
    keys = ", ".join(row)
    qs = ", ".join("?" for _ in row)
    with sqlite3.connect(db) as conn:
        return conn.execute(
            f"INSERT INTO published_articles ({keys}) VALUES ({qs})",
            tuple(row.values())).lastrowid


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = lambda texts: [[float(len(t)), 1.0] for t in texts]  # noqa: E731
    monkeypatch.setattr(es, "embed_texts", fake)
    monkeypatch.setattr(edition_mod, "embed_texts", fake)
    monkeypatch.setattr(round1_mod, "embed_texts", fake)
    monkeypatch.setattr(step, "_RUNS", tmp_path / "runs")
    monkeypatch.setattr(step, "_OUT", tmp_path / "out")
    return tmp_path


def _prepare(db, *extra):
    res = CliRunner().invoke(step.cli, ["--prepare", "--since", SINCE, "--db", db, *extra])
    assert res.exit_code == 0, res.output
    return res, res.output.split()[1]


def _complete_select(db, sid, *pa_ids):
    st = NewsletterAgentState(session_id=sid, db_path=db).load_latest_from_db()
    st.newsletter_section_data = [{
        "cat": "Chips", "headline": "Chip news", "link": f"https://a.com/{p}",
        "site_name": "Example", "rating": 5.0, "summary": "- a", "id": n,
        "pa_id": p, "short_summary": "Short"} for n, p in enumerate(pa_ids)]
    for s in ("cluster", "select"):
        st.start_step(s)
        st.complete_step(s)
    st.save_checkpoint("select")


def _item(i, kicker="Chip shot"):
    return {"id": i, "kicker": kicker, "summary": "A fact.", "source": "Example",
            "alt_kickers": ["a", "b", "c"]}


_LOOP = {"iterations": 1, "scores": [6.0, 8.5], "feedbacks": ["f", "g"], "accepted": True}


def _through_drafts(db, env, n=1):
    """prepare → select complete → prepare-drafts → draft result → apply-drafts.

    The n rows share title + short_summary, so the stub embeddings make every pair a
    cosine-1.00 duplicate."""
    ids = [_insert(db, url=f"https://a.com/{k}") for k in range(1, n + 1)]
    _, sid = _prepare(db)
    _complete_select(db, sid, *ids)
    r = CliRunner()
    assert r.invoke(step.cli, ["--prepare-drafts", sid, "--db", db]).exit_code == 0
    rd = env / "runs" / sid / "edition-draft-results"
    rd.mkdir()
    (rd / "batch-000.json").write_text(json.dumps(
        {"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
         "items": [_item(i, f"Kicker {i}") for i in ids], **_LOOP}))
    res = r.invoke(step.cli, ["--apply-drafts", sid, "--db", db])
    assert res.exit_code == 0, res.output
    return (ids[0] if n == 1 else ids), sid, res


def test_prepare_prints_session_and_writes_edition_json(tmp_db, env):
    _insert(tmp_db, url="https://a.com/1")
    _insert(tmp_db, url="https://a.com/2", manual=1, rating=None)
    res, sid = _prepare(tmp_db, "--kickers", "4")
    assert sid.startswith("edition-")
    assert f"(2 stories since {SINCE}, 1 added by hand, 0 with article text)" in res.output
    meta = json.loads((env / "runs" / sid / "edition.json").read_text())
    assert meta == {"kicker_count": 4, "since": SINCE, "window_start_iso": WINDOW_ISO}


def test_prepare_with_no_picks(tmp_db, env):
    init_db(tmp_db)
    res = CliRunner().invoke(step.cli, ["--prepare", "--since", SINCE, "--db", tmp_db])
    assert res.exit_code == 1 and "no rated articles" in res.output


def test_prepare_migrates_old_shape_db(tmp_path, env):
    db = str(tmp_path / "old.db")
    with sqlite3.connect(db) as c:  # pre-migration table: no text_path / manual
        c.execute("CREATE TABLE published_articles (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "session_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT, "
                  "short_summary TEXT, embedding TEXT, published_at TEXT, site_name TEXT, "
                  "cat TEXT, selected INTEGER NOT NULL DEFAULT 1, summary TEXT, rating REAL)")
        c.execute("INSERT INTO published_articles (session_id, url, title, rating) "
                  "VALUES (?, 'https://a.com/1', 'T', 1.0)", (SID_IN,))
    res, sid = _prepare(db)
    assert sid.startswith("edition-") and "1 stories" in res.output


def test_prepare_drafts_requires_select_complete(tmp_db, env):
    _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    res = CliRunner().invoke(step.cli, ["--prepare-drafts", sid, "--db", tmp_db])
    assert res.exit_code != 0
    assert f"select --session {sid} --no-record" in res.output


def test_prepare_drafts_prints_batches(tmp_db, env):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    res = CliRunner().invoke(step.cli, ["--prepare-drafts", sid, "--db", tmp_db])
    assert res.exit_code == 0, res.output
    assert "edition-draft-batches/batch-000.json" in res.output
    assert "1 items  Chips" in res.output
    meta = json.loads((env / "runs" / sid / "edition-draft-batches"
                       / "batch-000.json").read_text())
    assert meta["kicker_count"] == 3


def test_apply_drafts_exits_1_when_results_missing(tmp_db, env):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    r = CliRunner()
    assert r.invoke(step.cli, ["--prepare-drafts", sid, "--db", tmp_db]).exit_code == 0
    res = r.invoke(step.cli, ["--apply-drafts", sid, "--db", tmp_db])
    assert res.exit_code == 1 and "batch-000: no result" in res.output


def test_apply_drafts_writes_issue_batch(tmp_db, env):
    _, sid, res = _through_drafts(tmp_db, env)
    assert "Applied 1 sections (1 items), 0 possible duplicate pair(s)." in res.output
    assert "edition-issue-batches/batch-000.json" in res.output
    assert (env / "runs" / sid / "merge.json").exists()


def _write_issue(env, sid, *clusters, **over):
    rd = env / "runs" / sid / "edition-issue-results"
    rd.mkdir(exist_ok=True)
    (rd / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub sub", "subtitle_alts": list("abcde"), "notes": ["read X as Y"],
         "clusters": [{"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
                       "items": items} for items in clusters], **_LOOP, **over}))


def _round2_done(db, env, sid, *actions):
    app = Round2App(sid, db, env / "runs" / sid, 50)
    for name, body in actions:
        getattr(app, name)(body)
    app.done({})


def test_apply_drafts_batches_the_limit_and_hand_added(tmp_db, env):
    a, sid, res = _through_drafts(tmp_db, env)
    meta = json.loads((env / "runs" / sid / "edition-issue-batches" / "batch-000.json").read_text())
    assert meta["max_items"] == 50 and meta["pinned_ids"] == []
    assert "Over the" not in res.output


def test_finish_prints_report_and_stamps(tmp_db, env):
    a, sid, _ = _through_drafts(tmp_db, env)
    _write_issue(env, sid, [{**_item(a), "summary": "The U.S. says yes",
                             "flag": "no content: summary from headline only"}], accepted=False)
    _round2_done(tmp_db, env, sid)
    res = CliRunner().invoke(step.cli, ["--finish", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 0, res.output
    assert "1 sections, 1 stories." in res.output and "Subtitle: Sub sub" in res.output
    assert "Published: stamped 1, released 0, embedded 1." in res.output
    assert "Automatic fixes: 1. Check notes: 1." in res.output
    assert "check: Chip shot: no content: summary from headline only" in res.output
    assert "note: read X as Y" in res.output
    assert "warning: critic never accepted the final issue" in res.output
    md = (env / "out" / "latest-edition.md").read_text()
    assert "[Chip shot: The US says yes](https://a.com/1)" in md
    assert "- Check: no content" in md and "read X" not in md


def test_finish_needs_round2_or_as_edited(tmp_db, env):
    a, sid, _ = _through_drafts(tmp_db, env)
    r = CliRunner()
    res = r.invoke(step.cli, ["--finish", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 1 and "no issue result" in res.output
    _write_issue(env, sid, [_item(a)])
    res = r.invoke(step.cli, ["--finish", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 1 and "run --round2 first" in res.output
    assert not (env / "out").exists()
    res = r.invoke(step.cli, ["--finish", sid, "--db", tmp_db, "--no-images", "--as-edited"])
    assert res.exit_code == 0, res.output


def test_round2_serves_and_reports(tmp_db, env, monkeypatch):
    a, sid, _ = _through_drafts(tmp_db, env)
    res = CliRunner().invoke(step.cli, ["--round2", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 1 and "no issue result" in res.output
    _write_issue(env, sid, [_item(a)])
    seen = {}

    class _Fake:
        server_address = ("127.0.0.1", 9999)
        applied_summary = None

        class thread:  # noqa: N801
            @staticmethod
            def join(timeout=None):
                return None

    def fake_start(app, port):
        seen.update(port=port, max_items=app.max_items)
        return _Fake()

    monkeypatch.setattr(step, "start_review_server", fake_start)
    res = CliRunner().invoke(step.cli, ["--round2", sid, "--db", tmp_db, "--no-open"])
    assert seen == {"port": 8769, "max_items": 50}
    assert res.exit_code == 1 and "without Done" in res.output
    _Fake.applied_summary = {"message": "Round 2 saved: 1 stories (0 restored, 0 removed)."}
    res = CliRunner().invoke(step.cli, ["--round2", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 0 and "Round 2 saved: 1 stories" in res.output


def test_apply_edit_is_gone():
    res = CliRunner().invoke(step.cli, ["--apply-edit", "S"])
    assert res.exit_code == 2 and "No such option" in res.output


def test_legacy_path_is_gone():
    res = CliRunner().invoke(step.cli, ["--legacy-prepare"])
    assert res.exit_code == 2 and "No such option" in res.output


def test_review_cuts_is_gone():
    res = CliRunner().invoke(step.cli, ["--review-cuts", "S"])
    assert res.exit_code == 2 and "No such option" in res.output


def test_modes_mutually_exclusive():
    r = CliRunner()
    assert r.invoke(step.cli, []).exit_code == 2
    assert r.invoke(step.cli, ["--prepare", "--sync-sent"]).exit_code == 2
    assert r.invoke(step.cli, ["--round2", "S", "--finish", "S"]).exit_code == 2


# ── --round1 ────────────────────────────────────────────────────────

def test_round1_requires_select_complete(tmp_db, env):
    _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    res = CliRunner().invoke(step.cli, ["--round1", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code != 0 and "select is not complete" in res.output


def test_round1_refuses_after_drafting(tmp_db, env):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    bd = env / "runs" / sid / "edition-draft-batches"
    bd.mkdir(parents=True)
    (bd / "batch-000.json").write_text("{}")
    res = CliRunner().invoke(step.cli, ["--round1", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code != 0 and "drafting already started" in res.output


def test_round1_runs_until_done(tmp_db, env, monkeypatch):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    seen = {}

    class _Fake:
        server_address = ("127.0.0.1", 9999)
        applied_summary = {"message": "Round 1 applied: 3 of 5 selected (MMR 2, +1 added, "
                                      "−0 removed).", "sections": {"Chips": 3}}

        class thread:  # noqa: N801
            @staticmethod
            def join(timeout=None):
                return None

    def fake_start(app, port):
        seen.update(sid=app.sid, port=port, run_dir=app.run_dir, min_rating=app.min_rating)
        return _Fake()

    monkeypatch.setattr(step, "start_review_server", fake_start)
    monkeypatch.setenv("ROUND1_PORT", "8999")
    res = CliRunner().invoke(step.cli, ["--round1", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 0, res.output
    assert seen["sid"] == sid and seen["port"] == 8999
    assert seen["run_dir"] == env / "runs" / sid and seen["min_rating"] == 1.5
    assert "http://127.0.0.1:9999/" in res.output
    assert "Round 1 applied: 3 of 5 selected" in res.output and "Chips: 3" in res.output


def test_round1_exits_1_without_done(tmp_db, env, monkeypatch):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)

    class _Fake:
        server_address = ("127.0.0.1", 9999)
        applied_summary = None

        class thread:  # noqa: N801
            @staticmethod
            def join(timeout=None):
                return None

    monkeypatch.setattr(step, "start_review_server", lambda *a_, **k: _Fake())
    res = CliRunner().invoke(step.cli, ["--round1", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 1 and "MMR list unchanged" in res.output


def test_round1_port_in_use(tmp_db, env):
    import socket
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        res = CliRunner().invoke(step.cli, ["--round1", sid, "--db", tmp_db,
                                            "--no-open", "--port", str(port)])
    assert res.exit_code != 0
    assert f"port {port} is in use" in res.output and "still running" in res.output
    assert res.exception is None or isinstance(res.exception, SystemExit)
