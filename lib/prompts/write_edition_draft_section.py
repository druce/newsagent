"""write_edition_draft_section — first draft of one edition section (critic loop, step 1).

Combines write_section's section rules (punny sentence-case title, short specific
headlines, narrative order) with write_edition_section's house-style item format
(kicker + summary + source label + alt kickers, keyed by published_articles.id).
Unlike write_section it never merges or drops stories: it flags them instead.
critique_edition_section and improve_edition_section complete the loop and reuse
SECTION_RULES so all three enforce the same contract.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._dispatch_schemas import EditionSection
from lib.prompts._edition_common import ITEM_FIELDS, OVERRIDES, RULES


class WriteEditionDraftSectionInput(BaseModel):
    cat: str
    stories: List[Dict[str, Any]]  # {id, title, summary, short_summary, source, rating}, rating order
    kicker_count: int
    docs: str

    @computed_field
    @property
    def stories_json(self) -> str:
        return json.dumps(self.stories, ensure_ascii=False, indent=1)

    @computed_field
    @property
    def overrides(self) -> str:
        return OVERRIDES.format(kicker_count=self.kicker_count)

    @computed_field
    @property
    def item_fields(self) -> str:
        return ITEM_FIELDS.format(kicker_count=self.kicker_count)


# The section contract shared by the writer, the critic and the improver.
# Static text (no format fields): the required alternative count is stated in each
# user prompt via OVERRIDES / ITEM_FIELDS.
SECTION_RULES = """\
1. Section title (`title`)
- Infer the dominant, unifying theme of the stories, weighted by count x rating — the section as a whole, not just its first item.
- Write a punchy/punny title of 2–6 words, no terminal punctuation (a question keeps its ?): a film, song, idiom or genre riff, pun or deadpan, calibrated on the gold section headlines.
- Section titles use sentence case, like the gold section headlines ("Gray market gold rush", "Bots and piece"): capitalize only the first word and proper nouns, except where a referenced title's own capitalization is the joke.
- The title must not reuse the pun word, reference or frame of any kicker in the section (especially the first one), nor anything on the gold-headlines repeat list.
- `title_alts`: exactly the required number of alternative titles, same rules, mixing the techniques and differing in joke, not just wording.

2. Item summaries (`summary` — this is the headline)
- One crisp, specific, factual sentence in active voice, actor first, present tense for current actions and statements, past for completed events, no terminal period: who did what, plus the single most striking specific (key number, date or named entity when present).
- 15–25 words, hard cap 30. COUNT THE WORDS of every summary before output and rewrite any over 30. Long summaries are the single most common review failure — when in doubt, cut a clause, not the specific. One main fact; drop backstory, "who previously…" modifiers, lists and secondary names. A semicolon may join one closely related second fact, within the cap; never a second sentence.
- Sentence case (capitalize only the first word and proper nouns). Never capitalize every word or use all caps.
- No clickbait, hype words ("groundbreaking," "revolutionary") or jargon; gloss or drop any term a general tech reader wouldn't know.
- No source attribution anywhere in it: never name the outlet or medium ("Reuters reports", "a blog post argues", "according to a new article"). Only people and institutions that are part of the story may be named.
- Start from `short_summary` and make it shorter; use the `summary` bullets only to check facts and pick the best specific. Every fact, number and name must appear in the input. If `short_summary` and `summary` are empty or "no content" (failed download), build the item from `title` alone, add nothing beyond it, and set `flag` to "no content: summary from headline only".
- Apply the house-style §3 mechanics (AI, US, $40 billion, %, one through nine spelled out, AP dates, no serial comma, hyphen in ranges, American spelling, straight quotes, no em dashes).

3. Kickers (`kicker`, `alt_kickers`)
- Per the docs (gold-headlines.md): 1–7 words, about 3 is typical (up to 10 for a ventriloquism or deadpan line where the whole line is the joke); one recognizable reference hooked on a concrete noun from the story, with a point of view aimed at the powerful or absurd party. It must land on its own and get funnier after the summary.
- Keep the pun word out of the summary (reword the summary, not the facts). No two kickers in the section may share a pun word or frame, and none may use a frame on the gold-headlines repeat list.
- `alt_kickers`: exactly the required number, mixing the techniques, differing in joke, not just wording.

4. Source label (`source`): the given `source` is the raw site name and may be a domain, page title or section tag ("nytimes.com", "theregister", "TNW | Openai"). Normalize it to the publication's name per the house-style §2 label table: domain → publication name ("The New York Times", "The Register", "TNW"), fix typos, drop section tags, and use the table's listed forms where it names one. Never invent a publication the story doesn't come from.

5. Narrative order: arrange the items for a logical, compelling flow — the biggest, most consequential story first, then related follow-ups and contrasts, and forward-looking or lighter items last.

6. Never merge, never drop.
- You never merge stories: stories about the same event stay separate items, each written in its own words; set `flag` on the later one to 'possible duplicate of "<the other item's kicker>"'.
- You never drop stories: an item that doesn't fit the section's theme, or a weak one (rating < 3), stays in the section with `flag` set to one short line giving the reason (e.g. "off-topic: belongs in a security section", "weak: rating 2.4, vendor PR without a hook"). The editor-in-chief decides on flagged items; you only flag. Otherwise leave `flag` null.

7. Ids and links: every input `id` appears exactly once in `items`, copied unchanged. You never write URLs; links are attached later from the database by `id`."""


_SYSTEM = """\
You are the editor of Skynet and Chill, a daily AI newsletter. You write one section of today's issue from a set of already-chosen stories: a section title, and for each story a kicker (the joke), a one-sentence factual summary that serves as the headline, and a source label, in the house style below.

THE SECTION RULES
""" + SECTION_RULES


_USER = """\
RULES
{rules}

RULES FOR THIS DRAFT (these override the docs where they conflict)
{overrides}

THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker and section-title calibration and the repeat list; house-style.md = item format, mechanics, selection)
{docs}

TASK
Section (working label, not printed): {cat}
Write this section following the section rules: the title plus exactly {kicker_count} `title_alts`, and one item per story, in narrative order. The stories are sorted by rating (highest first); that is not necessarily the narrative order.

STORIES (JSON)
{stories_json}

OUTPUT
Return ONLY a JSON object: {{"cat": "<the section label above>", "title": str, "title_alts": [{kicker_count} strings], "items": [...]}} with one item per input story, in narrative order.
{item_fields}"""


WRITE_EDITION_DRAFT_SECTION = PromptConfig(
    name="write_edition_draft_section",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=WriteEditionDraftSectionInput,
    output_schema=EditionSection,
    default_engine="subagent",
    reasoning_effort=8,
)

register_prompt(WRITE_EDITION_DRAFT_SECTION)


def render_user_prompt(inp: WriteEditionDraftSectionInput) -> str:
    return _USER.format(rules=RULES, **inp.model_dump())
