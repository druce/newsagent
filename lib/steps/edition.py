"""newsagent:edition — draft today's issue in house style from the curated picks.

Builds a synthetic `edition-<stamp>` session from the `published_articles` rows
with selected=1 since noon yesterday (the curate page's window), runs the real
`cluster` and `select` steps on it, then one draft agent per section and one
whole-issue agent (see skills/edition/SKILL.md):

    .venv/bin/python -m lib.steps.edition --sync-sent [--sent-dump PATH] [--yes]
    #   → first: published_at := what the recently SENT beehiiv issues carried
    .venv/bin/python -m lib.steps.edition --prepare [--kickers 3] [--since SID]
    #   → Session: <SID>; then cluster + select (--k 75 --no-record) on SID
    .venv/bin/python -m lib.steps.edition --review-cuts SID [--port 8768] [--no-open]
    #   → review page: editor checks/unchecks every story; Done applies + exits
    .venv/bin/python -m lib.steps.edition --prepare-drafts SID
    #   → dispatch one Opus agent per runs/<SID>/edition-draft-batches/batch-NNN
    .venv/bin/python -m lib.steps.edition --apply-drafts SID
    #   → writes the issue batch; dispatch one Opus agent on edition-issue-batches
    .venv/bin/python -m lib.steps.edition --apply-edit SID
    #   → out/edition-<stamp>.md + out/latest-edition.md, stamps published_at

The old merge-based path stays for one release behind --legacy-prepare,
--legacy-apply-merge, --legacy-prepare-sections, --legacy-apply-sections and
--legacy-apply-edit (behavior unchanged).
"""
from __future__ import annotations

import json
import os
import webbrowser
from datetime import datetime
from pathlib import Path

import click

from lib.cut_review import drafting_started, start_server
from lib.db import init_db
from lib.curate import selected_rows, window_start
from lib.edition import (
    EDIT_BATCHES,
    EDIT_RESULTS,
    MERGE_RESULTS,
    apply_edit,
    apply_merge,
    apply_sections,
    build_edit_batch,
    build_merge_batch,
    build_section_batches,
    merge_duplicates,
    recent_kickers,
    validate_issue,
)
from lib.edition_draft import (
    ISSUE_BATCHES,
    ISSUE_RESULTS,
    apply_drafts,
    build_draft_batches,
    build_issue_batch,
    validate_issue_loop,
)
from lib.edition_session import build_edition_session
from lib.prompts._edition_common import load_style_docs
from lib.sent_sync import sync_sent
from lib.state import NewsletterAgentState, StepStatus

_RUNS = Path("runs")
_OUT = Path("out")


def _kb(p: Path) -> str:
    return f"{p.stat().st_size / 1024:.0f}KB"


def _echo_sections(paths: list[Path]) -> None:
    for p in paths:
        meta = json.loads(p.read_text())
        md = p.with_suffix(".md")
        click.echo(f"  {p}  prompt {md} ({_kb(md)})  "
                   f"{len(meta['ids'])} items  {meta['cat']}")


def _echo_render(path: Path, result: dict, img_stats: dict | None) -> None:
    n = sum(len(c["items"]) for c in result["clusters"])
    flags = sum(1 for c in result["clusters"] for it in c["items"] if it.get("flag"))
    click.echo(f"Wrote {path} (and {_OUT / 'latest-edition.md'}): "
               f"{len(result['clusters'])} clusters, {n} items, {flags} flagged.")
    click.echo(f"Subtitle: {result['subtitle']}")
    if img_stats:
        click.echo(f"Images: {img_stats['with']}/{img_stats['total']} items "
                   f"(missing ones are marked `- No image: reason`)")


def _edition_meta(sid: str) -> dict:
    path = _RUNS / sid / "edition.json"
    if not path.exists():
        raise click.ClickException(f"no {path}; run edition --prepare first")
    return json.loads(path.read_text())


# ── pipeline-based modes ─────────────────────────────────────────────────────

def _prepare(db_path: str, now: datetime, since: str | None, kicker_count: int) -> None:
    init_db(db_path)  # text_path/manual migration may not have run since the upgrade
    since = since or window_start(now)
    try:
        sid, rows = build_edition_session(db_path, now, since)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    window_iso = datetime.strptime(since, "%Y-%m-%d-%H-%M-%S").isoformat(timespec="seconds")
    run_dir = _RUNS / sid
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "edition.json").write_text(json.dumps(
        {"kicker_count": kicker_count, "since": since, "window_start_iso": window_iso},
        indent=1))
    pinned = sum(1 for r in rows if r.get("manual"))
    texts = sum(1 for r in rows if r.get("text_path") and Path(r["text_path"]).is_file())
    click.echo(f"Session: {sid}  ({len(rows)} curated since {since}, {pinned} pinned, "
               f"{texts} with article text)")


def _require_select(sid: str, db_path: str) -> NewsletterAgentState:
    state = NewsletterAgentState(session_id=sid, db_path=db_path).load_latest_from_db()
    select = state.get_step("select") if state else None
    if state is None or select is None or select.status != StepStatus.COMPLETE:
        raise click.ClickException(
            f"select is not complete for {sid}: run "
            f"select --session {sid} --k 75 --no-record first")
    return state


def _prepare_drafts(sid: str, db_path: str) -> None:
    state = _require_select(sid, db_path)
    meta = _edition_meta(sid)
    paths = build_draft_batches(state, _RUNS / sid, int(meta["kicker_count"]),
                                load_style_docs())
    click.echo(f"Draft batches for {sid}: {len(paths)} sections, "
               f"{len(state.newsletter_section_data)} stories")
    _echo_sections(paths)


def _review_cuts(sid: str, db_path: str, port: int | None, open_browser: bool) -> None:
    """Serve the cut review page; block until the editor presses Done (or Ctrl-C)."""
    _require_select(sid, db_path)
    run_dir = _RUNS / sid
    if drafting_started(run_dir):
        raise click.ClickException(
            f"drafting already started for {sid}: re-run from select to change the "
            "story list")
    port = port if port is not None else int(os.environ.get("CUT_REVIEW_PORT",
                                                            str(_CUT_REVIEW_PORT)))
    try:
        server = start_server(sid, db_path, run_dir, port)
    except OSError as exc:
        raise click.ClickException(
            f"port {port} is in use ({exc.strerror}): an earlier --review-cuts may be "
            "still running — stop it, or pass --port")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    click.echo(f"Cut review: {url}  (press Done in the page)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.thread.join()
    except KeyboardInterrupt:
        pass
    summary = server.applied_summary
    if summary is None:
        click.echo("Cut review aborted; select's MMR list unchanged.")
        raise SystemExit(1)
    click.echo(summary["message"])
    for label, n in summary["sections"].items():
        click.echo(f"  {label}: {n}")


def _apply_drafts(sid: str, db_path: str, now: datetime) -> None:
    run_dir = _RUNS / sid
    sections, problems, warnings = apply_drafts(run_dir, db_path)
    for w in warnings:
        click.echo(f"  warning: {w}")
    if problems:
        click.echo("Draft results not ready — re-dispatch these batches:")
        for p in problems:
            click.echo(f"  - {p}")
        raise SystemExit(1)
    issue = build_issue_batch(run_dir, load_style_docs(), recent_kickers(_OUT, now))
    dups = json.loads((run_dir / "merge.json").read_text()).get("duplicates") or []
    n = sum(len(s["items"]) for s in sections)
    md = issue.with_suffix(".md")
    click.echo(f"Applied {len(sections)} sections ({n} items), "
               f"{len(dups)} possible duplicate pair(s).")
    for d in dups:
        click.echo(f"  duplicate? ids {d['ids']}: {d['reason']}")
    click.echo(f"Issue batch: {issue}  prompt {md} ({_kb(md)})")


def _apply_issue(sid: str, db_path: str, now: datetime, no_images: bool) -> None:
    run_dir = _RUNS / sid
    meta = _edition_meta(sid)
    result_path = run_dir / ISSUE_RESULTS / "batch-000.json"
    if not result_path.exists():
        raise click.ClickException(f"no issue result at {result_path}")
    batch = json.loads((run_dir / ISSUE_BATCHES / "batch-000.json").read_text())
    result = json.loads(result_path.read_text())
    errors, warnings = validate_issue_loop(result, batch)
    if errors:
        raise click.ClickException("issue result failed validation: " + "; ".join(errors))
    cut_path = run_dir / "final-cut.json"  # the editor's cut review, when one was applied
    if not cut_path.exists():
        cut_path = run_dir / "mmr-cut.json"
    cut = [r for r in (json.loads(cut_path.read_text()) if cut_path.exists() else [])
           if r.get("pa_id") is not None]
    state = NewsletterAgentState(session_id=sid, db_path=db_path).load_latest_from_db()
    pool_ids = [int(h["pa_id"]) for h in (state.headline_data if state else [])
                if h.get("pa_id") is not None]
    try:
        path, img_stats, stamped = apply_edit(
            run_dir, db_path, _OUT, now=now, images=not no_images,
            batches=ISSUE_BATCHES, results=ISSUE_RESULTS,
            window_start_iso=meta["window_start_iso"], cut=cut, merge_notes=True,
            pool_ids=pool_ids)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    _echo_render(path, result, img_stats)
    stamped = stamped or {"stamped": 0, "released": 0, "embedded": 0}
    click.echo(f"Published: stamped {stamped['stamped']}, released {stamped['released']}, "
               f"embedded {stamped['embedded']}.")
    if any("by" in r for r in cut):
        n_ed = sum(1 for r in cut if r.get("by") == "editor")
        click.echo(f"Cut: {len(cut)} (MMR {len(cut) - n_ed}, editor {n_ed})")
    else:
        click.echo(f"Cut by MMR: {len(cut)}")
    _, dupe_notes = merge_duplicates(run_dir, result)
    for note in (result.get("notes") or []) + dupe_notes:
        click.echo(f"  note: {note}")
    for w in warnings:
        click.echo(f"  warning: {w}")


def _newest_sent_dump() -> Path:
    found = sorted((Path.home() / "Downloads").glob("beehiiv-sent-*.json"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise click.ClickException("no ~/Downloads/beehiiv-sent-*.json; dump the sent issues first "
                                   "(skills/edition/SKILL.md step 0) or pass --sent-dump")
    return found[-1]


def _sync_sent(db_path: str, dump_path: Path | None, write: bool) -> None:
    dump_path = dump_path or _newest_sent_dump()
    res = sync_sent(db_path, json.loads(dump_path.read_text()), write=write)
    click.echo(f"sent dump: {dump_path}")
    verb = "" if write else "would be "
    for p in res["posts"]:
        ed = f"edition {p['edition']}" if p["edition"] else "no matching edition (send time used)"
        click.echo(f"{p['title']} (sent {p['sent_at']}, {p['links']} links): {ed}; "
                   f"{verb}cleared {p['cleared']}, {verb}stamped {p['stamped']}, {verb}added {p['inserted']}, "
                   f"{verb}set {p['headlines']} headlines")
        for u in p["inserted_urls"]:
            click.echo(f"  added (not in published_articles): {u}")
    if not res["posts"]:
        click.echo("no sent posts in the dump")
    if not write:
        click.echo("Dry run — pass --yes to write.")


# ── legacy merge-based modes (behavior unchanged; removed after the new path's
#    first good run) ──────────────────────────────────────────────────────────

def _legacy_prepare(db_path: str, now: datetime, since: str | None, kicker_count: int,
                    merge: bool) -> None:
    since = since or window_start(now)
    rows = selected_rows(db_path, since)
    if not rows:
        raise click.ClickException(f"no selected articles since {since}")
    run = f"edition-{now:%Y-%m-%d-%H-%M-%S}"
    if merge:
        cats = len({r.get("cat") or "Other" for r in rows})
        p = build_merge_batch(rows, _RUNS / run, kicker_count)
        md = p.with_suffix(".md")
        click.echo(f"Run: {run}  ({len(rows)} selected since {since}, "
                   f"{cats} categories, {kicker_count} alt kickers each)")
        click.echo(f"Merge batch: {p}  prompt {md} ({_kb(md)})")
        return
    paths = build_section_batches(rows, _RUNS / run, kicker_count, load_style_docs())
    click.echo(f"Run: {run}  ({len(rows)} selected since {since}, "
               f"{len(paths)} sections, {kicker_count} alt kickers each)")
    _echo_sections(paths)


def _legacy_apply_merge(run: str) -> None:
    run_dir = _RUNS / run
    if not (run_dir / MERGE_RESULTS / "batch-000.json").exists():
        raise click.ClickException(
            f"no merge result at {run_dir / MERGE_RESULTS / 'batch-000.json'}")
    try:
        paths = apply_merge(run_dir, load_style_docs())
    except ValueError as exc:
        raise click.ClickException(str(exc))
    merge = json.loads((run_dir / "merge.json").read_text())
    rows = json.loads((run_dir / "rows.json").read_text())
    cats = len({r.get("cat") or "Other" for r in rows})
    dupes = merge.get("duplicates") or []
    click.echo(f"Merged {len(rows)} stories: {cats} categories → {len(paths)} sections, "
               f"{len(dupes)} possible duplicate group(s).")
    _echo_sections(paths)
    for d in dupes:
        click.echo(f"  duplicate? ids {d['ids']}: {d['reason']}")
    for note in merge.get("notes") or []:
        click.echo(f"  note: {note}")


def _legacy_apply_sections(run: str, now: datetime) -> None:
    run_dir = _RUNS / run
    sections, problems = apply_sections(run_dir)
    if problems:
        click.echo("Section results not ready — re-dispatch these batches:")
        for p in problems:
            click.echo(f"  - {p}")
        raise SystemExit(1)
    edit = build_edit_batch(run_dir, load_style_docs(), recent_kickers(_OUT, now))
    n = sum(len(s["items"]) for s in sections)
    md = edit.with_suffix(".md")
    click.echo(f"Applied {len(sections)} sections ({n} items).")
    click.echo(f"Final-edit batch: {edit}  prompt {md} ({_kb(md)})")


def _legacy_apply_edit(run: str, db_path: str, now: datetime, no_images: bool) -> None:
    run_dir = _RUNS / run
    result_path = run_dir / EDIT_RESULTS / "batch-000.json"
    if not result_path.exists():
        raise click.ClickException(f"no final-edit result at {result_path}")
    batch = json.loads((run_dir / EDIT_BATCHES / "batch-000.json").read_text())
    result = json.loads(result_path.read_text())
    _, warnings = validate_issue(result, batch)
    try:
        path, img_stats, _ = apply_edit(run_dir, db_path, _OUT, now=now,
                                        images=not no_images)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    _echo_render(path, result, img_stats)
    _, dupe_notes = merge_duplicates(run_dir, result)
    for note in (result.get("notes") or []) + dupe_notes:
        click.echo(f"  note: {note}")
    for w in warnings:
        click.echo(f"  warning: {w}")


_CUT_REVIEW_PORT = 8768

_MODES = ("--sync-sent, --prepare, --review-cuts, --prepare-drafts, --apply-drafts, --apply-edit "
          "(or a --legacy-* mode)")


@click.command()
@click.option("--sync-sent", "sync_sent_flag", is_flag=True,
              help="Reconcile published_at with the recently sent beehiiv issues (dry run unless --yes).")
@click.option("--sent-dump", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="With --sync-sent: the dump (default newest ~/Downloads/beehiiv-sent-*.json).")
@click.option("--prepare", is_flag=True,
              help="Build the edition session from the curated picks; prints Session: SID.")
@click.option("--review-cuts", "review_cuts_sid", default=None, metavar="SID",
              help="After select: page to check/uncheck every story; blocks until Done.")
@click.option("--port", default=None, type=int,
              help="With --review-cuts: port (default $CUT_REVIEW_PORT or 8768).")
@click.option("--no-open", is_flag=True,
              help="With --review-cuts: don't open the browser.")
@click.option("--prepare-drafts", "prepare_drafts_sid", default=None, metavar="SID",
              help="After select: write one draft-loop batch per section.")
@click.option("--apply-drafts", "apply_drafts_sid", default=None, metavar="SID",
              help="Validate the draft results and write the whole-issue batch.")
@click.option("--apply-edit", "apply_edit_sid", default=None, metavar="SID",
              help="Validate the issue result, render out/edition-<stamp>.md, stamp "
                   "published_at.")
@click.option("--yes", is_flag=True, help="With --sync-sent: write the changes.")
@click.option("--legacy-prepare", is_flag=True,
              help="Old path: write the category-merge batch.")
@click.option("--legacy-apply-merge", "legacy_apply_merge_run", default=None, metavar="RUN",
              help="Old path: validate the merge result and write the section batches.")
@click.option("--legacy-prepare-sections", is_flag=True,
              help="Old path: skip the merge, one section batch per session category.")
@click.option("--legacy-apply-sections", "legacy_apply_sections_run", default=None,
              metavar="RUN", help="Old path: validate sections, write the final-edit batch.")
@click.option("--legacy-apply-edit", "legacy_apply_edit_run", default=None, metavar="RUN",
              help="Old path: validate the final edit and render the md.")
@click.option("--kickers", "kicker_count", default=3, show_default=True, type=int,
              help="Alternative kickers (and section title alts) per item.")
@click.option("--since", default=None,
              help="Earliest session id (default: noon yesterday).")
@click.option("--no-images", is_flag=True,
              help="With --apply-edit: skip fetching a candidate image per item.")
@click.option("--db", "db_path", default="newsletter_agent.db", show_default=True)
def cli(sync_sent_flag: bool, sent_dump: Path | None, prepare: bool, review_cuts_sid: str | None, port: int | None, no_open: bool,
        prepare_drafts_sid: str | None, apply_drafts_sid: str | None,
        apply_edit_sid: str | None, yes: bool,
        legacy_prepare: bool, legacy_apply_merge_run: str | None,
        legacy_prepare_sections: bool, legacy_apply_sections_run: str | None,
        legacy_apply_edit_run: str | None, kicker_count: int, since: str | None,
        no_images: bool, db_path: str) -> None:
    """Draft the issue from published_articles picks (see skills/edition/SKILL.md)."""
    modes = [sync_sent_flag, prepare, bool(review_cuts_sid), bool(prepare_drafts_sid), bool(apply_drafts_sid),
             bool(apply_edit_sid), legacy_prepare,
             bool(legacy_apply_merge_run), legacy_prepare_sections,
             bool(legacy_apply_sections_run), bool(legacy_apply_edit_run)]
    if sum(modes) != 1:
        raise click.UsageError(f"pass exactly one of {_MODES}")
    if kicker_count < 1:
        raise click.UsageError("--kickers must be >= 1")
    now = datetime.now()

    if sync_sent_flag:
        _sync_sent(db_path, sent_dump, yes)
    elif prepare:
        _prepare(db_path, now, since, kicker_count)
    elif review_cuts_sid:
        _review_cuts(review_cuts_sid, db_path, port, not no_open)
    elif prepare_drafts_sid:
        _prepare_drafts(prepare_drafts_sid, db_path)
    elif apply_drafts_sid:
        _apply_drafts(apply_drafts_sid, db_path, now)
    elif apply_edit_sid:
        _apply_issue(apply_edit_sid, db_path, now, no_images)
    elif legacy_prepare or legacy_prepare_sections:
        _legacy_prepare(db_path, now, since, kicker_count, merge=legacy_prepare)
    elif legacy_apply_merge_run:
        _legacy_apply_merge(legacy_apply_merge_run)
    elif legacy_apply_sections_run:
        _legacy_apply_sections(legacy_apply_sections_run, now)
    else:
        assert legacy_apply_edit_run is not None
        _legacy_apply_edit(legacy_apply_edit_run, db_path, now, no_images)


if __name__ == "__main__":
    cli()
