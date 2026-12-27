"""newsagent:edition — house-style issue draft from the curated picks.

Shared batch files and validation, the markdown render and the `published_at` stamp.
lib/edition_draft.py builds the section and whole-issue batches; lib/finish.py puts the
finished issue together.

Each batch is two files: batch-NNN.md (the full rendered prompt, plain text with
real newlines so an agent can Read it in chunks) and batch-NNN.json (metadata:
ids, kicker_count — what tools/check_batch.py validates against).

The model never emits links: URLs are looked up from published_articles by id
and tracking-stripped here.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from lib.embeddings import embed_texts

from lib.prompts._dispatch_schemas import EditionIssue
from lib.prompts._edition_common import item_limit
from lib.utilities import strip_tracking_params

ISSUE_BATCHES = "edition-issue-batches"
ISSUE_RESULTS = "edition-issue-results"
SUBTITLE_ALTS = 5
MAX_KICKER_WORDS = 10  # gold-headlines: 1–7, up to 10 for a ventriloquism/deadpan line
# Item summary (the headline): house-style §2 says 15–25 words, hard cap 30.
# Over the cap fails check_batch so the agent rewrites it.
TARGET_SUMMARY_WORDS = 25
MAX_SUMMARY_WORDS = 30
FOOTER = "Follow the latest AI headlines via druce.ai on Bluesky"
SEPARATOR = "---"  # markdown horizontal rule (content break)


# ── batch files ──────────────────────────────────────────────────────────────

def _fresh_dir(d: Path) -> Path:
    if d.exists():
        for p in d.glob("batch-*"):
            p.unlink()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_batch(d: Path, idx: int, meta: dict, system: str, user: str) -> Path:
    stem = f"batch-{idx:03d}"
    md_path = d / f"{stem}.md"
    md_path.write_text(f"# SYSTEM\n\n{system}\n\n# USER\n\n{user}\n")
    path = d / f"{stem}.json"
    path.write_text(json.dumps({**meta, "batch_id": idx, "prompt_path": str(md_path)},
                               indent=1))
    return path


# ── validation (also used by tools/check_batch.py) ───────────────────────────

def _id_errors(got: list[int], batch: dict) -> list[str]:
    """Every batch id exactly once: missing / extra / duplicate."""
    errors: list[str] = []
    expected = [int(i) for i in batch.get("ids", [])]
    missing = sorted(set(expected) - set(got))
    extra = sorted(set(got) - set(expected))
    dups = sorted({i for i in got if got.count(i) > 1})
    if missing:
        errors.append(f"missing ids ({len(missing)}): {missing}")
    if extra:
        errors.append(f"extra ids ({len(extra)}): {extra}")
    if dups:
        errors.append(f"duplicate ids ({len(dups)}): {dups}")
    return errors


def _check_items(items: list, batch: dict) -> tuple[list[str], list[str]]:
    errors = _id_errors([it.id for it in items], batch)
    warnings: list[str] = []
    n = int(batch.get("kicker_count", 0))
    for it in items:
        if not it.kicker.strip():
            errors.append(f"id {it.id}: empty kicker (every item gets one)")
        if not it.summary.strip():
            errors.append(f"id {it.id}: empty summary")
        if len(it.alt_kickers) != n:
            errors.append(f"id {it.id}: alt_kickers has {len(it.alt_kickers)}, need {n}")
        sw = len(it.summary.split())
        if sw > MAX_SUMMARY_WORDS:
            errors.append(f"id {it.id}: summary over {MAX_SUMMARY_WORDS} words ({sw}); "
                          "cut a clause, not the specific")
        elif sw > TARGET_SUMMARY_WORDS:
            warnings.append(f"id {it.id}: summary over {TARGET_SUMMARY_WORDS} words ({sw})")
        words = len(it.kicker.split())
        if words > MAX_KICKER_WORDS:
            warnings.append(f"id {it.id}: kicker over {MAX_KICKER_WORDS} words ({words})")
    return errors, warnings


def _bench_errors(issue: EditionIssue, batch: dict) -> list[str]:
    """The item limit: bench exactly the surplus, never a hand-added story."""
    errors = [f"id {b.id}: benched without a reason" for b in issue.benched if not b.reason.strip()]
    if batch.get("max_items") is None:  # a batch written before the limit existed
        return errors + (["this batch takes no benched stories"] if issue.benched else [])
    pinned = {int(i) for i in batch.get("pinned_ids") or []}
    hand = sorted(b.id for b in issue.benched if b.id in pinned)
    if hand:
        errors.append(f"benched ids the editor added by hand: {hand}; bench others instead")
    limit = item_limit(batch["max_items"], pinned)
    kept, want = sum(len(c.items) for c in issue.clusters), min(limit, len(batch.get("ids", [])))
    if kept > limit:
        errors.append(f"{kept} items kept, over the limit of {limit}: bench {kept - limit} more")
    elif kept < want:
        errors.append(f"{kept} items kept; keep exactly {want}: return {want - kept} from benched")
    return errors


def validate_issue(result: dict, batch: dict) -> tuple[list[str], list[str]]:
    try:
        issue = EditionIssue.model_validate(result)
    except ValidationError as exc:
        return [f"schema: {exc.errors()[:3]}"], []
    errors, warnings = _check_items([*(it for c in issue.clusters for it in c.items), *issue.benched], batch)
    errors += _bench_errors(issue, batch)
    if not issue.subtitle.strip():
        errors.append("empty subtitle")
    if len(issue.subtitle_alts) != SUBTITLE_ALTS:
        errors.append(f"subtitle_alts has {len(issue.subtitle_alts)}, need {SUBTITLE_ALTS}")
    n = batch.get("kicker_count")
    for i, c in enumerate(issue.clusters):
        if not c.items:
            errors.append(f"cluster {i}: no items")
        if not c.title.strip():
            errors.append(f"cluster {i}: empty title")
        if n is not None and len(c.title_alts) != n:
            errors.append(f"cluster {i}: title_alts has {len(c.title_alts)}, need {n}")
    return errors, warnings


# ── apply ────────────────────────────────────────────────────────────────────

def embed_missing_published(conn: sqlite3.Connection, ids: list[int]) -> int:
    """Embed `title + "\n" + short_summary` for those `ids` whose embedding IS NULL
    (one embed_texts call), storing JSON text. Returns how many were embedded.
    Does not commit; the caller owns the transaction."""
    if not ids:
        return 0
    rows = conn.execute(
        f"SELECT id, title, short_summary FROM published_articles WHERE embedding IS NULL "
        f"AND id IN ({','.join('?' for _ in ids)})", list(ids)).fetchall()
    if not rows:
        return 0
    vectors = embed_texts([f"{t or ''}\n{s or ''}" for _, t, s in rows])
    for (rid, _, _), vec in zip(rows, vectors):
        conn.execute("UPDATE published_articles SET embedding=? WHERE id=?",
                     (json.dumps(list(vec)), rid))
    return len(rows)


def stamp_edition(db_path: str, issue_ids: list[int], window_start_iso: str,
                  now_iso: str, pool_ids: list[int] | None = None) -> dict:
    """The edition is the publication: stamp `published_at` on the issue's rows (and
    mark them selected: crossdedupe reads only selected rows, and round 1 can pick a story
    the pipeline did not), release
    rows an earlier edition run in this window stamped but this one dropped, and make
    sure stamped rows carry an embedding (crossdedupe skips rows without one).
    Release only touches POOL rows (`pool_ids`, this edition's own candidates) stamped
    at/after `window_start_iso`; with no pool nothing is released, so another edition's
    stamps are never wiped. One transaction."""
    ids = [int(i) for i in issue_ids]
    marks = ",".join("?" for _ in ids)
    with sqlite3.connect(db_path) as conn:
        stamped = conn.execute(
            f"UPDATE published_articles SET published_at=?, selected=1 WHERE id IN ({marks})",
            [now_iso, *ids]).rowcount if ids else 0
        pool = [int(i) for i in pool_ids or []]
        released = 0
        if pool:
            pmarks = ",".join("?" for _ in pool)
            released = conn.execute(
                "UPDATE published_articles SET published_at=NULL WHERE published_at >= ? "
                f"AND id IN ({pmarks})" + (f" AND id NOT IN ({marks})" if ids else ""),
                [window_start_iso, *pool, *ids]).rowcount
        embedded = embed_missing_published(conn, ids)
    return {"stamped": stamped, "released": released, "embedded": embedded}


# ── rendering ────────────────────────────────────────────────────────────────

EDITIONS = "editions"


def issue_folder(out_dir: Path, stamp: str | datetime) -> Path:
    """out/editions/<stamp>/ for an issue's published_at stamp (2026-12-26T09:00:00)."""
    when = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
    return Path(out_dir) / EDITIONS / f"{when:%Y-%m-%d-%H%M%S}"


def _link_text(s: str) -> str:
    return s.replace("[", "\\[").replace("]", "\\]")


def _href(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _note(label: str, text: str) -> str:
    """One editor-note bullet, e.g. `- Check: possible duplicate of "X"`. Visible in the md and
    imported into beehiiv as a bulleted list, so the editor reads them there and
    deletes them before sending."""
    return f"- {label}: " + " ".join(text.split())


def link_text(it: dict) -> str:
    """The item as printed: "Kicker: headline" ("Kicker? headline" for a question)."""
    kicker = it["kicker"].strip()
    summary = it["summary"].strip()
    if not summary.endswith("..."):
        summary = summary.rstrip(".")
    if not kicker:
        return summary
    if kicker.endswith("?"):
        return f"{kicker} {summary}"
    return f"{kicker.rstrip(':')}: {summary}"


def _item_line(it: dict, url: str) -> str:
    source = it["source"].strip().replace("_", "\\_")
    return f"[{_link_text(link_text(it))}]({_href(url)}) - _{source}_"


def render_edition_md(issue: dict, urls: dict[int, str], title: str,
                      images: dict[int, str] | None = None,
                      checks: dict[int, list[str]] | None = None) -> str:
    """`images` maps item id → image path relative to the md file; `checks` maps item id →
    unresolved flags, one `- Check: text` bullet each (the only editor notes in the md)."""
    out = [f"# {title}", issue["subtitle"].strip()]
    blocks = []
    for cluster in issue["clusters"]:
        lines = []
        if (cluster.get("title") or "").strip():
            lines += [f"## {cluster['title'].strip()}", ""]
        for it in cluster["items"]:
            rid = int(it["id"])
            if (images or {}).get(rid):
                lines.append(f"![]({_href(images[rid])})")
            lines.append(_item_line(it, strip_tracking_params(urls.get(rid) or "#")))
            lines += [_note("Check", text) for text in (checks or {}).get(rid, [])]
            lines.append("")
        blocks.append("\n".join(lines).rstrip("\n"))
    return "\n".join([*out, "", f"\n\n{SEPARATOR}\n\n".join(blocks), "", FOOTER])


# ── recent kickers ───────────────────────────────────────────────────────────

_STAMP_RE = re.compile(r"(?:^|edition-)(\d{4}-\d{2}-\d{2})-\d{6}$")
_KICKER_RE = re.compile(r"^\[([^\]]+?)(: |\? )")


def recent_kickers(out_dir: Path, now: datetime, days: int = 30) -> list[str]:
    """Kickers from the issues of the last `days` days, oldest first: out/editions/<stamp>/issue.md
    and, from before those folders existed, out/edition-<stamp>.md."""
    out_dir = Path(out_dir)
    issues = {p: _STAMP_RE.search(p.stem) for p in out_dir.glob("edition-*.md")}
    issues |= {p: _STAMP_RE.search(p.parent.name) for p in out_dir.glob("editions/*/issue.md")}
    seen: list[str] = []
    for path, m in sorted(issues.items(), key=lambda kv: kv[1].group(1) if kv[1] else ""):
        if not m or now - datetime.strptime(m.group(1), "%Y-%m-%d") > timedelta(days=days):
            continue
        for line in path.read_text().splitlines():
            km = _KICKER_RE.match(line)
            if km:
                k = km.group(1) + ("?" if km.group(2).startswith("?") else "")
                if k not in seen:
                    seen.append(k)
    return seen
