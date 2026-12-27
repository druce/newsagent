"""Tests for lib/steps/rewrite.py — whole-newsletter critic loop + title generation."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from pydantic import BaseModel

import lib.prompts  # noqa: F401
from lib.db import init_db
from lib.state import NewsletterAgentState


# ---------------------------------------------------------------------------
# Shared fakes
# ---------------------------------------------------------------------------

class _NewsletterDraft(BaseModel):
    newsletter_markdown: str


class _CritiqueResult(BaseModel):
    score: float
    feedback: str
    accept: bool


class _NewsletterTitle(BaseModel):
    title: str


def _seed_state(tmp_db: str, session_id: str = "s1") -> NewsletterAgentState:
    """Create state with two sections already drafted."""
    init_db(tmp_db)
    state = NewsletterAgentState(session_id=session_id, db_path=tmp_db)
    for s in ["start", "gather", "filter", "download", "summarize",
              "rate", "cluster", "select", "draft"]:
        state.complete_step(s)

    state.section_drafts = [
        {
            "cat": "Artificial Intelligence",
            "section_markdown": "## Artificial Intelligence\n- AI story 1 — [Source](https://ai.com/1)\n",
        },
        {
            "cat": "Robotics",
            "section_markdown": "## Robotics\n- Robotics story 1 — [Source](https://robotics.com/1)\n",
        },
    ]
    state.save_checkpoint("draft")
    return state


def test_initial_draft_reads_section_drafts_and_falls_back_to_legacy_shape(tmp_db):
    """New sessions carry drafts in `section_drafts`; sessions drafted before
    that field existed still have {cat, section_markdown} dicts in
    newsletter_section_data, and rewrite must keep working on them."""
    from lib.steps.rewrite import _initial_draft

    state = _seed_state(tmp_db, session_id="s_new")
    md = _initial_draft(state)
    assert "## Artificial Intelligence" in md and "## Robotics" in md

    legacy = NewsletterAgentState(session_id="s_old", db_path=tmp_db)
    legacy.newsletter_section_data = [
        {"cat": "Old", "section_markdown": "## Old\n- legacy story\n"},
    ]
    assert "## Old" in _initial_draft(legacy)


def _make_fake_call_prompt(engine_log=None):
    """Fake call_prompt serving per-prompt responses."""
    def fake(name, inputs, *, engine=None):
        if engine_log is not None:
            engine_log.append((name, engine))
        if name == "critique_newsletter":
            return _CritiqueResult(score=9.0, feedback="excellent", accept=True)
        elif name == "improve_newsletter":
            md = inputs.get("newsletter_markdown", "") if isinstance(inputs, dict) else ""
            return _NewsletterDraft(newsletter_markdown=md + " (improved)")
        elif name == "generate_newsletter_title":
            return _NewsletterTitle(title="AI and Robotics Weekly Digest")
        raise ValueError(f"Unexpected prompt: {name}")
    return fake


# ---------------------------------------------------------------------------
# Test 1: produces final_newsletter with H1 title prepended
# ---------------------------------------------------------------------------

def test_rewrite_produces_final_newsletter_with_title(tmp_db, monkeypatch, tmp_path):
    """final_newsletter must start with '# <title>' and contain section content."""
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s1")

    from lib.steps.rewrite import cli as rewrite_cli

    fake = _make_fake_call_prompt()
    with patch("lib.critic.call_prompt", side_effect=fake), \
         patch("lib.steps.rewrite.call_prompt", side_effect=fake):
        runner = CliRunner()
        result = runner.invoke(rewrite_cli, ["--db", tmp_db, "--session", "s1",
                                              "--max-edits", "2"])

    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s1", db_path=tmp_db).load_latest_from_db()
    assert state.newsletter_title == "AI and Robotics Weekly Digest"
    assert state.final_newsletter.startswith("# AI and Robotics Weekly Digest"), (
        f"final_newsletter does not start with H1 title: {state.final_newsletter[:80]}"
    )
    assert len(state.final_newsletter) > 50


# ---------------------------------------------------------------------------
# Test 2: concatenates section_markdown from both sections
# ---------------------------------------------------------------------------

def test_rewrite_concatenates_sections(tmp_db, monkeypatch, tmp_path):
    """The newsletter body must contain content from both sections."""
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s2")

    from lib.steps.rewrite import cli as rewrite_cli

    # Use a fake that returns the newsletter_markdown unchanged (no improvement)
    # so we can verify the concatenation
    def passthrough_fake(name, inputs, *, engine=None):
        if name == "critique_newsletter":
            return _CritiqueResult(score=9.0, feedback="great", accept=True)
        elif name == "improve_newsletter":
            md = inputs.get("newsletter_markdown", "") if isinstance(inputs, dict) else ""
            return _NewsletterDraft(newsletter_markdown=md)
        elif name == "generate_newsletter_title":
            return _NewsletterTitle(title="Test Title")
        raise ValueError(f"Unexpected prompt: {name}")

    with patch("lib.critic.call_prompt", side_effect=passthrough_fake), \
         patch("lib.steps.rewrite.call_prompt", side_effect=passthrough_fake):
        runner = CliRunner()
        result = runner.invoke(rewrite_cli, ["--db", tmp_db, "--session", "s2"])

    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s2", db_path=tmp_db).load_latest_from_db()
    # Both section markdowns should appear in final_newsletter
    assert "## Artificial Intelligence" in state.final_newsletter, (
        "AI section not found in final_newsletter"
    )
    assert "## Robotics" in state.final_newsletter, (
        "Robotics section not found in final_newsletter"
    )


# ---------------------------------------------------------------------------
# Test 3: writes runs/<SID>/rewrite.json with transcript + title
# ---------------------------------------------------------------------------

def test_rewrite_writes_artifact_json(tmp_db, monkeypatch, tmp_path):
    """runs/<SID>/rewrite.json must exist and contain transcript + title fields."""
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s3")

    from lib.steps.rewrite import cli as rewrite_cli

    fake = _make_fake_call_prompt()
    with patch("lib.critic.call_prompt", side_effect=fake), \
         patch("lib.steps.rewrite.call_prompt", side_effect=fake):
        runner = CliRunner()
        result = runner.invoke(rewrite_cli, ["--db", tmp_db, "--session", "s3"])

    assert result.exit_code == 0, result.output

    artifact = tmp_path / "runs" / "s3" / "rewrite.json"
    assert artifact.exists(), f"rewrite.json not found at {artifact}"

    data = json.loads(artifact.read_text())
    assert "title" in data, f"'title' key missing from rewrite.json: {data.keys()}"
    assert "transcript" in data, f"'transcript' key missing from rewrite.json: {data.keys()}"
    transcript = data["transcript"]
    assert "iterations" in transcript
    assert "accepted" in transcript
    assert "scores" in transcript
    assert data["title"] == "AI and Robotics Weekly Digest"


# ---------------------------------------------------------------------------
# Test 4: --prepare-batches writes single batch JSON with all prompts embedded
# ---------------------------------------------------------------------------

def test_rewrite_prepare_writes_single_batch(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="r_prep")  # existing helper

    from lib.steps.rewrite import cli as rewrite_cli

    runner = CliRunner()
    result = runner.invoke(rewrite_cli, [
        "--db", tmp_db, "--session", "r_prep", "--prepare-batches",
        "--max-edits", "2",
    ])
    assert result.exit_code == 0, result.output

    files = sorted(Path("runs/r_prep/rewrite-batches").glob("batch-*.json"))
    assert len(files) == 1

    payload = json.loads(files[0].read_text())
    assert "initial_draft" in payload and payload["initial_draft"]
    assert payload["max_edits"] == 2
    for key in (
        "critique_system_prompt", "critique_user_prompt",
        "improve_system_prompt", "improve_user_prompt",
        "title_system_prompt", "title_user_prompt",
    ):
        assert key in payload and payload[key]
    schema = payload["output_schema"]
    assert "final_newsletter_markdown" in schema["properties"]
    assert "title" in schema["properties"]


# ---------------------------------------------------------------------------
# Test 5: --apply-results writes final newsletter and title
# ---------------------------------------------------------------------------

def test_rewrite_apply_writes_final_newsletter(tmp_db, monkeypatch, tmp_path):
    """--apply-results loads batch result and writes final newsletter + title."""
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="r_apply")

    from lib.steps.rewrite import cli as rewrite_cli

    runner = CliRunner()
    prep = runner.invoke(rewrite_cli, [
        "--db", tmp_db, "--session", "r_apply", "--prepare-batches",
    ])
    assert prep.exit_code == 0, prep.output

    results_dir = Path("runs/r_apply/rewrite-results")
    results_dir.mkdir(parents=True)
    (results_dir / "batch-000.json").write_text(json.dumps({
        "final_newsletter_markdown": "## OpenAI\n- ships GPT-6\n\n## EU\n- AI Act",
        "title": "AI Weekly Roundup",
        "iterations": 1,
        "scores": [8.5],
        "feedbacks": ["good"],
        "accepted": True,
    }))

    apply_res = runner.invoke(rewrite_cli, [
        "--db", tmp_db, "--session", "r_apply",
        "--apply-results", str(results_dir),
        "--no-email",
    ])
    assert apply_res.exit_code == 0, apply_res.output

    state = NewsletterAgentState(session_id="r_apply", db_path=tmp_db).load_latest_from_db()
    assert state.newsletter_title == "AI Weekly Roundup"
    assert state.final_newsletter.startswith("# AI Weekly Roundup")
    assert "## OpenAI" in state.final_newsletter
    # Auto-send: rewrite must have written the HTML and inserted a newsletters row
    # Session "r_apply" is not a standard session id, so the stamp falls back
    # to wall-clock now() — match on the shape rather than an exact name.
    today = __import__("datetime").date.today().isoformat()
    written = list(Path("out").glob(f"{today}-*.html"))
    assert len(written) == 1, f"rewrite should have written the newsletter HTML, got {written}"
    import sqlite3 as _sql
    with _sql.connect(tmp_db) as conn:
        rows = conn.execute(
            "SELECT title FROM newsletters WHERE session_id='r_apply'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "AI Weekly Roundup"


def test_rewrite_auto_sends_email_after_apply(tmp_db, monkeypatch, tmp_path):
    """rewrite --apply-results triggers send_gmail when creds are set."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GMAIL_USER", "me@example.com")
    monkeypatch.setenv("GMAIL_PASSWORD", "app-pw")
    _seed_state(tmp_db, session_id="r_email")

    from lib.steps.rewrite import cli as rewrite_cli

    calls = []
    monkeypatch.setattr(
        "lib.steps.send.send_gmail",
        lambda subject, html, *, to=None: calls.append((subject, to)),
    )

    runner = CliRunner()
    prep = runner.invoke(rewrite_cli, [
        "--db", tmp_db, "--session", "r_email", "--prepare-batches",
    ])
    assert prep.exit_code == 0, prep.output

    results_dir = Path("runs/r_email/rewrite-results")
    results_dir.mkdir(parents=True)
    (results_dir / "batch-000.json").write_text(json.dumps({
        "final_newsletter_markdown": "## OpenAI\n- ships GPT-6",
        "title": "Daily AI",
        "iterations": 1,
        "scores": [8.5],
        "feedbacks": ["good"],
        "accepted": True,
    }))

    apply_res = runner.invoke(rewrite_cli, [
        "--db", tmp_db, "--session", "r_email",
        "--apply-results", str(results_dir),
    ])
    assert apply_res.exit_code == 0, apply_res.output

    assert len(calls) == 1, f"expected one Gmail send, got {len(calls)}"
    assert "Daily AI" in calls[0][0]


def test_rewrite_prepare_fills_section_order(tmp_db, monkeypatch, tmp_path):
    from lib.steps.rewrite import _prepare_batch
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("section_seeds:\n  - Nvidia\n  - China\n")
    payload = json.loads(_prepare_batch("s_ord", "## A\n- x", 2).read_text())
    for key in ("critique_user_prompt", "improve_user_prompt"):
        assert "1. Nvidia\n2. China" in payload[key]
        assert "{newsletter_markdown}" in payload[key]
        assert "{section_order_text}" not in payload[key]
