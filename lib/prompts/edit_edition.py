"""edit_edition — the final edit of the newsagent:edition draft (whole issue).

Adapts the rewrite step's whole-newsletter pass: takes every cluster (from
the edition draft loop with titles already written),
orders the issue, copy-edits each item against the house docs and the pre-send
checklist, de-duplicates kicker frames, turns the duplicate shortlist into flags,
and writes the subtitle. Also the WRITE step of the whole-issue critic loop
(critique_edition_issue / improve_edition_issue complete it).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._section_order import section_order_text
from lib.prompts._dispatch_schemas import EditionIssue
from lib.prompts._edition_common import ISSUE_OVERRIDES, ITEM_FIELDS, RULES


class EditEditionInput(BaseModel):
    sections: List[Dict[str, Any]]  # [{cat, items: [EditionItem + "facts": short_summary, "rating"]}]
    kicker_count: int
    recent_kickers: List[str]
    docs: str
    duplicates: List[Dict[str, Any]] = []  # [{"ids": [a, b], "reason": "cosine 0.83"}]
    item_limit: str = ""  # item_limit_text(): how many stories to bench, and which never to
    section_order: List[str] = []  # config.yaml section_seeds, in guideline order

    @computed_field
    @property
    def section_order_text(self) -> str:
        return section_order_text(self.section_order)


    @computed_field
    @property
    def sections_json(self) -> str:
        return json.dumps(self.sections, ensure_ascii=False, indent=1)

    @computed_field
    @property
    def recent_kickers_text(self) -> str:
        return "\n".join(f"- {k}" for k in self.recent_kickers) or "(none on file)"

    @computed_field
    @property
    def duplicates_text(self) -> str:
        return "\n".join(
            f"- ids {', '.join(str(i) for i in d.get('ids', []))}: {d.get('reason', '')}"
            for d in self.duplicates) or "(none flagged)"

    @computed_field
    @property
    def overrides(self) -> str:
        return ISSUE_OVERRIDES.format(kicker_count=self.kicker_count)

    @computed_field
    @property
    def item_fields(self) -> str:
        return ITEM_FIELDS.format(kicker_count=self.kicker_count)


_SYSTEM = """\
You are the managing editor of Skynet and Chill, doing the final edit of today's issue before it goes to the editor-in-chief. The items are drafted; your job is to make the issue read as one published issue: right order, clean copy, the funniest kickers and section titles, a subtitle that sells it."""

_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

ITEM LIMIT
{item_limit}

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker calibration and the repeat list; house-style.md = issue anatomy, item format, mechanics, selection, pre-send checklist)
{docs}

SECTION ORDER
{section_order_text}

KICKERS USED IN THE LAST 30 DAYS (do not reuse these, or their frames)
{recent_kickers_text}

THE FINAL EDIT — do these in order, as separate passes over the whole issue:

1. Shape the issue (house-style §1).
   - Order the clusters by SECTION ORDER above. The lead is the day's dominant story by editorial weight, not by input order, with 3–10 items; oddities and light items go at the tail with culture.
   - You may move an item to a better-fitting cluster, split a cluster, merge clusters, or rename a cluster (`cat` is a working label, not printed). Single-item clusters should be moved to a relevant cluster or the final catchall cluster. Never merge multiple items into a single item.
   - Meet ITEM LIMIT now, before the copy edit, by moving items to `benched`.

2. Copy edit every item.
   - Simplify every `summary`: it is the headline, so make it as simple as possible. One plain sentence, 15–25 words, hard cap 30. COUNT THE WORDS of every summary and cut any over 30. One main fact: who did what, plus the single most striking specific; drop backstory, "who previously…" modifiers, lists and secondary names. A semicolon may join one closely related second fact, within the cap; never a second sentence. When in doubt, cut a clause, not the specific.
   - Check `summary` against §2 and §3: actor first, present tense for current actions and statements, past for completed events, no terminal period. Use AI, US/UK/UN, `$40 billion`, `%`, one through nine spelled out, AP dates, no serial comma, hyphen in ranges, model and company names as the vendor writes them, American spelling, straight quotes, and no em dashes.
   - Fix grammar, typos and names (§6 items 2, 5 and 6).
   - Check each `source` against the §2 label table.
   - Each item carries `facts` (the original one-line summary) as ground truth, and `rating` (higher = more newsworthy). Your summary may not state anything that is not in `facts` or the drafted summary.

3. Punch up the kickers.
   - Read every kicker as a reader would: does it land on its own and get funnier after the summary?
   - Replace weak ones: labels instead of jokes, generic AI wordplay, kickers that need a fact the summary omits, or kickers that target the people harmed. You may promote one of the item's `alt_kickers` and refill the alternatives.
   - No two kickers in the issue may share a pun word or frame. Nothing may repeat the gold-headlines repeat list or the recent-kickers list above.
   - Keep the pun word out of the summary.
   - Make sure every item still has exactly the required number of distinct `alt_kickers` that mix the techniques.

4. Title every cluster (house-style §1; calibrate on the gold section headlines; voice per style-guide.md).
   - A cluster may arrive with a `title` and `title_alts` from the section writer. Keep them as the starting point: refine the title only when the change is clearly better (it clashes with a kicker or another title, repeats a listed frame, or no longer fits after you moved items), and keep exactly {kicker_count} `title_alts`. A cluster that arrives without a title, or that you split, merged or rebuilt, gets a new one.
   - Each cluster's printed `title` is 2–6 words with no terminal punctuation (a question keeps its ?), a pun, title/pop-culture swap, idiom twist or deadpan that captures the cluster as a whole, not just its first item. Use sentence case like the gold section headlines ("Gray market gold rush", "Bots and piece"): capitalize only the first word and proper nouns, except where a referenced title's own capitalization is the joke.
   - The title must not reuse the pun word, reference or frame of any kicker in its cluster (especially the first one). No two titles in the issue may share a frame. Nothing may repeat the gold-headlines repeat list or the recent-kickers list.
   - Provide exactly {kicker_count} more in `title_alts`, mixing the techniques, differing in joke and not just wording.

5. Subtitle (house-style §1; calibrate on the gold subtitles).
   - Write 2–8 words riffing on the lead theme. A film, song or idiom twist works best.
   - Provide 5 more in `subtitle_alts`.
   - Read it aloud: no typos, and no prompt or instruction text (§6 item 1).

6. Pre-send checklist (§6).
   - Re-check names, source labels and grammar on the final text.
   - Keep or refine the `flag`s: a possible duplicate, or a §5 cut candidate. The editor-in-chief decides on the items you kept; you only flag them.
   - Read both items of every pair under POSSIBLE DUPLICATES. Unless they are plainly different stories, set `flag` on the one that comes later in issue order to `possible duplicate of "<the other item's kicker>"` and keep both items unless ITEM LIMIT has you bench one (never merge them). A pair that is plainly two different stories gets no flag.

7. Notes. Put each one-line statement of how you read an ambiguous instruction, plus anything the editor-in-chief must know, in `notes`. Keep it short; an empty list is fine.

POSSIBLE DUPLICATES (item-id pairs whose headlines are close by embedding similarity; a shortlist to check, not a verdict)
{duplicates_text}

THE DRAFT (JSON: clusters of items)
{sections_json}

OUTPUT
Return ONLY a JSON object:
{{"subtitle": str, "subtitle_alts": [5 strings], "clusters": [{{"cat": str, "title": str, "title_alts": [{kicker_count} strings], "items": [...]}}, ...], "benched": [{{<item fields>, "cat": str, "reason": str}}, ...], "notes": [str, ...]}}
Clusters are in issue order, and items are in order within each cluster. Every input item `id` appears exactly once, in a cluster or in `benched`. Do not include `facts` or `rating` in the output.
{item_fields}"""


EDIT_EDITION = PromptConfig(
    name="edit_edition",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=EditEditionInput,
    output_schema=EditionIssue,
    default_engine="subagent",
    reasoning_effort=8,
)

register_prompt(EDIT_EDITION)


def render_user_prompt(inp: EditEditionInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
