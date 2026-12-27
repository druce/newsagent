"""Edition section critic-optimizer prompts: write / critique / improve."""
from __future__ import annotations

import json

from lib.llm import get_prompt
from lib.prompts._critic_schemas import CritiqueResult
from lib.prompts._dispatch_schemas import EditionDraftResult, EditionSection
from lib.prompts.critique_edition_section import (
    CritiqueEditionSectionInput,
    render_user_prompt as render_critique,
)
from lib.prompts.improve_edition_section import (
    ImproveEditionSectionInput,
    render_user_prompt as render_improve,
)
from lib.prompts.write_edition_draft_section import (
    WriteEditionDraftSectionInput,
    render_user_prompt,
)

_NAMES = ("write_edition_draft_section", "critique_edition_section", "improve_edition_section")


def test_prompts_registered():
    for n in _NAMES:
        cfg = get_prompt(n)
        assert cfg.default_engine == "subagent"
    assert get_prompt("write_edition_draft_section").reasoning_effort == 8
    assert get_prompt("improve_edition_section").reasoning_effort == 8
    assert get_prompt("critique_edition_section").reasoning_effort == 6


def test_output_schemas():
    assert get_prompt("write_edition_draft_section").output_schema is EditionSection
    assert get_prompt("improve_edition_section").output_schema is EditionSection
    assert get_prompt("critique_edition_section").output_schema is CritiqueResult


def test_write_prompt_states_rules():
    s = get_prompt("write_edition_draft_section").system_prompt
    for needle in ("25 words", "sentence case", "7 words", "never merge", "never drop", "flag"):
        assert needle.lower() in s.lower()


def test_write_user_prompt_renders_ids_and_kicker_count():
    inp = WriteEditionDraftSectionInput(cat="Chips", stories=[{"id": 7, "title": "T", "summary": "s",
          "short_summary": "ss", "source": "Ex", "rating": 4.0}], kicker_count=3, docs="DOCS")
    u = render_user_prompt(inp)
    assert '"id": 7' in u and "3" in u and "DOCS" in u
    assert "Chips" in u
    assert "exactly 3" in u


def _section_json() -> str:
    return json.dumps({"cat": "Chips", "title": "Chip Off the Old Block",
                       "title_alts": ["a", "b", "c"],
                       "items": [{"id": 7, "kicker": "k", "summary": "s", "source": "Ex",
                                  "alt_kickers": ["x", "y", "z"], "flag": None}]})


def test_critique_user_prompt_renders():
    inp = CritiqueEditionSectionInput(section_json=_section_json(),
                                      stories_json='[{"id": 7}]', kicker_count=4, docs="DOCS")
    u = render_critique(inp)
    assert "Chip Off the Old Block" in u and '[{"id": 7}]' in u and "DOCS" in u
    assert "exactly 4" in u
    # JSON braces in the template survive .format
    assert '"score"' in u and '"accept"' in u


def test_improve_user_prompt_renders():
    inp = ImproveEditionSectionInput(section_json=_section_json(), feedback="FIX THE KICKER",
                                     stories_json='[{"id": 7}]', kicker_count=2, docs="DOCS")
    u = render_improve(inp)
    assert "Chip Off the Old Block" in u and "FIX THE KICKER" in u and "DOCS" in u
    assert "exactly 2" in u
    assert '"items"' in u


def test_critic_and_improver_hold_never_merge_never_drop():
    for n in ("critique_edition_section", "improve_edition_section"):
        cfg = get_prompt(n)
        text = (cfg.system_prompt + cfg.user_prompt).lower()
        assert "never merge" in text and "never drop" in text


def test_edition_draft_result_schema_roundtrip():
    r = EditionDraftResult.model_validate({"cat": "c", "title": "T", "title_alts": ["a", "b", "c"],
        "items": [], "iterations": 1, "scores": [8.5], "feedbacks": ["ok"], "accepted": True})
    assert isinstance(r, EditionSection)
    assert r.scores == [8.5] and r.accepted is True


def test_section_titles_sentence_case_and_sources_normalized():
    for n in _NAMES:
        cfg = get_prompt(n)
        text = (cfg.system_prompt + cfg.user_prompt).lower()
        assert "title case" not in text and "china race" not in text
        assert "§2 label table" in text


# ── whole-issue loop: edit_edition (write) / critique_edition_issue / improve_edition_issue ──

def _issue_json() -> str:
    return json.dumps({"subtitle": "Sub", "subtitle_alts": ["1", "2", "3", "4", "5"],
                       "clusters": [json.loads(_section_json())], "notes": []})


def test_issue_prompts_registered():
    from lib.prompts._dispatch_schemas import EditionIssue
    for n in ("critique_edition_issue", "improve_edition_issue"):
        assert get_prompt(n).default_engine == "subagent"
    assert get_prompt("critique_edition_issue").output_schema is CritiqueResult
    assert get_prompt("improve_edition_issue").output_schema is EditionIssue
    assert get_prompt("critique_edition_issue").reasoning_effort == 6
    assert get_prompt("improve_edition_issue").reasoning_effort == 8


def test_edit_edition_prompt_keeps_titles_and_reads_duplicates():
    from lib.prompts.edit_edition import EDIT_EDITION
    s = (EDIT_EDITION.system_prompt + EDIT_EDITION.user_prompt).lower()
    assert "starting point" in s and "duplicate" in s
    assert "title case" not in s and "sentence case" in s


def test_edit_edition_renders_duplicates_and_legacy_default():
    from lib.prompts.edit_edition import EditEditionInput, render_user_prompt as render_edit
    base = dict(sections=[{"cat": "c", "items": []}], kicker_count=3,
                recent_kickers=["Old frame"], docs="DOCS")
    legacy = render_edit(EditEditionInput(**base))
    assert "(none flagged)" in legacy and "Old frame" in legacy
    u = render_edit(EditEditionInput(**base, duplicates=[
        {"ids": [11, 13], "reason": "cosine 0.83 (Chips / Other)"}]))
    assert "11, 13" in u and "cosine 0.83 (Chips / Other)" in u


def test_issue_critique_user_prompt_renders():
    from lib.prompts.critique_edition_issue import (
        CritiqueEditionIssueInput, render_user_prompt as render_ci)
    u = render_ci(CritiqueEditionIssueInput(issue_json=_issue_json(), kicker_count=4,
                                            recent_kickers=["Old frame"], docs="DOCS"))
    assert "Chip Off the Old Block" in u and "Old frame" in u and "DOCS" in u
    assert "exactly 4" in u and '"score"' in u and '"accept"' in u


def test_issue_improve_user_prompt_renders():
    from lib.prompts.improve_edition_issue import (
        ImproveEditionIssueInput, render_user_prompt as render_ii)
    u = render_ii(ImproveEditionIssueInput(issue_json=_issue_json(), feedback="FIX THE LEAD",
                                           kicker_count=2, recent_kickers=[], docs="DOCS"))
    assert "Chip Off the Old Block" in u and "FIX THE LEAD" in u and "DOCS" in u
    assert "exactly 2" in u and '"clusters"' in u and "(none on file)" in u


def test_issue_critic_and_improver_rules():
    for n in ("critique_edition_issue", "improve_edition_issue"):
        cfg = get_prompt(n)
        text = (cfg.system_prompt + cfg.user_prompt).lower()
        assert "never merge" in text and "benched" in text
        assert "title case" not in text and "sentence case" in text
        assert "recent" in text and "subtitle" in text


def test_edition_issue_result_schema():
    from lib.prompts._dispatch_schemas import EditionIssue, EditionIssueResult
    r = EditionIssueResult.model_validate({**json.loads(_issue_json()), "iterations": 0,
        "scores": [8.5], "feedbacks": ["ok"], "accepted": True})
    assert isinstance(r, EditionIssue) and r.scores == [8.5]


# ── the item limit: only the whole-issue prompts may bench stories ───────────

def test_item_limit_text():
    from lib.prompts._edition_common import item_limit_text
    assert "bench nothing" in item_limit_text(48, 50, []).lower()
    t = item_limit_text(63, 50, [7, 9])
    assert "exactly 13" in t and "63" in t and "50" in t and "7, 9" in t
    assert "by hand" not in item_limit_text(63, 50, [])
    assert "not to bench the story" in t  # a familiar kicker is not proof the story ran


def test_only_issue_prompts_may_bench():
    from lib.prompts._edition_common import ISSUE_OVERRIDES, OVERRIDES
    assert "Never drop items" in OVERRIDES
    assert "Never drop items" not in ISSUE_OVERRIDES and "benched" in ISSUE_OVERRIDES
    for n in ("edit_edition", "critique_edition_issue", "improve_edition_issue"):
        text = get_prompt(n).system_prompt + get_prompt(n).user_prompt
        assert "{item_limit}" in text and "benched" in text
        assert "never drop" not in text.lower()
        assert "never merge" in text.lower()
    for n in ("critique_edition_section", "improve_edition_section"):
        text = get_prompt(n).system_prompt + get_prompt(n).user_prompt
        assert "never drop" in text.lower() and "benched" not in text
