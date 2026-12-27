"""newsagent:edition draft step — one batch per section from the select output.

select (on the synthetic edition session) leaves `newsletter_section_data`; each
cat becomes one batch that an Opus agent works through: write → critique →
improve (max_edits=2, stop at accept or score >= 8.0), then writes one
EditionDraftResult. `apply_drafts` validates every result, writes sections.json,
and writes merge.json (cross-section duplicate shortlist by cosine similarity).
`build_issue_batch` then writes the single whole-issue batch: edit_edition →
critique_edition_issue → improve_edition_issue, same loop, one EditionIssueResult.

Reuses the batch plumbing and item checks from lib/edition.py (the kicker and
summary word limits are enforced there by `_check_items`).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import ValidationError

from lib.edition import (ISSUE_BATCHES, ISSUE_RESULTS, _check_items, _fresh_dir,
                         _write_batch, validate_issue)
from lib.embeddings import embed_texts
from lib.appconfig import load_app_config
from lib.prompts._edition_common import item_limit, item_limit_text
from lib.prompts._dispatch_schemas import EditionDraftResult, EditionIssueResult, EditionSection
from lib.prompts.critique_edition_issue import (
    CRITIQUE_EDITION_ISSUE,
    CritiqueEditionIssueInput,
)
from lib.prompts.critique_edition_issue import render_user_prompt as _render_critique_issue
from lib.prompts.critique_edition_section import (
    CRITIQUE_EDITION_SECTION,
    CritiqueEditionSectionInput,
)
from lib.prompts.critique_edition_section import render_user_prompt as _render_critique
from lib.prompts.edit_edition import EDIT_EDITION, EditEditionInput
from lib.prompts.edit_edition import render_user_prompt as _render_edit
from lib.prompts.improve_edition_issue import (
    IMPROVE_EDITION_ISSUE,
    ImproveEditionIssueInput,
)
from lib.prompts.improve_edition_issue import render_user_prompt as _render_improve_issue
from lib.prompts.improve_edition_section import (
    IMPROVE_EDITION_SECTION,
    ImproveEditionSectionInput,
)
from lib.prompts.improve_edition_section import render_user_prompt as _render_improve
from lib.prompts.write_edition_draft_section import (
    WRITE_EDITION_DRAFT_SECTION,
    WriteEditionDraftSectionInput,
)
from lib.prompts.write_edition_draft_section import render_user_prompt as _render_write
from lib.state import NewsletterAgentState

DRAFT_BATCHES = "edition-draft-batches"
DRAFT_RESULTS = "edition-draft-results"
DUP_THRESHOLD = 0.70
MAX_EDITS = 2
ACCEPT_THRESHOLD = 8.0
MAX_TITLE_WORDS = 6  # house-style §1: section headlines are 2–6 words

_SECTION_PLACEHOLDER = "<<SECTION_JSON>>"
_FEEDBACK_PLACEHOLDER = "<<FEEDBACK>>"
_ISSUE_PLACEHOLDER = "<<ISSUE_JSON>>"
# The docs go into the batch once (in WRITE USER); the templates point back to them.
_DOCS_POINTER = "(the same docs as under THE DOCS in === WRITE USER === above; not repeated here)"
_RECENT_POINTER = ("(the same list as under KICKERS USED IN THE LAST 30 DAYS in "
                   "=== WRITE USER === above; not repeated here)")

_LOOP_HEADER = """\
You are the drafter for ONE edition section (cat: {cat}). The user part has three
prompts (WRITE, CRITIQUE, IMPROVE), each with a system and user part. Run this loop
yourself:

1. Draft: follow `=== WRITE SYSTEM ===` and `=== WRITE USER ===` and produce the
   section JSON (schema below).
2. Critique: take `=== CRITIQUE SYSTEM ===` and `=== CRITIQUE USER TEMPLATE ===`,
   substitute your CURRENT draft JSON for `{sec}` in the template, and act as the
   critic. Reply with {{"score": 0-10, "feedback": "...", "accept": true|false}}.
   Record the score and feedback.
3. Stop if accept is true OR score >= accept_threshold={thr}. Otherwise improve:
   take `=== IMPROVE SYSTEM ===` and `=== IMPROVE USER TEMPLATE ===`, substitute your
   current draft JSON for `{sec}` and the critic's feedback for `{fb}`, and produce a
   revised section JSON. Then critique again (step 2).
4. At most max_edits={edits} improvements. After the last improvement, critique once
   more to get its score, then stop.

Write the FINAL result to the result file as JSON matching the output schema:
the section fields (cat, title, title_alts, items) plus `iterations` (number of
improvements made), `scores` (every critique score, in order), `feedbacks` (every
critique feedback, in order) and `accepted` (the last critique's accept, or true if
its score >= {thr}). Never emit links; items are keyed by `id`.

The house-style docs appear ONCE, under THE DOCS in `=== WRITE USER ===`; the critique and
improve templates point back to that block instead of repeating it. Apply those same
docs when critiquing and improving.

Output schema:
{schema}
"""


def _ordered_cats(data: list[dict[str, Any]]) -> list[str]:
    best: dict[str, float] = {}
    for r in data:
        cat = r.get("cat") or "Other"
        rating = float(r.get("rating") or 0.0)
        best[cat] = max(best.get(cat, float("-inf")), rating)
    return sorted(best, key=lambda c: (c == "Other", -best[c]))


def _clear_results(d: Path) -> None:
    """Drop stale batch-* results so a re-run's old output can't validate."""
    if d.exists():
        for p in d.glob("batch-*"):
            p.unlink()


def build_draft_batches(state: NewsletterAgentState, run_dir: Path,
                        kicker_count: int, docs: str) -> list[Path]:
    """One batch per cat (best rating first, Other last); returns batch-NNN.json paths."""
    data = state.newsletter_section_data
    d = _fresh_dir(Path(run_dir) / DRAFT_BATCHES)
    _clear_results(Path(run_dir) / DRAFT_RESULTS)
    schema = json.dumps(EditionDraftResult.model_json_schema(), indent=1)
    paths = []
    for idx, cat in enumerate(_ordered_cats(data)):
        members = sorted((r for r in data if (r.get("cat") or "Other") == cat),
                         key=lambda r: -float(r.get("rating") or 0.0))
        stories = [{"id": r["pa_id"], "title": r["headline"], "summary": r.get("summary"),
                    "short_summary": r.get("short_summary"), "source": r.get("site_name"),
                    "rating": r.get("rating")} for r in members]
        stories_json = json.dumps(stories, ensure_ascii=False, indent=1)
        write_user = _render_write(WriteEditionDraftSectionInput(
            cat=cat, stories=stories, kicker_count=kicker_count, docs=docs))
        critique_user = _render_critique(CritiqueEditionSectionInput(
            section_json=_SECTION_PLACEHOLDER, stories_json=stories_json,
            kicker_count=kicker_count, docs=_DOCS_POINTER))
        improve_user = _render_improve(ImproveEditionSectionInput(
            section_json=_SECTION_PLACEHOLDER, feedback=_FEEDBACK_PLACEHOLDER,
            stories_json=stories_json, kicker_count=kicker_count, docs=_DOCS_POINTER))
        header = _LOOP_HEADER.format(
            cat=cat, sec=_SECTION_PLACEHOLDER, fb=_FEEDBACK_PLACEHOLDER,
            thr=ACCEPT_THRESHOLD, edits=MAX_EDITS, schema=schema)
        body = "\n\n".join([
            "=== WRITE SYSTEM ===\n" + WRITE_EDITION_DRAFT_SECTION.system_prompt,
            "=== WRITE USER ===\n" + write_user,
            "=== CRITIQUE SYSTEM ===\n" + CRITIQUE_EDITION_SECTION.system_prompt,
            "=== CRITIQUE USER TEMPLATE ===\n" + critique_user,
            "=== IMPROVE SYSTEM ===\n" + IMPROVE_EDITION_SECTION.system_prompt,
            "=== IMPROVE USER TEMPLATE ===\n" + improve_user,
        ])
        meta = {
            "kind": "edition-draft", "cat": cat, "kicker_count": kicker_count,
            "ids": [s["id"] for s in stories],
            "max_edits": MAX_EDITS, "accept_threshold": ACCEPT_THRESHOLD,
            "output_schema": EditionDraftResult.model_json_schema(),
        }
        paths.append(_write_batch(d, idx, meta, header, body))
    return paths


def validate_draft(result: dict, batch: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) for one EditionDraftResult against its batch meta."""
    try:
        res = EditionDraftResult.model_validate(result)
    except ValidationError as exc:
        return [f"schema: {exc.errors()[:3]}"], []
    errors, warnings = _check_items(res.items, batch)
    n = int(batch.get("kicker_count", 0))
    if not res.title.strip():
        errors.append("empty title")
    if len(res.title_alts) != n:
        errors.append(f"title_alts has {len(res.title_alts)}, need {n}")
    words = len(res.title.split())
    if words > MAX_TITLE_WORDS:
        warnings.append(f"title over {MAX_TITLE_WORDS} words ({words})")
    if not res.accepted:
        warnings.append("critic never accepted the final draft")
    return errors, warnings


def duplicate_shortlist(rows: list[dict], threshold: float = DUP_THRESHOLD) -> list[dict]:
    """Pairs of rows whose title+short_summary embeddings have cosine >= threshold."""
    if len(rows) < 2:
        return []
    embs: list[Any] = [r.get("embedding") for r in rows]
    missing = [i for i, e in enumerate(embs) if not e]
    if missing:
        texts = [f'{rows[i].get("title") or ""}\n{rows[i].get("short_summary") or ""}'
                 for i in missing]
        for i, e in zip(missing, embed_texts(texts)):
            embs[i] = e
    m = np.asarray(embs, dtype=float)
    m = m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)
    sims = m @ m.T
    found = [(float(sims[i, j]), i, j)
             for i in range(len(rows)) for j in range(i + 1, len(rows))
             if sims[i, j] >= threshold]
    found.sort(key=lambda t: -t[0])
    return [{"ids": [rows[i]["id"], rows[j]["id"]],
             "reason": f"cosine {s:.2f}"}
            for s, i, j in found]


def _load_rows(db_path: str, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    with sqlite3.connect(db_path) as conn:
        found = {r[0]: r for r in conn.execute(
            "SELECT id, title, short_summary, embedding, cat, rating FROM published_articles "
            f"WHERE id IN ({','.join('?' for _ in ids)})", ids)}
    rows = []
    for i in ids:
        if i in found:
            _, title, short, emb, cat, rating = found[i]
            rows.append({"id": i, "title": title, "short_summary": short,
                         "embedding": json.loads(emb) if emb else None, "cat": cat,
                         "rating": rating})
    return rows


def hand_added_ids(db_path: str, ids: list[int]) -> list[int]:
    """Those of `ids` the editor added by hand; the issue edit never benches them."""
    with sqlite3.connect(db_path) as conn:
        return [r[0] for r in conn.execute(
            "SELECT id FROM published_articles WHERE manual = 1 "
            f"AND id IN ({','.join('?' for _ in ids)}) ORDER BY id", ids)]


def apply_drafts(run_dir: Path, db_path: str) -> tuple[list[dict], list[str], list[str]]:
    """Validate every draft result; on success write sections.json and merge.json.

    Returns (sections, problems, warnings); warnings are prefixed with the batch name."""
    run_dir = Path(run_dir)
    sections: list[dict] = []
    problems: list[str] = []
    warnings: list[str] = []
    for meta_path in sorted((run_dir / DRAFT_BATCHES).glob("batch-*.json")):
        batch = json.loads(meta_path.read_text())
        res_path = run_dir / DRAFT_RESULTS / meta_path.name
        if not res_path.exists():
            problems.append(f"{meta_path.stem}: no result ({batch['cat']})")
            continue
        try:
            result = json.loads(res_path.read_text())
        except json.JSONDecodeError as exc:
            problems.append(f"{meta_path.stem}: invalid JSON: {exc}")
            continue
        errors, warns = validate_draft(result, batch)
        warnings += [f"{meta_path.stem}: {w}" for w in warns]
        if errors:
            problems.append(f"{meta_path.stem}: " + "; ".join(errors))
            continue
        sections.append(EditionSection.model_validate(result).model_dump())
    if problems:
        return [], problems, warnings
    ids = [it["id"] for s in sections for it in s["items"]]
    rows = _load_rows(db_path, ids)
    facts = {r["id"]: r["short_summary"] or "" for r in rows}
    ratings = {r["id"]: r["rating"] for r in rows}
    for sec in sections:
        for it in sec["items"]:
            it["facts"] = facts.get(it["id"], "")
            it["rating"] = ratings.get(it["id"])  # a hint for which stories to bench
    (run_dir / "sections.json").write_text(json.dumps(sections, indent=1))
    dups = duplicate_shortlist(rows)
    (run_dir / "merge.json").write_text(json.dumps({"duplicates": dups}, indent=1))
    return sections, [], warnings


_ISSUE_LOOP_HEADER = """\
You are the managing editor doing the final edit of the WHOLE edition issue. The user
part has three prompts (WRITE, CRITIQUE, IMPROVE), each with a system and user part.
Run this loop yourself:

1. Edit: follow `=== WRITE SYSTEM ===` and `=== WRITE USER ===` (the final edit:
   issue order, trimming to ITEM LIMIT, copy edit, kickers, section titles, subtitle, flags for the possible
   duplicates, notes) and produce the issue JSON.
2. Critique: take `=== CRITIQUE SYSTEM ===` and `=== CRITIQUE USER TEMPLATE ===`,
   substitute your CURRENT issue JSON for `{iss}` in the template, and act as the
   critic. THE DRAFT in `=== WRITE USER ===` is the incoming draft the critic checks
   coverage and facts against. Reply with {{"score": 0-10, "feedback": "...",
   "accept": true|false}}. Record the score and feedback.
3. Stop if accept is true OR score >= accept_threshold={thr}. Otherwise improve:
   take `=== IMPROVE SYSTEM ===` and `=== IMPROVE USER TEMPLATE ===`, substitute your
   current issue JSON for `{iss}` and the critic's feedback for `{fb}`, and produce a
   revised issue JSON. Then critique again (step 2).
4. At most max_edits={edits} improvements. After the last improvement, critique once
   more to get its score, then stop.

The CRITIQUE and IMPROVE templates point back to THE DOCS and the recent-kickers
list in `=== WRITE USER ===` instead of repeating them; use those for every step.

Write the FINAL result to the result file as JSON matching the output schema: the
issue fields (subtitle, subtitle_alts, clusters, benched, notes) plus `iterations` (number of
improvements made), `scores` (every critique score, in order), `feedbacks` (every
critique feedback, in order) and `accepted` (the last critique's accept, or true if
its score >= {thr}). Every input item id appears exactly once, in a cluster or
in `benched` (only as many as ITEM LIMIT says); never merge items; never emit links; do not
include `facts` or `rating`.

Output schema:
{schema}
"""


def build_issue_batch(run_dir: Path, docs: str, recent: list[str],
                      section_order: list[str] | None = None,
                      max_items: int | None = None,
                      pinned_ids: list[int] | tuple[int, ...] = ()) -> Path:
    """The single whole-issue loop batch from sections.json + merge.json; returns its .json.

    `section_order` is the guideline section order (default: config.yaml section_seeds).
    The agent benches stories down to `max_items` (default: config.yaml curation.max_items),
    never one of `pinned_ids` (stories added by hand)."""
    run_dir = Path(run_dir)
    if section_order is None:
        section_order = list(load_app_config().section_seeds)
    if max_items is None:
        max_items = load_app_config().curation.max_items
    sections = json.loads((run_dir / "sections.json").read_text())
    merge_path = run_dir / "merge.json"
    duplicates = (json.loads(merge_path.read_text()).get("duplicates") or []
                  if merge_path.exists() else [])
    kicker_count = int(json.loads(
        (run_dir / DRAFT_BATCHES / "batch-000.json").read_text())["kicker_count"])
    ids = [it["id"] for sec in sections for it in sec["items"]]
    limit = item_limit_text(len(ids), item_limit(max_items, pinned_ids), pinned_ids)
    write_user = _render_edit(EditEditionInput(
        sections=sections, kicker_count=kicker_count, recent_kickers=recent,
        docs=docs, duplicates=duplicates, section_order=section_order,
        item_limit=limit))
    critique_user = _render_critique_issue(CritiqueEditionIssueInput(
        issue_json=_ISSUE_PLACEHOLDER, kicker_count=kicker_count,
        recent_kickers=[], recent_kickers_ref=_RECENT_POINTER, docs=_DOCS_POINTER,
        section_order=section_order, item_limit=limit))
    improve_user = _render_improve_issue(ImproveEditionIssueInput(
        issue_json=_ISSUE_PLACEHOLDER, feedback=_FEEDBACK_PLACEHOLDER,
        kicker_count=kicker_count, recent_kickers=[], recent_kickers_ref=_RECENT_POINTER,
        docs=_DOCS_POINTER, section_order=section_order, item_limit=limit))
    header = _ISSUE_LOOP_HEADER.format(
        iss=_ISSUE_PLACEHOLDER, fb=_FEEDBACK_PLACEHOLDER, thr=ACCEPT_THRESHOLD,
        edits=MAX_EDITS, schema=json.dumps(EditionIssueResult.model_json_schema(), indent=1))
    body = "\n\n".join([
        "=== WRITE SYSTEM ===\n" + EDIT_EDITION.system_prompt,
        "=== WRITE USER ===\n" + write_user,
        "=== CRITIQUE SYSTEM ===\n" + CRITIQUE_EDITION_ISSUE.system_prompt,
        "=== CRITIQUE USER TEMPLATE ===\n" + critique_user,
        "=== IMPROVE SYSTEM ===\n" + IMPROVE_EDITION_ISSUE.system_prompt,
        "=== IMPROVE USER TEMPLATE ===\n" + improve_user,
    ])
    meta = {
        "kind": "edition-issue-loop", "kicker_count": kicker_count,
        "ids": ids, "max_items": max_items, "pinned_ids": sorted(set(pinned_ids)),
        "max_edits": MAX_EDITS, "accept_threshold": ACCEPT_THRESHOLD,
        "output_schema": EditionIssueResult.model_json_schema(),
    }
    d = _fresh_dir(run_dir / ISSUE_BATCHES)
    _clear_results(run_dir / ISSUE_RESULTS)
    return _write_batch(d, 0, meta, header, body)


def validate_issue_loop(result: dict, batch: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) for the EditionIssueResult of the whole-issue loop batch."""
    try:
        res = EditionIssueResult.model_validate(result)
    except ValidationError as exc:
        return [f"schema: {exc.errors()[:3]}"], []
    errors, warnings = validate_issue(result, batch)
    if not res.accepted:
        warnings.append("critic never accepted the final issue")
    return errors, warnings
