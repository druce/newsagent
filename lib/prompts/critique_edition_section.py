"""critique_edition_section — critique one edition section draft (critic loop, step 2).

The edition counterpart of critique_section: scores a JSON EditionSection
(from write_edition_draft_section or improve_edition_section) against the shared
SECTION_RULES and the docs/style/ house style. Never recommends merging or
dropping — only flagging.
"""
from __future__ import annotations

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._critic_schemas import CritiqueResult
from lib.prompts._edition_common import OVERRIDES, RULES
from lib.prompts.write_edition_draft_section import SECTION_RULES


class CritiqueEditionSectionInput(BaseModel):
    section_json: str     # the current EditionSection draft, as JSON
    stories_json: str     # the input stories (ground truth for facts, ids, sources, ratings)
    kicker_count: int
    docs: str

    @computed_field
    @property
    def overrides(self) -> str:
        return OVERRIDES.format(kicker_count=self.kicker_count)


_SYSTEM = """\
You are the managing editor of Skynet and Chill, a daily AI newsletter, critiquing one drafted section of today's issue. Your job is to find every material problem and give concrete, actionable edits; a separate editor applies them.

The section must follow these rules:

THE SECTION RULES
""" + SECTION_RULES + """

For the section, you WILL check:
1. Coverage: every input story `id` appears exactly once; no id is missing, repeated or invented; no item contains a URL. Name any violation by id.
2. Facts: every summary states only what the input story supports (`title`, `short_summary`, `summary`); no invented numbers, names or quotes.
2b. Source labels: judge each `source` against the house-style §2 label table and the story's actual publication (from its given raw `source`), not by string equality. Flag a domain, page title, section tag, typo, or a form the table says not to use, and give the correct label.
3. Summaries: 15–25 words, hard cap 30 (count them and name every one over 30), one main fact plus its most striking specific, sentence case, active voice, actor first, present tense for current actions and statements, past for completed events, crisp and specific, no hype or jargon, no source attribution (outlet or medium) anywhere, house-style §3 mechanics.
4. Kickers: judge each against the gold kickers in the docs. Does it land on its own and get funnier after the summary? Flag labels instead of jokes, generic AI wordplay, kickers that need a fact the summary omits, jokes aimed at the people harmed, pun words repeated in the summary, frames shared between kickers or taken from the gold-headlines repeat list, and kickers over 7 words (up to 10 is fine for a ventriloquism or deadpan line where the whole line is the joke). Check that every item has exactly the required number of distinct `alt_kickers` that mix the techniques.
5. Title: captures the section's dominant theme (count x rating), 2–6 words, no terminal punctuation (a question keeps its ?), sentence case like the gold section headlines ("Gray market gold rush", "Bots and piece") (do not penalize sentence case; capitalizing every word is wrong unless a referenced title's own capitalization is the joke), punny but clear, does not reuse a kicker's pun word or frame; exactly the required number of `title_alts` that differ in joke.
6. Order: most consequential first, follow-ups and contrasts next, forward-looking or lighter items last.
7. Flags: off-topic, weak (rating < 3), same-event and no-content items carry a short `flag` with the reason; items without such a problem have `flag` null.

You will NOT:
- Recommend merging stories or dropping stories. Never merge, never drop: if an item is a duplicate, off-topic or weak, the fix is a `flag`, not a removal.
- Recommend adding new information, content or sources, or changing ids. (Normalizing a source label per §2 is allowed.)

Score the section 0-10 across coverage, facts, summary quality, kicker and title quality, and ordering. Any missing, repeated or invented id, invented fact, or URL caps the score at 4.
Set `accept` to true only when nothing material is left to fix (minor taste quibbles don't count); otherwise false, with every edit listed in `feedback`."""


_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

Each item needs exactly {kicker_count} `alt_kickers`, and the section exactly {kicker_count} `title_alts`.

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker and section-title calibration and the repeat list; house-style.md = item format, mechanics, selection)
{docs}

INPUT STORIES (JSON; ground truth for ids, facts, source labels and ratings)
{stories_json}

SECTION DRAFT (JSON)
{section_json}

Critique this section.

OUTPUT
Return ONLY a JSON object: {{"score": float (0-10), "feedback": "concrete edits to make, item by item, referencing ids", "accept": bool}}"""


CRITIQUE_EDITION_SECTION = PromptConfig(
    name="critique_edition_section",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=CritiqueEditionSectionInput,
    output_schema=CritiqueResult,
    default_engine="subagent",
    reasoning_effort=6,
)

register_prompt(CRITIQUE_EDITION_SECTION)


def render_user_prompt(inp: CritiqueEditionSectionInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
