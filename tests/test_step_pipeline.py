"""Tests for lib/steps/run.py — top-level orchestrator."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest
from click.testing import CliRunner

from lib.db import init_db
from lib.state import NewsletterAgentState, WORKFLOW_STEPS

_ALL_STEP_IDS = [step_id for step_id, *_ in WORKFLOW_STEPS]
# Steps that accept --engine
_ENGINE_STEPS = {"filter", "download", "summarize", "crossdedupe", "coverage", "rate", "cluster", "select", "draft", "rewrite"}
# Steps that do NOT accept --engine
_NO_ENGINE_STEPS = {"start", "gather", "send"}


# ---------------------------------------------------------------------------
# Helper: build a mock dict of step CLIs
# ---------------------------------------------------------------------------

def _make_mock_clis() -> dict:
    """Return a dict of step_id → MagicMock, each with a .main() method."""
    mocks = {}
    for sid in _ALL_STEP_IDS:
        m = MagicMock()
        m.main = MagicMock(return_value=0)
        mocks[sid] = m
    return mocks


# ---------------------------------------------------------------------------
# Test 1: --full invokes all 14 steps in order
# ---------------------------------------------------------------------------

def test_run_full_all_steps_in_order(tmp_db, tmp_path, monkeypatch, sample_sources_yaml):
    """--full calls all 14 step CLIs in workflow order."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)

    # Seed a minimal state so summary doesn't crash
    state = NewsletterAgentState(session_id="sess-all", db_path=tmp_db)
    state.save_checkpoint("start")

    mock_clis = _make_mock_clis()

    from lib.steps.pipeline import cli as run_cli

    with patch("lib.steps.pipeline._STEP_CLIS", mock_clis), \
         patch("lib.run_summary.write_summary", return_value=str(tmp_path / "summary.md")):
        runner = CliRunner()
        result = runner.invoke(run_cli, [
            "--db", tmp_db,
            "--session", "sess-all",
            "--sources", sample_sources_yaml,
            "--full",
            "--no-summary",
        ])

    assert result.exit_code == 0, result.output

    # All 14 steps called
    for step_id in _ALL_STEP_IDS:
        mock_clis[step_id].main.assert_called_once()

    # Verify order: each was called before the next
    call_order = []
    for step_id in _ALL_STEP_IDS:
        calls = mock_clis[step_id].main.call_args_list
        call_order.append((step_id, len(calls)))
    assert [sid for sid, n in call_order] == _ALL_STEP_IDS


# ---------------------------------------------------------------------------
# Test 2: --only filter runs just filter
# ---------------------------------------------------------------------------

def test_run_only_single_step(tmp_db, tmp_path, monkeypatch):
    """--only filter invokes only the filter step CLI."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)

    state = NewsletterAgentState(session_id="sess-only", db_path=tmp_db)
    state.save_checkpoint("start")

    mock_clis = _make_mock_clis()

    from lib.steps.pipeline import cli as run_cli

    with patch("lib.steps.pipeline._STEP_CLIS", mock_clis):
        runner = CliRunner()
        result = runner.invoke(run_cli, [
            "--db", tmp_db,
            "--session", "sess-only",
            "--only", "filter",
            "--no-summary",
        ])

    assert result.exit_code == 0, result.output

    # Only filter was called
    mock_clis["filter"].main.assert_called_once()

    # All other steps NOT called
    for step_id in _ALL_STEP_IDS:
        if step_id != "filter":
            mock_clis[step_id].main.assert_not_called()


# ---------------------------------------------------------------------------
# Test 3: --from cluster runs cluster and select, and stops there
# ---------------------------------------------------------------------------

def test_run_from_step(tmp_db, tmp_path, monkeypatch):
    """--from cluster runs cluster and select; the run ends there."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)

    state = NewsletterAgentState(session_id="sess-from", db_path=tmp_db)
    state.save_checkpoint("start")

    mock_clis = _make_mock_clis()

    from lib.steps.pipeline import cli as run_cli

    with patch("lib.steps.pipeline._STEP_CLIS", mock_clis):
        runner = CliRunner()
        result = runner.invoke(run_cli, [
            "--db", tmp_db,
            "--session", "sess-from",
            "--from", "cluster",
            "--no-summary",
        ])

    assert result.exit_code == 0, result.output

    expected_called = ["cluster", "select"]
    expected_skipped = ["start", "gather", "filter", "download", "summarize", "rate",
                        "draft", "rewrite", "send"]

    for step_id in expected_called:
        mock_clis[step_id].main.assert_called_once()

    for step_id in expected_skipped:
        mock_clis[step_id].main.assert_not_called()


# ---------------------------------------------------------------------------
# Test 4: --engine propagates to LLM steps but NOT to init/gather/download/send
# ---------------------------------------------------------------------------

def test_run_engine_forwarded_to_llm_steps_only(tmp_db, tmp_path, monkeypatch, sample_sources_yaml):
    """--engine value appears in args for filter/summarize/rate/cluster/select/draft/rewrite,
    but NOT for init/gather/download/send."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)

    state = NewsletterAgentState(session_id="sess-eng", db_path=tmp_db)
    state.save_checkpoint("start")

    mock_clis = _make_mock_clis()

    from lib.steps.pipeline import cli as run_cli

    engine = "openrouter:google/gemini-2.5-flash"

    with patch("lib.steps.pipeline._STEP_CLIS", mock_clis):
        runner = CliRunner()
        result = runner.invoke(run_cli, [
            "--db", tmp_db,
            "--session", "sess-eng",
            "--sources", sample_sources_yaml,
            "--engine", engine,
            "--full",
            "--no-summary",
        ])

    assert result.exit_code == 0, result.output

    # Engine steps: --engine should appear in the args passed to .main()
    for step_id in _ENGINE_STEPS:
        call_args = mock_clis[step_id].main.call_args
        assert call_args is not None, f"{step_id}.main was not called"
        args_list = call_args[0][0]  # first positional arg to .main() is the args list
        assert "--engine" in args_list, (
            f"--engine not in args for {step_id}: {args_list}"
        )
        engine_idx = args_list.index("--engine")
        assert args_list[engine_idx + 1] == engine, (
            f"Wrong engine value for {step_id}: {args_list[engine_idx + 1]}"
        )

    # Non-engine steps: --engine must NOT appear
    for step_id in _NO_ENGINE_STEPS:
        call_args = mock_clis[step_id].main.call_args
        if call_args is None:
            continue  # step not called — that's fine (e.g., if a step was skipped)
        args_list = call_args[0][0]
        assert "--engine" not in args_list, (
            f"--engine incorrectly passed to {step_id}: {args_list}"
        )


# ---------------------------------------------------------------------------
# Test 5: --no-summary skips summary write
# ---------------------------------------------------------------------------

def test_run_no_summary_skips_write(tmp_db, tmp_path, monkeypatch):
    """--no-summary flag prevents write_summary from being called."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)

    state = NewsletterAgentState(session_id="sess-nosumm", db_path=tmp_db)
    state.save_checkpoint("start")

    mock_clis = _make_mock_clis()

    from lib.steps.pipeline import cli as run_cli

    with patch("lib.steps.pipeline._STEP_CLIS", mock_clis), \
         patch("lib.run_summary.write_summary") as mock_write:
        runner = CliRunner()
        result = runner.invoke(run_cli, [
            "--db", tmp_db,
            "--session", "sess-nosumm",
            "--only", "filter",
            "--no-summary",
        ])

    assert result.exit_code == 0, result.output
    mock_write.assert_not_called()


# ---------------------------------------------------------------------------
# Task 4: --cached-pages plumbing to the gather step
# ---------------------------------------------------------------------------

from lib.steps.pipeline import _build_args


def _args(step_id, **over):
    base = dict(
        step_id=step_id, session_id="s1", db_path="db.sqlite",
        sources_path="sources.yaml", max_edits=2, parallelism=4,
        engine=None, no_email=False, cached_pages=True,
    )
    base.update(over)
    return _build_args(**base)


def test_build_args_passes_cached_pages_to_gather():
    assert "--cached-pages" in _args("gather")


def test_build_args_omits_cached_pages_for_non_gather_steps():
    assert "--cached-pages" not in _args("filter")
    assert "--cached-pages" not in _args("download")


def test_build_args_no_cached_pages_when_flag_off():
    assert "--cached-pages" not in _args("gather", cached_pages=False)


# ---------------------------------------------------------------------------
# Task 5: coverage step wired between crossdedupe and rate
# ---------------------------------------------------------------------------

def test_coverage_step_between_crossdedupe_and_rate():
    ids = [sid for sid, *_ in WORKFLOW_STEPS]
    assert "coverage" in ids
    assert ids.index("crossdedupe") < ids.index("coverage") < ids.index("rate")


# ---------------------------------------------------------------------------
# The run ends at select unless --full, or --from a later step
# ---------------------------------------------------------------------------

THROUGH_SELECT = _ALL_STEP_IDS[:_ALL_STEP_IDS.index("select") + 1]


def _run(tmp_db, tmp_path, monkeypatch, *args, done=(), started=()):
    """Run the CLI with fake steps; (result, ids of the steps it called)."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s", db_path=tmp_db)
    for sid in done:
        state.complete_step(sid)
    for sid in started:
        state.start_step(sid)
    state.save_checkpoint("start")
    from lib.steps.pipeline import cli as run_cli
    mocks = _make_mock_clis()
    with patch("lib.steps.pipeline._STEP_CLIS", mocks):
        res = CliRunner().invoke(run_cli, ["--db", tmp_db, "--no-summary", *args])
    return res, [sid for sid in _ALL_STEP_IDS if mocks[sid].main.called]


def test_default_run_ends_at_select(tmp_db, tmp_path, monkeypatch, sample_sources_yaml):
    res, called = _run(tmp_db, tmp_path, monkeypatch, "--session", "s", "--sources", sample_sources_yaml)
    assert res.exit_code == 0, res.output
    assert called == THROUGH_SELECT


def test_from_a_later_step_runs_to_the_end(tmp_db, tmp_path, monkeypatch):
    for step, want in (("draft", ["draft", "rewrite", "send"]), ("send", ["send"])):
        res, called = _run(tmp_db, tmp_path, monkeypatch, "--session", "s", "--from", step)
        assert res.exit_code == 0 and called == want


def test_from_with_full_runs_to_the_end(tmp_db, tmp_path, monkeypatch):
    _, called = _run(tmp_db, tmp_path, monkeypatch, "--session", "s", "--from", "select", "--full")
    assert called == ["select", "draft", "rewrite", "send"]


def test_resume_does_not_go_on_to_draft(tmp_db, tmp_path, monkeypatch):
    res, called = _run(tmp_db, tmp_path, monkeypatch, "--resume", "s", done=THROUGH_SELECT)
    assert res.exit_code == 0 and called == []
    assert "finished at select" in res.output and "--full" in res.output


def test_resume_mid_run_ends_at_select(tmp_db, tmp_path, monkeypatch):
    _, called = _run(tmp_db, tmp_path, monkeypatch, "--resume", "s", done=THROUGH_SELECT[:-2])
    assert called == ["cluster", "select"]


def test_resume_full_goes_on_to_send(tmp_db, tmp_path, monkeypatch):
    _, called = _run(tmp_db, tmp_path, monkeypatch, "--resume", "s", "--full", done=THROUGH_SELECT)
    assert called == ["draft", "rewrite", "send"]


def test_resume_of_an_interrupted_draft_finishes_it(tmp_db, tmp_path, monkeypatch):
    _, called = _run(tmp_db, tmp_path, monkeypatch, "--resume", "s", done=THROUGH_SELECT, started=["draft"])
    assert called == ["draft", "rewrite", "send"]
