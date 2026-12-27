"""Shared text for the newsagent:edition prompts."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

STYLE_DIR = Path(__file__).resolve().parents[2] / "docs" / "style"
STYLE_FILES = ("style-guide.md", "gold-headlines.md", "house-style.md")

# Editor-supplied, verbatim. Do not paraphrase.
RULES = """\
- Be funny first: the best joke may bend length, technique or format rules within reason. These rules never bend:
- Never invent facts, numbers, quotes or links. Change a URL only to strip tracking parameters.
- Italic asides are the editor's: fix typos and broken markdown only; never reword, move or write new ones.
- Aim jokes at the powerful or absurd party, never at the people harmed.
- When an instruction is ambiguous, apply the most likely reading and state it in one line."""

# Overrides of the docs, decided by the editor for this command.
_OVERRIDES = """\
- EVERY item gets a kicker (this overrides house-style's "most items carry a kicker"; the editor deletes the ones that don't land).
- Under every item, propose exactly {kicker_count} alternative kickers in `alt_kickers`. Across an item's alternatives, mix the five techniques in gold-headlines.md (title/pop-culture swap, pun on a name, idiom or jargon twist, deadpan, ventriloquism); do not give the same technique twice in a row. Alternatives must differ in joke, not just wording.
- <<DROP_RULE>> If an item looks like a duplicate of another, or like something house-style §5 would cut, keep it and set `flag` to one short line; for a cut candidate, lead with the house-style §5 cut label (e.g. 'possible duplicate of "Board stiff"', "Vendor PR: launch without a hook", "Small round: $8 million seed"). Otherwise leave `flag` null.
- You do not write links. Each item is identified by its `id`; links are attached later from the database."""

# Section prompts: a section writer sees one section, so it never drops anything.
OVERRIDES = _OVERRIDES.replace(
    "<<DROP_RULE>>", "Never drop items or merge multiple items into a single item.")
# Whole-issue prompts: stories may move to `benched`, only as ITEM LIMIT says.
ISSUE_OVERRIDES = _OVERRIDES.replace(
    "<<DROP_RULE>>", "Never merge multiple items into a single item. Move items to `benched` only as "
    "ITEM LIMIT says; every other item stays in a cluster.")


def item_limit(max_items: int, pinned_ids: Iterable[int]) -> int:
    """Most stories the issue may keep: hand-added ones are never benched, so they can raise it."""
    return max(int(max_items), len(set(pinned_ids)))


def item_limit_text(n: int, limit: int, pinned_ids: Iterable[int]) -> str:
    """The ITEM LIMIT block of the whole-issue prompts."""
    if n <= limit:
        return (f"The draft has {n} items and the limit is {limit}. Bench nothing: `benched` is [] "
                "and every item stays in a cluster.")
    pinned = sorted(set(pinned_ids))
    text = (
        f"The draft has {n} items and the limit is {limit}. Move exactly {n - limit} of them, the "
        f"weakest, to `benched`, so exactly {limit} stay in the clusters. Choose with house-style §5:\n"
        "- First, a true duplicate: when two items report the same specific news, bench the one with "
        "less news in it or the weaker source.\n"
        "- Next, items with a §5 cut label (vendor PR, small round, trade/supply chain, paper without "
        "a hook, regional, lab product news, sponsored), lowest `rating` first.\n"
        "- Then the least newsworthy of a crowded section, so no one theme swamps the issue.\n"
        "- Protect what §5 says is usually kept, even at a middling rating: rogue agents, bubble and "
        "debt, lab drama, politics, power backlash, jobs numbers, odd consumer stories, culture, "
        "op-eds with a clear thesis. `rating` is a hint, not the verdict.\n"
        "- Stories an earlier issue ran are already out of the draft. Resembling a recent kicker is a "
        "reason to rewrite the kicker, not to bench the story.\n"
        "- Don't leave a cluster with a single item; move the leftover to a related cluster.\n"
        "A benched item keeps its finished fields (kicker, summary, source, alt_kickers) at full "
        "quality, because the editor can restore it, plus `cat` (the cluster it would sit in) and "
        "`reason` (one short line, led by the §5 label).")
    if pinned:
        text += ("\nNever bench these ids, which the editor added by hand: "
                 + ", ".join(map(str, pinned)) + ".")
    return text


def load_style_docs(style_dir: Path = STYLE_DIR, files: tuple[str, ...] = STYLE_FILES) -> str:
    """The editorial docs (default: all three), concatenated with file headers."""
    parts = []
    for name in files:
        parts.append(f"===== {name} =====\n{(style_dir / name).read_text().strip()}\n")
    return "\n".join(parts)


ITEM_FIELDS = """\
Each item object has exactly these fields:
  - `id` (int): copied unchanged from the input.
  - `kicker` (str): the best kicker, sentence case, no trailing colon. A question kicker ends in `?`.
  - `summary` (str): the house-style §2 item sentence.
  - `source` (str): the publication name per the house-style §2 label table (not a domain, page title or section tag).
  - `alt_kickers` (list of str): exactly {kicker_count} alternatives, same format as `kicker`.
  - `flag` (str or null)."""
