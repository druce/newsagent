"""Fit a headline into a social post's character limit (Bluesky 300; X via Buffer 256 + URL).

`len()` counts code points, which is never fewer than Bluesky's graphemes, so a fitted
text is always within the limit. Truncation prefers a sentence end in the back half of
the limit, then a word boundary with "…", then a hard cut with "…".
"""
from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"[.!?][\"”’)]?(?=\s|$)")


def fit_post_text(text: str, limit: int = 300) -> tuple[str, bool]:
    """Return `(text_to_post, truncated)` with `len(text_to_post) <= limit`."""
    if len(text) <= limit:
        return text, False
    ends = [m.end() for m in _SENTENCE_END.finditer(text) if m.end() <= limit]
    if ends and ends[-1] >= limit // 2:
        return text[:ends[-1]], True
    space = text[:limit].rfind(" ")
    if space >= limit // 2:
        kept = text[:space].rstrip(" ,;:—–-")
        return kept + "…", True
    return text[:limit - 1] + "…", True
