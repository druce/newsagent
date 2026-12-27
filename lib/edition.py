"""newsagent:edition — house-style issue draft from the curated picks.

Shared batch files and validation, the final render (`apply_edit`) and the
`published_at` stamp. lib/edition_draft.py builds the section and whole-issue batches.

Each batch is two files: batch-NNN.md (the full rendered prompt, plain text with
real newlines so an agent can Read it in chunks) and batch-NNN.json (metadata:
ids, kicker_count — what tools/check_batch.py validates against).

The model never emits links: URLs are looked up from published_articles by id
and tracking-stripped here.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from lib.embeddings import embed_texts
from lib.edition_images import DEFAULT_IMAGE_DIR, fetch_item_images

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

def merge_duplicates(run_dir: Path, issue: dict) -> tuple[dict[int, list[str]], list[str]]:
    """The merge step's duplicate groups, phrased with the final kickers.

    Returns ({item id: ['"<other kicker>" (reason)', ...]}, [one note per group]).
    Empty when the run has no merge.json."""
    path = Path(run_dir) / "merge.json"
    if not path.exists():
        return {}, []
    kicker = {int(it["id"]): (it.get("kicker") or f"id {it['id']}")
              for c in issue["clusters"] for it in c["items"]}
    per_item: dict[int, list[str]] = {}
    notes: list[str] = []
    for d in json.loads(path.read_text()).get("duplicates") or []:
        ids = [int(i) for i in d["ids"] if int(i) in kicker]
        if len(ids) < 2:
            continue
        for i in ids:
            per_item.setdefault(i, []).extend(
                f'"{kicker[o]}" ({d["reason"]})' for o in ids if o != i)
        notes.append("possible duplicates: "
                     + " / ".join(f'"{kicker[i]}"' for i in ids) + f' ({d["reason"]})')
    return per_item, notes


def _urls_by_id(db_path: str, ids: list[int]) -> dict[int, str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, url FROM published_articles WHERE id IN "
            f"({','.join('?' for _ in ids)})", ids,
        ).fetchall()
    return {i: u for i, u in rows}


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


def apply_edit(run_dir: Path, db_path: str, out_dir: Path,
               now: datetime | None = None, images: bool = True,
               image_dir: Path = DEFAULT_IMAGE_DIR,
               batches: str = ISSUE_BATCHES, results: str = ISSUE_RESULTS,
               window_start_iso: str | None = None,
               merge_notes: bool = True,
               pool_ids: list[int] | None = None) -> tuple[Path, dict | None, dict | None]:
    """Validate the final edit, render markdown to out/edition-<stamp>.md.

    `batches`/`results` name the dirs to read. With `images`, fetches a candidate og:image for every item
    into `image_dir` and returns stats {"with", "total"}; image paths in the md are
    relative to out_dir. With `window_start_iso`, stamps/releases `published_at` via
    `stamp_edition` (releasing only `pool_ids`; None → no release) and returns its counts
    as the third element. `merge_notes=False` skips merge.json's possible-duplicate notes.
    """
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    now = now or datetime.now()
    batch = json.loads((run_dir / batches / "batch-000.json").read_text())
    result = json.loads((run_dir / results / "batch-000.json").read_text())
    errors, _ = validate_issue(result, batch)
    if errors:
        raise ValueError("final edit failed validation: " + "; ".join(errors))
    issue = EditionIssue.model_validate(result).model_dump()
    kept = [int(it["id"]) for c in issue["clusters"] for it in c["items"]]  # not the benched ones
    urls = _urls_by_id(db_path, kept)
    rel_images, stats = None, None
    if images:
        fetched = fetch_item_images(urls, cache_dir=image_dir)
        rel_images = {i: (os.path.relpath(p, out_dir) if p else None, reason)
                      for i, (p, reason) in fetched.items()}
        stats = {"with": sum(1 for p, _ in fetched.values() if p), "total": len(urls)}
    dupes = merge_duplicates(run_dir, issue)[0] if merge_notes else {}
    md = render_edition_md(issue, urls, now.strftime("AI Reading for %A %B %-d"),
                           images=rel_images, dupes=dupes)

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"edition-{now:%Y-%m-%d-%H%M%S}.md"
    path.write_text(md)
    latest = out_dir / "latest-edition.md"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    try:
        latest.symlink_to(path.name)
    except OSError:
        latest.write_text(md)
    stamped = None
    if window_start_iso is not None:
        stamped = stamp_edition(db_path, kept,
                                window_start_iso, now.isoformat(timespec="seconds"),
                                pool_ids=pool_ids)
    return path, stats, stamped


# ── rendering ────────────────────────────────────────────────────────────────

def _link_text(s: str) -> str:
    return s.replace("[", "\\[").replace("]", "\\]")


def _href(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _note(label: str, text: str) -> str:
    """One editor-note bullet, e.g. `- Alt kickers: a | b | c`. Visible in the md and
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
                      images: dict[int, tuple[str | None, str]] | None = None,
                      dupes: dict[int, list[str]] | None = None) -> str:
    """`images` maps item id → (path relative to the md file, "") or (None, reason).
    None (the default) emits no image lines at all. `dupes` maps item id → the
    merge step's possible-duplicate notes, one bullet each. Editor notes (alternatives,
    flags, missing images, merge notes) are `- Label: text` bullets, not comments."""
    out = [f"# {title}", issue["subtitle"].strip(),
           _note("Alt subtitles", " | ".join(issue["subtitle_alts"])),
           _note("Stories", str(sum(len(c["items"]) for c in issue["clusters"])))]
    for note in issue.get("notes") or []:
        out.append(_note("Note", note))
    blocks = []
    for cluster in issue["clusters"]:
        lines = []
        if (cluster.get("title") or "").strip():
            lines.append(f"## {cluster['title'].strip()}")
            lines.append(_note("Alt titles", " | ".join(cluster.get("title_alts") or [])))
            lines.append("")
        for it in cluster["items"]:
            url = strip_tracking_params(urls.get(int(it["id"])) or "#")
            if images is not None:
                img, reason = images.get(int(it["id"]), (None, "no og:image"))
                lines.append(f"![]({_href(img)})" if img
                             else _note("No image", reason))
            lines.append(_item_line(it, url))
            lines.append(_note("Alt kickers", " | ".join(it["alt_kickers"])))
            if it.get("flag"):
                lines.append(_note("Flag", it["flag"]))
            for d in (dupes or {}).get(int(it["id"]), []):
                lines.append(_note("Possible duplicate", d))
            lines.append("")
        blocks.append("\n".join(lines).rstrip("\n"))
    out.append("")
    out.append(f"\n\n{SEPARATOR}\n\n".join(blocks))
    out.append("")
    out.append(FOOTER)
    return "\n".join(out)


# ── recent kickers ───────────────────────────────────────────────────────────

_STAMP_RE = re.compile(r"edition-(\d{4}-\d{2}-\d{2})-\d{6}\.md$")
_KICKER_RE = re.compile(r"^\[([^\]]+?)(: |\? )")


def recent_kickers(out_dir: Path, now: datetime, days: int = 30) -> list[str]:
    """Kickers from out/edition-*.md files of the last `days` days, oldest first."""
    seen: list[str] = []
    for path in sorted(Path(out_dir).glob("edition-*.md")):
        m = _STAMP_RE.search(path.name)
        if not m or now - datetime.strptime(m.group(1), "%Y-%m-%d") > timedelta(days=days):
            continue
        for line in path.read_text().splitlines():
            km = _KICKER_RE.match(line)
            if km:
                k = km.group(1) + ("?" if km.group(2).startswith("?") else "")
                if k not in seen:
                    seen.append(k)
    return seen
