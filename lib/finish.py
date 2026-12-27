"""`edition --finish`: the picked issue → automatic fixes → markdown → published_at stamps.

Writes one folder per issue, out/editions/<stamp>/ (gc never touches out/):
  issue.md          exactly what goes to beehiiv (out/latest-edition.md links to it)
  round1.json       every story in the pool: rating, MMR pick, picked in round 1
  issue-edit.json   the issue as the agents left it, with the stories they left out
  issue-final.json  the issue as the editor left it in round 2
  fixes.json        every automatic fix (before round 2 and here) and the unresolved flags
`edition --sync-sent` adds sent.json, the issue as beehiiv sent it.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from lib.edition import issue_folder, render_edition_md, stamp_edition
from lib.edition_images import DEFAULT_IMAGE_DIR, fetch_item_images
from lib.issue_lint import autofix
from lib.review_server import SavedChoices
from lib.round1 import mmr_baseline
from lib.round2 import (FINAL_FILE, WORK_FILE, digest, edited_urls, final_issue, load_issue,
                        new_doc, open_flags, urls_by_id)
from lib.state import NewsletterAgentState


def round1_record(state: NewsletterAgentState, run_dir: Path) -> list[dict]:
    kept = set(mmr_baseline(state, run_dir))
    picked = {int(r["pa_id"]) for r in state.newsletter_section_data if r.get("pa_id") is not None}
    return [{"id": h.get("pa_id"), "headline": h.get("short_summary") or h.get("title"),
             "url": h.get("final_url") or h.get("url"), "source": h.get("site_name"),
             "section": h.get("cluster_name") or "Other", "rating": h.get("rating"),
             "by_hand": bool(h.get("pinned")), "mmr": i in kept, "picked": h.get("pa_id") in picked}
            for i, h in enumerate(state.headline_data)]


def _picked_issue(state: NewsletterAgentState, run_dir: Path, urls: dict[int, str],
                  raw: dict, as_edited: bool) -> tuple[dict, list[dict]]:
    """(final issue, fixes made before round 2)."""
    if as_edited:
        doc = new_doc(raw, state, run_dir, urls)
        return final_issue(doc), doc["fixes"]
    final = SavedChoices(run_dir / FINAL_FILE).load()
    work = SavedChoices(run_dir / WORK_FILE).load()
    if not final or work.get("base") != digest(raw):
        raise ValueError("round 2 isn't done for this issue edit: run --round2 first, "
                         "or pass --as-edited to use the issue as the agents left it")
    return final, work.get("fixes") or []


def _store_links(db_path: str, links: dict[int, str]) -> None:
    """Links edited in round 2 → published_articles, so `--sync-sent` (which matches by URL) and
    cross-day dedup know each story by the link it ran with. All or none."""
    with sqlite3.connect(db_path) as conn:
        for rid, url in links.items():
            try:
                conn.execute("UPDATE published_articles SET url = ? WHERE id = ?", (url, rid))
            except sqlite3.IntegrityError:
                raise ValueError(f"story {rid}'s new link now belongs to another story: {url}. "
                                 "Change it in --round2, press Done, and run --finish again") from None


def _point_latest(out_dir: Path, path: Path) -> None:
    latest = out_dir / "latest-edition.md"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(os.path.relpath(path, out_dir))


def finish_issue(state: NewsletterAgentState, run_dir: Path, db_path: str, out_dir: Path,
                 window_start_iso: str, now: datetime, images: bool = True,
                 image_dir: Path = DEFAULT_IMAGE_DIR, as_edited: bool = False) -> dict:
    """Write the issue folder, then stamp the final list. ValueError if there's nothing to finish.

    Returns {path, issue, missing_images (None when not fetched), flags, title_flags,
    subtitle_flags, fixes (count, this issue's stories only), stamped, notes, warnings}."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    raw, warnings = load_issue(run_dir)
    pool = [int(h["pa_id"]) for h in state.headline_data if h.get("pa_id") is not None]
    urls = urls_by_id(db_path, pool)
    final, before = _picked_issue(state, run_dir, urls, raw, as_edited)
    kept = [int(it["id"]) for c in final["clusters"] for it in c["items"]]
    urls = urls_by_id(db_path, kept)
    if gone := [i for i in kept if not urls.get(i)]:
        raise ValueError(f"no URL in published_articles for stories {gone} (deleted since round 1?)")
    links = {i: u for i, u in edited_urls([it for c in final["clusters"] for it in c["items"]]).items()
             if u != urls[i]}
    _store_links(db_path, links)
    urls.update(links)
    flags = open_flags(final, urls)
    issue, urls, fixes = autofix(final, urls)
    titles = [{"title": issue["clusters"][n]["title"], "text": t}
              for n, texts in sorted(flags["titles"].items()) for t in texts]

    folder = issue_folder(out_dir, now)
    folder.mkdir(parents=True, exist_ok=True)
    rel, missing = None, None
    if images:
        got = fetch_item_images(urls, cache_dir=image_dir)
        rel = {i: os.path.relpath(p, folder) for i, (p, _) in got.items() if p}
        missing = {i: reason for i, (p, reason) in got.items() if not p}
    path = folder / "issue.md"
    path.write_text(render_edition_md(
        issue, urls, now.strftime("AI Reading for %A %B %-d"), images=rel,
        checks={i: [f["text"] for f in fl] for i, fl in flags["items"].items()}))
    for name, data in {
        "round1.json": round1_record(state, run_dir), "issue-edit.json": raw, "issue-final.json": final,
        "fixes.json": {"before_round2": before, "at_finish": fixes, "unresolved": {
            "stories": [{"id": i, **f} for i, fl in flags["items"].items() for f in fl],
            "titles": titles, "subtitle": flags["subtitle"]}},
    }.items():
        (folder / name).write_text(json.dumps(data, ensure_ascii=False, indent=1))
    _point_latest(out_dir, path)
    stamped = stamp_edition(db_path, kept, window_start_iso, now.isoformat(timespec="seconds"),
                            pool_ids=pool)
    return {"path": path, "issue": issue, "missing_images": missing, "flags": flags["items"],
            "title_flags": titles, "subtitle_flags": flags["subtitle"],
            "fixes": sum(f["id"] is None or f["id"] in kept for f in [*before, *fixes]), "stamped": stamped,
            "notes": raw.get("notes") or [], "warnings": warnings}
