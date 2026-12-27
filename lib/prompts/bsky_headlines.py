"""bsky_headlines — punny rewrites of Bluesky digest headlines.

Originally ported from the legacy Bluesky notebook (cell 24); the voice now
loads from docs/style/ (style-guide.md + gold-headlines.md), the same single
source newsagent:edition uses. Each headline becomes a short kicker-style
rewrite. One rewrite per input headline, in the same order. These rewrites are a
SEPARATE artifact — they are not injected into the digest HTML, which uses the
plain post text (matching the legacy skynet.html).
"""
from __future__ import annotations

import json
from typing import List

from pydantic import BaseModel, computed_field

from lib.llm import PromptConfig, register_prompt
from lib.prompts._edition_common import load_style_docs


# Voice and kicker calibration come from docs/style/ (single source, shared with
# newsagent:edition). house-style.md is left out: item format, mechanics and
# selection don't apply to a standalone rewrite.
BSKY_STYLE_FILES = ("style-guide.md", "gold-headlines.md")


class BskyHeadlinesInput(BaseModel):
    headlines: List[str]  # the digest headlines (post texts), in final order

    @computed_field
    @property
    def headlines_json(self) -> str:
        return json.dumps(
            [{"index": i, "headline": h} for i, h in enumerate(self.headlines)]
        )

    @computed_field
    @property
    def docs(self) -> str:
        return load_style_docs(files=BSKY_STYLE_FILES)


class BskyHeadlinesOutput(BaseModel):
    headlines: List[str]  # one punny rewrite per input headline, same order


_SYSTEM = """\
You are the editor of Skynet and Chill, a witty, irreverent daily AI newsletter.
You rewrite news headlines as kickers: short jokes in the newsletter's voice.
The voice, the gold kickers and the repeat list are in THE DOCS in the user
message; follow them.

For EACH input headline, write one rewrite that is a kicker in the house style:
\t• 1-7 words (up to 10 for a ventriloquism or deadpan line where the whole
\t  line is the joke); about 3 is typical
\t• One recognizable reference, hooked on a concrete noun from that headline,
\t  with a point of view aimed at the powerful or absurd party
\t• Sentence case, except where a referenced title's own capitalization is the joke
\t• No generic AI splices, no stacked puns, nothing from the gold lists or the
\t  repeat list, and no two rewrites sharing a pun word or frame
\t• Never invent facts; the joke must fit the headline's actual news

Return exactly one rewrite per headline, in the same order as the input."""

_USER = """\
THE DOCS (style-guide.md = voice and stance; gold-headlines.md = kicker calibration and the repeat list)
{docs}

Generate one punny rewrite for each of these headlines, in the same order:

{headlines_json}

Return one rewrite per headline, in the same order."""


BSKY_HEADLINES = PromptConfig(
    name="bsky_headlines",
    system_prompt=_SYSTEM,
    user_prompt=_USER,
    input_schema=BskyHeadlinesInput,
    output_schema=BskyHeadlinesOutput,
    default_engine="subagent",
    reasoning_effort=4,
)

register_prompt(BSKY_HEADLINES)
