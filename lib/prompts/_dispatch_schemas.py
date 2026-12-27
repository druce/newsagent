"""Result schemas for Agent-dispatch draft/rewrite outputs.

The Agent runs the full critic-optimizer loop inside its own context, so its
single result file must capture the entire transcript (final draft + per-
iteration scores and feedbacks).
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel


class DraftSectionResult(BaseModel):
    cat: str
    final_section_markdown: str
    iterations: int
    scores: List[float]
    feedbacks: List[str]
    accepted: bool


class RewriteResult(BaseModel):
    final_newsletter_markdown: str
    title: str
    iterations: int
    scores: List[float]
    feedbacks: List[str]
    accepted: bool


# ── newsagent:edition ────────────────────────────────────────────────────────

class EditionItem(BaseModel):
    id: int                      # published_articles.id — URL is looked up by it
    kicker: str
    summary: str
    source: str
    alt_kickers: List[str]
    flag: Optional[str] = None   # e.g. 'possible duplicate of "<kicker>"'


class EditionSection(BaseModel):
    cat: str
    items: List[EditionItem]
    title: str = ""              # printed `## title`; written by the section writer, refined by the issue pass
    title_alts: List[str] = []


class EditionDraftResult(EditionSection):
    """One section's write → critique → improve loop: final section + transcript."""
    iterations: int
    scores: List[float]
    feedbacks: List[str]
    accepted: bool


class BenchedItem(EditionItem):
    """A finished story the issue edit left out to reach the item limit; round 2 can restore it."""
    cat: str                     # the cluster it would sit in
    reason: str                  # one short line, led by the house-style §5 cut label


class EditionIssue(BaseModel):
    subtitle: str
    subtitle_alts: List[str]
    clusters: List[EditionSection]
    benched: List[BenchedItem] = []
    notes: List[str] = []


class EditionIssueResult(EditionIssue):
    """The whole-issue edit → critique → improve loop: final issue + transcript."""
    iterations: int
    scores: List[float]
    feedbacks: List[str]
    accepted: bool

