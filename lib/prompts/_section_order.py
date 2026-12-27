"""Shared section-order rule for the newsletter and edition editing prompts.

The guideline order is config.yaml `section_seeds` (lib/appconfig.py), the same
list select's consolidate round uses as its section vocabulary.
"""
from __future__ import annotations

from typing import Sequence

_RULE = (
    "Order sections by editorial weight and newsworthiness first: the day's "
    "dominant story leads. For the rest, use the standing section order below "
    "as a guideline, inserting sections that are not on it where they fit and "
    "reordering as needed to keep related stories together. Culture and "
    "lighter items go at the end."
)


def section_order_text(seeds: Sequence[str]) -> str:
    """The order rule, followed by the numbered standing order when there is one."""
    if not seeds:
        return _RULE
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(seeds, 1))
    return f"{_RULE}\n\nStanding section order (a guideline):\n{numbered}"
