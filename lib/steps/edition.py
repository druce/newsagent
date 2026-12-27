"""newsagent:edition — draft today's issue in house style from stories the editor picks.

Builds a synthetic `edition-<stamp>` session from every rated `published_articles` row
since noon yesterday that no earlier edition ran, runs the real
`cluster` and `select` steps on it, then one draft agent per section and one
whole-issue agent (see skills/edition/SKILL.md):

    .venv/bin/python -m lib.steps.edition --sync-sent [--sent-dump PATH] [--yes]
    #   → first: published_at := what the recently SENT beehiiv issues carried
    .venv/bin/python -m lib.steps.edition --prepare [--kickers 3] [--since SID]
    #   → Session: <SID>; then cluster + select (--no-record) on SID
    .venv/bin/python -m lib.steps.edition --round1 SID [--port 8768] [--no-open]
    #   → round 1 page: the editor picks stories; Done applies + exits
    .venv/bin/python -m lib.steps.edition --prepare-drafts SID
    #   → dispatch one Opus agent per runs/<SID>/edition-draft-batches/batch-NNN
    .venv/bin/python -m lib.steps.edition --apply-drafts SID
    #   → writes the issue batch; dispatch one Opus agent on edition-issue-batches
    .venv/bin/python -m lib.steps.edition --apply-edit SID
    #   → out/edition-<stamp>.md + out/latest-edition.md, stamps published_at
"""
from __future__ import annotations

import json
import os
import webbrowser
from datetime import datetime
from pathlib import Path

import click

from lib.appconfig import load_app_config
from lib.curate import window_start
from lib.db import init_db
from lib.edition import (
    ISSUE_BATCHES,
    ISSUE_RESULTS,
    apply_edit,
    merge_duplicates,
    recent_kickers,
)
from lib.edition_draft import (
    apply_drafts,
    build_draft_batches,
    build_issue_batch,
    hand_added_ids,
    validate_issue_loop,
)
from lib.edition_session import build_edition_session
from lib.prompts._edition_common import load_style_docs
from lib.review_server import start_review_server
from lib.round1 import Round1App, drafting_started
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
    pinned = sum(1 for r in rows if r.get("manual") and r.get("selected"))
    texts = sum(1 for r in rows if r.get("text_path") and Path(r["text_path"]).is_file())
    click.echo(f"Session: {sid}  ({len(rows)} stories since {since}, {pinned} added by hand, "
               f"{texts} with article text)")


def _require_select(sid: str, db_path: str) -> NewsletterAgentState:
    state = NewsletterAgentState(session_id=sid, db_path=db_path).load_latest_from_db()
    select = state.get_step("select") if state else None
    if state is None or select is None or select.status != StepStatus.COMPLETE:
        raise click.ClickException(
            f"select is not complete for {sid}: run "
            f"select --session {sid} --no-record first")
    return state


def _prepare_drafts(sid: str, db_path: str) -> None:
    state = _require_select(sid, db_path)
    meta = _edition_meta(sid)
    paths = build_draft_batches(state, _RUNS / sid, int(meta["kicker_count"]),
                                load_style_docs())
    click.echo(f"Draft batches for {sid}: {len(paths)} sections, "
               f"{len(state.newsletter_section_data)} stories")
    _echo_sections(paths)


def _round1(sid: str, db_path: str, port: int | None, open_browser: bool) -> None:
    """Serve the round 1 page; block until the editor presses Done (or Ctrl-C)."""
    _require_select(sid, db_path)
    run_dir = _RUNS / sid
    if drafting_started(run_dir):
        raise click.ClickException(
            f"drafting already started for {sid}: re-run from select to change the "
            "story list")
    port = port if port is not None else int(os.environ.get("ROUND1_PORT", str(_ROUND1_PORT)))
    app = Round1App(sid, db_path, run_dir, load_app_config().curation.min_rating)
    try:
        server = start_review_server(app, port)
    except OSError as exc:
        raise click.ClickException(
            f"port {port} is in use ({exc.strerror}): an earlier --round1 may be "
            "still running — stop it, or pass --port")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    click.echo(f"Round 1: {url}  (press Done in the page)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.thread.join()
    except KeyboardInterrupt:
        pass
    summary = server.applied_summary
    if summary is None:
        click.echo("Round 1 stopped without Done; MMR list unchanged.")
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
    ids = [int(it["id"]) for s in sections for it in s["items"]]
    max_items = load_app_config().curation.max_items
    issue = build_issue_batch(run_dir, load_style_docs(), recent_kickers(_OUT, now),
                              max_items=max_items, pinned_ids=hand_added_ids(db_path, ids))
    dups = json.loads((run_dir / "merge.json").read_text()).get("duplicates") or []
    n = len(ids)
    md = issue.with_suffix(".md")
    click.echo(f"Applied {len(sections)} sections ({n} items), "
               f"{len(dups)} possible duplicate pair(s).")
    for d in dups:
        click.echo(f"  duplicate? ids {d['ids']}: {d['reason']}")
    if n > max_items:
        click.echo(f"Over the {max_items}-item limit: the issue edit benches the surplus.")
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
    cut_path = run_dir / "final-cut.json"  # the editor's round 1, when one was applied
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
            window_start_iso=meta["window_start_iso"], merge_notes=True,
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
    for b in result.get("benched") or []:
        click.echo(f"  benched: {b['kicker']}: {b['summary']} ({b['reason']})")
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


_ROUND1_PORT = 8768

_MODES = "--sync-sent, --prepare, --round1, --prepare-drafts, --apply-drafts, --apply-edit"


@click.command()
@click.option("--sync-sent", "sync_sent_flag", is_flag=True,
              help="Reconcile published_at with the recently sent beehiiv issues (dry run unless --yes).")
@click.option("--sent-dump", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="With --sync-sent: the dump (default newest ~/Downloads/beehiiv-sent-*.json).")
@click.option("--prepare", is_flag=True,
              help="Build the edition session from every rated story in the window; prints Session: SID.")
@click.option("--round1", "round1_sid", default=None, metavar="SID",
              help="After select: page to pick stories; blocks until Done.")
@click.option("--port", default=None, type=int,
              help="With --round1: port (default $ROUND1_PORT or 8768).")
@click.option("--no-open", is_flag=True,
              help="With --round1: don't open the browser.")
@click.option("--prepare-drafts", "prepare_drafts_sid", default=None, metavar="SID",
              help="After select: write one draft-loop batch per section.")
@click.option("--apply-drafts", "apply_drafts_sid", default=None, metavar="SID",
              help="Validate the draft results and write the whole-issue batch.")
@click.option("--apply-edit", "apply_edit_sid", default=None, metavar="SID",
              help="Validate the issue result, render out/edition-<stamp>.md, stamp "
                   "published_at.")
@click.option("--yes", is_flag=True, help="With --sync-sent: write the changes.")
@click.option("--kickers", "kicker_count", default=3, show_default=True, type=int,
              help="Alternative kickers (and section title alts) per item.")
@click.option("--since", default=None,
              help="Earliest session id (default: noon yesterday).")
@click.option("--no-images", is_flag=True,
              help="With --apply-edit: skip fetching a candidate image per item.")
@click.option("--db", "db_path", default="newsletter_agent.db", show_default=True)
def cli(sync_sent_flag: bool, sent_dump: Path | None, prepare: bool, round1_sid: str | None, port: int | None, no_open: bool,
        prepare_drafts_sid: str | None, apply_drafts_sid: str | None,
        apply_edit_sid: str | None, yes: bool,
        kicker_count: int, since: str | None,
        no_images: bool, db_path: str) -> None:
    """Draft the issue from published_articles picks (see skills/edition/SKILL.md)."""
    modes = [sync_sent_flag, prepare, bool(round1_sid), bool(prepare_drafts_sid), bool(apply_drafts_sid),
             bool(apply_edit_sid)]
    if sum(modes) != 1:
        raise click.UsageError(f"pass exactly one of {_MODES}")
    if kicker_count < 1:
        raise click.UsageError("--kickers must be >= 1")
    now = datetime.now()

    if sync_sent_flag:
        _sync_sent(db_path, sent_dump, yes)
    elif prepare:
        _prepare(db_path, now, since, kicker_count)
    elif round1_sid:
        _round1(round1_sid, db_path, port, not no_open)
    elif prepare_drafts_sid:
        _prepare_drafts(prepare_drafts_sid, db_path)
    elif apply_drafts_sid:
        _apply_drafts(apply_drafts_sid, db_path, now)
    else:
        assert apply_edit_sid is not None
        _apply_issue(apply_edit_sid, db_path, now, no_images)


if __name__ == "__main__":
    cli()
