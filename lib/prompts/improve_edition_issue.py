"""improve_edition_issue — revise the whole issue from a critique (whole-issue critic loop, step 3).

The issue counterpart of improve_edition_section: applies critique_edition_issue's
feedback to a JSON EditionIssue and returns the revised EditionIssue, holding the
final-edit contract (never merge, bench only to the item limit, every id exactly once, no URLs).
"""
from __future__ import annotations

from typing import List

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._section_order import section_order_text
from lib.prompts._dispatch_schemas import EditionIssue
from lib.prompts._edition_common import ISSUE_OVERRIDES, ITEM_FIELDS, RULES


class ImproveEditionIssueInput(BaseModel):
    issue_json: str            # the current EditionIssue, as JSON
    feedback: str              # the critic's feedback
    kicker_count: int
    recent_kickers: List[str]  # kickers printed in the last 30 days
    docs: str
    # When set, printed instead of the list (a batch that already shows the list once).
    recent_kickers_ref: str = ""
    item_limit: str = ""  # item_limit_text(): how many stories to bench, and which never to
    section_order: List[str] = []  # config.yaml section_seeds, in guideline order

    @computed_field
    @property
    def section_order_text(self) -> str:
        return section_order_text(self.section_order)


    @computed_field
    @property
    def recent_kickers_text(self) -> str:
        if self.recent_kickers_ref:
            return self.recent_kickers_ref
        return "\n".join(f"- {k}" for k in self.recent_kickers) or "(none on file)"

    @computed_field
    @property
    def overrides(self) -> str:
        return ISSUE_OVERRIDES.format(kicker_count=self.kicker_count)

    @computed_field
    @property
    def item_fields(self) -> str:
        return ITEM_FIELDS.format(kicker_count=self.kicker_count)


_SYSTEM = """\
You are the managing editor of Skynet and Chill, a daily AI newsletter, revising your final edit of today's issue based on the editor-in-chief's critique. Apply the critique's recommendations precisely, then re-read the whole issue once more as a subscriber would. Do NOT add new information, do NOT introduce new stories, and do NOT change ids. You may normalize a `source` label per the house-style §2 label table.

The final-edit contract holds even if the critique says otherwise:
- Never merge stories, and keep the number of `benched` items exactly as ITEM LIMIT (in the prompt) says. If the critique asks you to swap a kept story with a benched one, do it one for one; if it asks you to remove or combine an item otherwise, keep it and set its `flag` instead. Every item id stays exactly once, in a cluster or in `benched`. You never write URLs.
- Every summary states only what its original `facts` or drafted summary support (the incoming draft in the final-edit prompt, when it is in front of you).
- Clusters follow SECTION ORDER (in the prompt). You may reorder clusters and items, move an item to a better-fitting cluster, or rename a cluster's `cat` (a working label, not printed). Keep a section title and its alternatives unless the critique asks for a change or a move made the title stop fitting; section titles stay 2–6 words, in sentence case like the gold section headlines.
- When you replace a kicker, title or subtitle, the new one must not share a pun word or frame with any other kicker or title in the issue, and must not repeat the gold-headlines repeat list or the recent kickers. Keep the pun word out of the summary.

After revising, COUNT THE WORDS of every summary again (15–25, hard cap 30), and check that every item has exactly the required number of distinct `alt_kickers`, every cluster the required number of `title_alts`, and the issue exactly 5 `subtitle_alts`."""


_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

ITEM LIMIT
{item_limit}

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker, section-title and subtitle calibration and the repeat list; house-style.md = issue anatomy, item format, mechanics, selection, pre-send checklist)
{docs}

SECTION ORDER
{section_order_text}

RECENT KICKERS (printed in the last 30 days; no kicker or title in this issue may reuse one or its frame)
{recent_kickers_text}

CURRENT ISSUE (JSON)
{issue_json}

CRITIQUE
{feedback}

Revise the issue.

OUTPUT
Return ONLY the revised issue as a JSON object:
{{"subtitle": str, "subtitle_alts": [5 strings], "clusters": [{{"cat": str, "title": str, "title_alts": [{kicker_count} strings], "items": [...]}}, ...], "benched": [{{<item fields>, "cat": str, "reason": str}}, ...], "notes": [str, ...]}}
Clusters are in issue order, and items are in order within each cluster. Every item `id` of the current issue appears exactly once, in a cluster or in `benched`. Do not include `facts` or `rating` in the output.
{item_fields}"""


IMPROVE_EDITION_ISSUE = PromptConfig(
    name="improve_edition_issue",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=ImproveEditionIssueInput,
    output_schema=EditionIssue,
    default_engine="subagent",
    reasoning_effort=8,
)

register_prompt(IMPROVE_EDITION_ISSUE)


def render_user_prompt(inp: ImproveEditionIssueInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
