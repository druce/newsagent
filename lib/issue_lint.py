"""Automatic style fixes and leftover flags for an edition issue, before it reaches beehiiv.

Both use lib/check.py's rules, so round 2, the import and /check agree:
- `autofix` applies the mechanical house-style fixes (house-style §2 labels, §3) and logs
  each changed field. Kickers, titles and subtitles get only the fixes that can't spoil a joke.
- `leftovers` runs `lint` on what remains and points each finding at a story or section.
- `split_flag` / `live_flag` sort the issue agent's own flags: keeping a story settles a
  "weak, cut it?" flag, and dropping one of a pair settles a duplicate flag.
"""
from __future__ import annotations

import copy
import re

from lib.check import FOOTER, _mechanics, _summary_checks, label_table, lint
from lib.edition import link_text
from lib.utilities import strip_tracking_params

# "typo" covers repeated words too; only its double-space hits are fixed (see _applies).
_SAFE = {"curly_quotes", "abbrev", "money", "dash"}
_SUMMARY = _SAFE | {"percent", "date", "spelling", "terminal_period"}
AUTO_KINDS = _SUMMARY | {"label_table", "label_format", "tracking_params"}
_MAX_PASSES = 6  # each pass can expose one more fix (U.S. at the end, then its period)
_ALWAYS_A_NAME = {"labour"}  # capitalized, it is the party even at the start of a sentence

# Layout findings: the import adds the images, breaks and footer, and beehiiv's settings
# hold the title and subject. The page shows the story count itself.
_LAYOUT = {"missing_image", "extra_images", "image_position", "content_break", "footer", "title",
           "subject", "preview", "extraneous", "item_count", "label_format"}


# ── automatic fixes ──────────────────────────────────────────────────────────

def _applies(f: dict, text: str, kinds: set[str]) -> bool:
    if f["new"] is None:
        return False
    if f["kind"] == "typo":
        return "  " in f["old"]
    if f["kind"] == "spelling" and f["old"][:1].isupper():  # mid-sentence, probably a name
        return ("spelling" in kinds and text.startswith(f["old"])
                and f["old"].lower() not in _ALWAYS_A_NAME)
    return f["kind"] in kinds


def _replace(text: str, old: str, new: str) -> str:
    left = r"(?<!\w)" if re.match(r"\w", old) else ""
    return re.sub(left + re.escape(old) + r"(?!\w)", lambda _: new, text)


def _fix_text(text: str, kinds: set[str]) -> tuple[str, list[str]]:
    done: list[str] = []
    for _ in range(_MAX_PASSES):
        found = (
            [f for f in _summary_checks({"n": None, "summary": text, "kicker": "x"})
             if f["where"] == "summary"]
            if "terminal_period" in kinds else _mechanics(text, None, "", summary=False))
        before = text
        for f in found:
            if not _applies(f, text, kinds):
                continue
            was = text
            text = (text.rstrip()[:-1] if f["kind"] == "terminal_period"
                    else _replace(text, f["old"], f["new"]))
            if text != was and f["kind"] not in done:
                done.append(f["kind"])
        if text == before:
            break
    return text, done


def _fix_title(text: str) -> tuple[str, list[str]]:
    text, done = _fix_text(text, _SAFE)
    if re.search(r"[.!:;,]$", text) and not text.endswith("..."):
        text, done = text[:-1], [*done, "headline_punctuation"]
    return text, done


def _fix_source(text: str, table: dict[str, str]) -> tuple[str, list[str]]:
    text, done = _fix_text(text, _SAFE)
    if text != text.strip():
        text, done = text.strip(), [*done, "label_format"]
    if text in table:
        text, done = table[text], [*done, "label_table"]
    return text, done


def autofix(issue: dict, urls: dict[int, str]) -> tuple[dict, dict[int, str], list[dict]]:
    """(fixed copy of the issue, fixed urls, fixes). Each fix is one changed field:
    {id (None for a title or subtitle), where, kind, old, new}. Benched stories are fixed too."""
    issue, table, fixes = copy.deepcopy(issue), label_table(), []

    def log(rid, where, old, new, kinds):
        fixes.append({"id": rid, "where": where, "kind": ", ".join(kinds), "old": old, "new": new})

    def fix(d, key, rid, where, fn, *args):
        old = d.get(key) or ""
        new, kinds = fn(old, *args)
        if new != old:
            d[key] = new
            log(rid, where, old, new, kinds)

    def fix_list(d, key, rid, where, fn, *args):
        for i, old in enumerate(d.get(key) or []):
            new, kinds = fn(old, *args)
            if new != old:
                d[key][i] = new
                log(rid, where, old, new, kinds)

    fix(issue, "subtitle", None, "subtitle", _fix_text, _SAFE)
    fix_list(issue, "subtitle_alts", None, "alt subtitle", _fix_text, _SAFE)
    for c in issue["clusters"]:
        fix(c, "title", None, "title", _fix_title)
        fix_list(c, "title_alts", None, "alt title", _fix_title)
    for it in [*(it for c in issue["clusters"] for it in c["items"]), *(issue.get("benched") or [])]:
        rid = int(it["id"])
        fix(it, "kicker", rid, "kicker", _fix_text, _SAFE)
        fix(it, "summary", rid, "summary", _fix_text, _SUMMARY)
        fix(it, "source", rid, "source", _fix_source, table)
        fix_list(it, "alt_kickers", rid, "alt kicker", _fix_text, _SAFE)
    urls = dict(urls)
    for rid, url in urls.items():
        clean = strip_tracking_params(url)
        if clean != url:
            urls[rid] = clean
            log(rid, "link", url, clean, ["tracking_params"])
    return issue, urls, fixes


# ── what is left ─────────────────────────────────────────────────────────────

def issue_to_dump(issue: dict, urls: dict[int, str]) -> dict:
    """The issue in the block structure /check dumps from beehiiv (no images)."""
    blocks: list[dict] = []
    for i, c in enumerate(issue["clusters"]):
        if i:
            blocks.append({"type": "horizontalRule"})
        blocks.append({"type": "heading", "text": (c.get("title") or "").strip()})
        for it in c["items"]:
            text = link_text(it)
            blocks.append({"type": "paragraph", "text": f"{text} - {it['source']}", "runs": [
                {"text": text, "href": urls.get(int(it["id"])) or "#"}, {"text": " - "},
                {"text": it["source"], "italic": True}]})
    blocks += [{"type": "horizontalRule"}, {"type": "paragraph", "text": FOOTER}]
    sub = issue.get("subtitle") or ""
    return {"post": {"subtitle": sub, "preview": sub}, "blocks": blocks}


def leftovers(issue: dict, urls: dict[int, str]) -> list[dict]:
    """Findings `autofix` doesn't settle, on the stories in the clusters (not benched ones).

    {id | None, section (index) | None, where, kind, key, text}; `key` identifies the finding
    within its story, so a dismissed one stays dismissed until its text changes."""
    items = [it for c in issue["clusters"] for it in c["items"]]
    name = {str(n): it["kicker"].strip() or " ".join(it["summary"].split()[:5]) + "…"
            for n, it in enumerate(items, 1)}
    out = []
    for f in lint(issue_to_dump(issue, urls), db_path=None)["findings"]:
        if f["kind"] in _LAYOUT:
            continue
        where = f["where"] or ""
        section = int(where[1:]) - 1 if re.fullmatch(r"S\d+", where) else None
        rid = int(items[f["item"] - 1]["id"]) if f["item"] and section is None else None
        where = "title" if section is not None else where.removeprefix("post.")
        text = re.sub(r"#(\d+)", lambda m: f"“{name.get(m.group(1), m.group(0))}”", f["explain"])
        new = f["new"] or f["suggest"]
        if f["old"] and f["old"] not in text and len(f["old"]) <= 60:
            text += f": “{f['old']}”" + (f" → “{new}”" if new else "")
        key = "|".join((where, f["kind"], f["old"] or re.sub(r"#\d+", "", f["explain"])))
        out.append({"id": rid, "section": section, "where": where, "kind": f["kind"], "key": key,
                    "text": text})
    return out


# ── the issue agent's flags ──────────────────────────────────────────────────

_DUP = re.compile(r'duplicate of\s+"(.+?)"(?=$|[\s;,.(])', re.I)
_CUT = re.compile(r"\W*(?:weak|§\s?5|vendor pr|small round|trade|supply chain|paper|regional|"
                  r"lab product|sponsored|off[- ]topic|already run|duplicate / already|"
                  r"cut candidate)\b", re.I)
_CHECK = re.compile(r"\b(?:verify|confirm|check|ambiguous|unclear|no content|headline only|"
                    r"source label|misattribut\w*|typo|wrong)\b", re.I)


def _clauses(flag: str | None) -> list[tuple[str, str]]:
    """[(duplicate | cut | problem, text)] for each `;`-separated part (outside quotes)."""
    out = []
    for i, part in enumerate(re.split(r';\s*(?=(?:[^"]*"[^"]*")*[^"]*$)', (flag or "").strip())):
        if not part.strip():
            continue
        if _DUP.search(part):
            kind = "duplicate"
        elif _CUT.match(part) or (i and not _CHECK.search(part)):
            kind = "cut"  # a later part with nothing to check just continues the reason
        else:
            kind = "problem"
        out.append((kind, part.strip()))
    return out


def split_flag(flag: str | None) -> tuple[str | None, str | None]:
    """(kind, the other story's kicker when it's a duplicate)."""
    parts = _clauses(flag)
    for kind, text in parts:
        if kind == "duplicate":
            m = _DUP.search(text)
            return kind, m.group(1) if m else None
    kinds = {k for k, _ in parts}
    return ("problem" if "problem" in kinds else "cut" if kinds else None), None


def live_flag(flag: str | None, partner_kept: bool | None) -> str | None:
    """What is still worth telling the editor about a KEPT story. Keeping it settled any cut
    suggestion; a duplicate stands unless the other story is out (None = can't tell: stands)."""
    keep = [text for kind, text in _clauses(flag)
            if kind == "problem" or (kind == "duplicate" and partner_kept is not False)]
    return "; ".join(keep) or None
