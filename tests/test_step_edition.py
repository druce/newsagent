"""Tests for the pipeline-based edition CLI (lib/steps/edition.py)."""
import json
import sqlite3
from datetime import datetime, timedelta

import pytest
from click.testing import CliRunner

import lib.edition as edition_mod
import lib.edition_session as es
import lib.steps.edition as step
from lib.db import init_db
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
    assert f"(2 curated since {SINCE}, 1 pinned, 0 with article text)" in res.output
    meta = json.loads((env / "runs" / sid / "edition.json").read_text())
    assert meta == {"kicker_count": 4, "since": SINCE, "window_start_iso": WINDOW_ISO}


def test_prepare_with_no_picks(tmp_db, env):
    init_db(tmp_db)
    res = CliRunner().invoke(step.cli, ["--prepare", "--since", SINCE, "--db", tmp_db])
    assert res.exit_code == 1 and "no selected articles" in res.output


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
    assert sid.startswith("edition-") and "1 curated" in res.output


def test_prepare_drafts_requires_select_complete(tmp_db, env):
    _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    res = CliRunner().invoke(step.cli, ["--prepare-drafts", sid, "--db", tmp_db])
    assert res.exit_code != 0
    assert f"select --session {sid} --k 75 --no-record" in res.output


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


def test_apply_edit_prints_published_and_cut_lines(tmp_db, env):
    a, sid, _ = _through_drafts(tmp_db, env)
    run_dir = env / "runs" / sid
    (run_dir / "mmr-cut.json").write_text(json.dumps([
        {"idx": 1, "pa_id": 99, "title": "Cut story", "cat": "Chips", "rating": 1.0},
        {"idx": 2, "pa_id": None, "title": "No id", "cat": "Other", "rating": 0.5}]))
    rd = run_dir / "edition-issue-results"
    rd.mkdir()
    (rd / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub", "subtitle_alts": list("abcde"), "notes": ["read X as Y"],
         "clusters": [{"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
                       "items": [_item(a)]}], **{**_LOOP, "accepted": False}}))
    res = CliRunner().invoke(step.cli, ["--apply-edit", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 0, res.output
    assert "1 clusters, 1 items, 0 flagged" in res.output
    assert "Subtitle: Sub" in res.output and "note: read X as Y" in res.output
    assert "Published: stamped 1, released 0, embedded 1." in res.output
    assert "Cut by MMR: 1" in res.output
    assert "warning: critic never accepted the final issue" in res.output
    md = (env / "out" / "latest-edition.md").read_text()
    assert "https://a.com/1" in md and "Cut story" in md and "No id" not in md
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT published_at FROM published_articles WHERE id=?",
                            (a,)).fetchone()[0] is not None


def test_apply_drafts_and_edit_render_duplicate_notes(tmp_db, env):
    (a, b), sid, res = _through_drafts(tmp_db, env, n=2)
    assert "1 possible duplicate pair(s)." in res.output
    assert f"duplicate? ids [{a}, {b}]: cosine 1.00" in res.output
    rd = env / "runs" / sid / "edition-issue-results"
    rd.mkdir()
    (rd / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub", "subtitle_alts": list("abcde"), "notes": [],
         "clusters": [{"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
                       "items": [_item(a, "Board stiff"), _item(b, "Jen and done")]}],
         **_LOOP}))
    res = CliRunner().invoke(step.cli, ["--apply-edit", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 0, res.output
    assert ('note: possible duplicates: "Board stiff" / "Jen and done" '
            '(cosine 1.00)') in res.output
    md = (env / "out" / "latest-edition.md").read_text()
    assert '- Possible duplicate: "Jen and done" (cosine 1.00)' in md
    assert '- Possible duplicate: "Board stiff" (cosine 1.00)' in md


def test_apply_edit_without_result(tmp_db, env):
    _, sid, _ = _through_drafts(tmp_db, env)
    res = CliRunner().invoke(step.cli, ["--apply-edit", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 1 and "no issue result" in res.output


def test_rebuild_published_dry_run_by_default(tmp_db, env):
    rid = _insert(tmp_db, url="https://a.com/1")
    out = env / "out"
    out.mkdir()
    ts = datetime.now() - timedelta(days=1)
    name = f"edition-{ts:%Y-%m-%d-%H%M%S}.md"
    (out / name).write_text("# T\n\n[Kicker: fact](https://a.com/1) - _Example_\n"
                            "[Other](https://gone.com/x) - _Example_\n")
    r = CliRunner()
    res = r.invoke(step.cli, ["--rebuild-published", "--db", tmp_db])
    assert res.exit_code == 0, res.output
    assert f"{name}: 2 urls" in res.output
    assert "stamped 1, cleared 0, unmatched 1" in res.output
    assert "https://gone.com/x" in res.output and "Dry run" in res.output
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT published_at FROM published_articles WHERE id=?",
                            (rid,)).fetchone()[0] is None
    res = r.invoke(step.cli, ["--rebuild-published", "--days", "3", "--yes", "--db", tmp_db])
    assert res.exit_code == 0, res.output
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT published_at FROM published_articles WHERE id=?",
                            (rid,)).fetchone()[0] is not None


def test_modes_mutually_exclusive():
    r = CliRunner()
    assert r.invoke(step.cli, []).exit_code == 2
    assert r.invoke(step.cli, ["--prepare", "--rebuild-published"]).exit_code == 2
    assert r.invoke(step.cli, ["--prepare", "--legacy-prepare"]).exit_code == 2
    assert r.invoke(step.cli, ["--apply-drafts", "S", "--apply-edit", "S"]).exit_code == 2


# ── --review-cuts ────────────────────────────────────────────────────────

def test_review_cuts_requires_select_complete(tmp_db, env):
    _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    res = CliRunner().invoke(step.cli, ["--review-cuts", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code != 0 and "select is not complete" in res.output


def test_review_cuts_refuses_after_drafting(tmp_db, env):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    bd = env / "runs" / sid / "edition-draft-batches"
    bd.mkdir(parents=True)
    (bd / "batch-000.json").write_text("{}")
    res = CliRunner().invoke(step.cli, ["--review-cuts", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code != 0 and "drafting already started" in res.output


def test_review_cuts_runs_until_done(tmp_db, env, monkeypatch):
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    seen = {}

    class _Fake:
        server_address = ("127.0.0.1", 9999)
        applied_summary = {"message": "Cut review applied: 3 selected (MMR 2, +1 restored, "
                                      "−0 dropped).", "sections": {"Chips": 3}}

        class thread:  # noqa: N801
            @staticmethod
            def join(timeout=None):
                return None

    def fake_start(sid_, db_, run_dir, port):
        seen.update(sid=sid_, port=port, run_dir=run_dir)
        return _Fake()

    monkeypatch.setattr(step, "start_server", fake_start)
    monkeypatch.setenv("CUT_REVIEW_PORT", "8999")
    res = CliRunner().invoke(step.cli, ["--review-cuts", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 0, res.output
    assert seen["sid"] == sid and seen["port"] == 8999
    assert seen["run_dir"] == env / "runs" / sid
    assert "http://127.0.0.1:9999/" in res.output
    assert "Cut review applied: 3 selected" in res.output and "Chips: 3" in res.output


def test_review_cuts_exits_1_without_done(tmp_db, env, monkeypatch):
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

    monkeypatch.setattr(step, "start_server", lambda *a_, **k: _Fake())
    res = CliRunner().invoke(step.cli, ["--review-cuts", sid, "--db", tmp_db, "--no-open"])
    assert res.exit_code == 1 and "MMR list unchanged" in res.output


def test_apply_edit_prefers_final_cut(tmp_db, env):
    a, sid, _ = _through_drafts(tmp_db, env)
    run_dir = env / "runs" / sid
    (run_dir / "mmr-cut.json").write_text(json.dumps([
        {"idx": 1, "pa_id": 99, "title": "Old cut", "cat": "Chips", "rating": 1.0}]))
    (run_dir / "final-cut.json").write_text(json.dumps([
        {"idx": 1, "pa_id": 98, "title": "MMR cut", "cat": "Chips", "rating": 1.0, "by": "mmr"},
        {"idx": 2, "pa_id": 97, "title": "Editor cut", "cat": "AI", "rating": 2.0,
         "by": "editor"}]))
    rd = run_dir / "edition-issue-results"
    rd.mkdir()
    (rd / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub", "subtitle_alts": list("abcde"), "notes": [],
         "clusters": [{"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
                       "items": [_item(a)]}], **_LOOP}))
    res = CliRunner().invoke(step.cli, ["--apply-edit", sid, "--db", tmp_db, "--no-images"])
    assert res.exit_code == 0, res.output
    assert "Cut: 2 (MMR 1, editor 1)" in res.output
    md = (env / "out" / "latest-edition.md").read_text()
    assert "Old cut" not in md and "- Cut: Editor cut (AI) (cut by editor)" in md


def test_review_cuts_port_in_use(tmp_db, env):
    import socket
    a = _insert(tmp_db, url="https://a.com/1")
    _, sid = _prepare(tmp_db)
    _complete_select(tmp_db, sid, a)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        res = CliRunner().invoke(step.cli, ["--review-cuts", sid, "--db", tmp_db,
                                            "--no-open", "--port", str(port)])
    assert res.exit_code != 0
    assert f"port {port} is in use" in res.output and "still running" in res.output
    assert res.exception is None or isinstance(res.exception, SystemExit)
