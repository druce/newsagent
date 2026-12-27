"""improve_edition_section — revise one edition section from a critique (critic loop, step 3).

The edition counterpart of improve_section: applies critique_edition_section's
feedback to a JSON EditionSection and returns the revised EditionSection, holding
the shared SECTION_RULES (never merge, never drop, every id exactly once).
"""
from __future__ import annotations

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._dispatch_schemas import EditionSection
from lib.prompts._edition_common import ITEM_FIELDS, OVERRIDES, RULES
from lib.prompts.write_edition_draft_section import SECTION_RULES


class ImproveEditionSectionInput(BaseModel):
    section_json: str     # the current EditionSection draft, as JSON
    feedback: str         # the critic's feedback
    stories_json: str     # the input stories (ground truth for facts, ids, sources, ratings)
    kicker_count: int
    docs: str

    @computed_field
    @property
    def overrides(self) -> str:
        return OVERRIDES.format(kicker_count=self.kicker_count)

    @computed_field
    @property
    def item_fields(self) -> str:
        return ITEM_FIELDS.format(kicker_count=self.kicker_count)


_SYSTEM = """\
You are the editor of Skynet and Chill, a daily AI newsletter, revising one drafted section of today's issue based on a critique. Apply the critique's recommendations precisely, then re-check the whole section against the section rules. Do NOT add new information, do NOT introduce new stories, and do NOT change ids. You may normalize a `source` label per the house-style §2 label table.

The section rules hold even if the critique says otherwise. In particular: never merge and never drop stories — if the critique asks you to remove or combine an item, keep it and set its `flag` instead; every input id stays exactly once; you never write URLs. After revising, COUNT THE WORDS of every summary again (15–25, hard cap 30).

THE SECTION RULES
""" + SECTION_RULES


_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker and section-title calibration and the repeat list; house-style.md = item format, mechanics, selection)
{docs}

INPUT STORIES (JSON; ground truth for ids, facts, source labels and ratings)
{stories_json}

CURRENT SECTION (JSON)
{section_json}

CRITIQUE
{feedback}

Revise the section.

OUTPUT
Return ONLY the revised section as a JSON object: {{"cat": "<unchanged>", "title": str, "title_alts": [{kicker_count} strings], "items": [...]}} with one item per input story, in narrative order.
{item_fields}"""


IMPROVE_EDITION_SECTION = PromptConfig(
    name="improve_edition_section",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=ImproveEditionSectionInput,
    output_schema=EditionSection,
    default_engine="subagent",
    reasoning_effort=8,
)

register_prompt(IMPROVE_EDITION_SECTION)


def render_user_prompt(inp: ImproveEditionSectionInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
