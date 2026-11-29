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
