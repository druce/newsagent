"""critique_edition_issue — critique the whole edited issue (whole-issue critic loop, step 2).

The issue counterpart of critique_edition_section, and the edition analogue of
critique_newsletter: scores a JSON EditionIssue (from edit_edition or
improve_edition_issue) on issue order, copy edit against the docs/style/ house
style, kicker repeats within the issue and against the recent kickers, section
titles, subtitle + 5 alternatives, and coverage (every item kept or benched, none merged,
the item limit met). May ask to swap which stories are benched, never to merge.
"""
from __future__ import annotations

from typing import List

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._section_order import section_order_text
from lib.prompts._critic_schemas import CritiqueResult
from lib.prompts._edition_common import ISSUE_OVERRIDES, RULES


class CritiqueEditionIssueInput(BaseModel):
    issue_json: str            # the current EditionIssue, as JSON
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


_SYSTEM = """\
You are the editor-in-chief of Skynet and Chill, a daily AI newsletter, critiquing the managing editor's final edit of today's issue before it is published. Read it as one issue, the way a subscriber will. Your job is to find every material problem and give concrete, actionable edits; a separate editor applies them.

The ground truth is the incoming draft the final edit started from (THE DRAFT in the final-edit prompt, whose items carry `facts`, the original one-line summary). When it is in front of you, check coverage and facts against it.

For the issue, you WILL check:
1. Coverage: every item of the incoming draft appears exactly once, in a cluster or in `benched`; the counts meet ITEM LIMIT in the prompt and no hand-added id is benched; no id is missing, repeated or invented; no two stories were merged into one item; no item contains a URL. Name any violation by id. Judge the choice too: if a benched story is clearly stronger than one that was kept (house-style §5), name both ids and ask for the swap.
2. Facts: no summary states anything that is not in the item's `facts` or its drafted summary; no invented numbers, names or quotes.
3. Issue order (house-style §1 and SECTION ORDER in the prompt): the lead cluster is the day's dominant story by editorial weight (not input order) and has 3–10 items, the rest follow the standing order as a guideline with related stories kept together, and culture, oddities and light items sit at the tail. Items sit in the cluster that fits them; single-item clusters are folded into a relevant cluster or the final catchall. Items within each cluster run most consequential first, follow-ups and contrasts next, lighter items last.
4. Copy edit of every summary (house-style §2, §3 and §6): one plain sentence, actor first, present tense for current actions and statements, past for completed events, no terminal period, 15–25 words with a hard cap of 30 (count them and name every one over 30), one main fact plus its most striking specific (a semicolon may join one closely related second fact), no backstory, no source attribution (outlet or medium) anywhere; AI, US/UK/UN, `$40 billion`, `%`, one through nine spelled out, AP dates, no serial comma, hyphen in ranges, vendor spellings of model and company names, American spelling, straight quotes, no em dashes; grammar, typos and names. Judge each `source` against the §2 label table and flag a domain, page title, section tag, typo or a form the table says not to use, giving the correct label.
5. Kickers, issue-wide: judge each against the gold kickers in the docs. Does it land on its own and get funnier after the summary? Flag labels instead of jokes, generic AI wordplay, kickers that need a fact the summary omits, jokes aimed at the people harmed, pun words repeated in the summary, and kickers over 7 words (up to 10 is fine for a ventriloquism or deadpan line where the whole line is the joke). Across the WHOLE issue, no two kickers may share a pun word or frame (name both ids); none may repeat a frame on the gold-headlines repeat list or in the RECENT KICKERS list, including the same frame reworded (name the id and the recent kicker it repeats). Every item has exactly the required number of distinct `alt_kickers` that mix the techniques.
6. Section titles: each captures its cluster as a whole, is 2–6 words with no terminal punctuation (a question keeps its ?), punny but clear, and is in sentence case like the gold section headlines ("Gray market gold rush", "Bots and piece") (do not penalize sentence case; capitalizing every word is wrong unless a referenced title's own capitalization is the joke). A title must not reuse the pun word, reference or frame of a kicker in its cluster, no two titles may share a frame, and none may repeat the repeat list or the recent kickers. Each cluster has exactly the required number of `title_alts` that differ in joke. The titles came from the section writers: ask for a change only when one fails these checks or no longer fits its cluster, not for taste.
7. Subtitle (house-style §1, gold subtitles): 2–8 words riffing on the lead theme (a film, song or idiom twist works best), no typos, no prompt or instruction text (§6 item 1), and exactly 5 distinct `subtitle_alts` that differ in joke.
8. Flags and notes: a likely duplicate carries `flag` 'possible duplicate of "<the other item's kicker>"' on the later item; §5 cut candidates are flagged with a short reason; items without such a problem have `flag` null. `notes` are short one-liners for the editor-in-chief.

You will NOT:
- Recommend merging stories, or changing how many are `benched`. Never merge: once ITEM LIMIT is met, the fix for a kept item that is a duplicate, off-topic or weak is a `flag` (or a one-for-one swap with a stronger benched story).
- Recommend adding new information, content or sources, or changing ids. (Normalizing a source label per §2 is allowed.)

Score the issue 0-10 across coverage, facts, order, copy, kicker and title quality, and the subtitle. Any missing, repeated or invented id, merged items, invented fact, or URL caps the score at 4. Any kicker or title that repeats a recent kicker or a repeat-list frame, or two kickers in the issue sharing a frame, caps it at 7.
Set `accept` to true only when nothing material is left to fix (minor taste quibbles don't count); otherwise false, with every edit listed in `feedback`."""


_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

ITEM LIMIT
{item_limit}

Each item needs exactly {kicker_count} `alt_kickers`, each cluster exactly {kicker_count} `title_alts`, and the issue exactly 5 `subtitle_alts`.

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker, section-title and subtitle calibration and the repeat list; house-style.md = issue anatomy, item format, mechanics, selection, pre-send checklist)
{docs}

SECTION ORDER
{section_order_text}

RECENT KICKERS (printed in the last 30 days; no kicker or title in this issue may reuse one or its frame)
{recent_kickers_text}

THE ISSUE (JSON: subtitle, subtitle_alts, clusters in issue order, benched, notes)
{issue_json}

Critique this issue.

OUTPUT
Return ONLY a JSON object: {{"score": float (0-10), "feedback": "concrete edits to make, issue-level first, then cluster by cluster and item by item, referencing ids", "accept": bool}}"""


CRITIQUE_EDITION_ISSUE = PromptConfig(
    name="critique_edition_issue",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=CritiqueEditionIssueInput,
    output_schema=CritiqueResult,
    default_engine="subagent",
    reasoning_effort=6,
)

register_prompt(CRITIQUE_EDITION_ISSUE)


def render_user_prompt(inp: CritiqueEditionIssueInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
