"""newsagent:edition — draft today's issue in house style from stories the editor picks.

Builds a synthetic `edition-<stamp>` session from every rated `published_articles` row
since noon yesterday that no earlier edition ran, runs the real
`cluster` and `select` steps on it, then one draft agent per section and one
whole-issue agent (see skills/edition/SKILL.md):

    .venv/bin/python -m lib.steps.edition --sync-status
    #   → SYNCED / NOT SYNCED: does the last issue still need --sync-sent?
    .venv/bin/python -m lib.steps.edition --sync-sent [--today] [--sent-dump PATH] [--yes]
    #   → published_at := what the recently SENT beehiiv issues carried; --today stops unless
    #     today's issue went out
    .venv/bin/python -m lib.steps.edition --prepare [--kickers 3] [--since SID]
    #   → Session: <SID>; then cluster + select (--no-record) on SID
    .venv/bin/python -m lib.steps.edition --round1 SID [--port 8768] [--no-open]
    #   → round 1 page: the editor picks stories; Done applies + exits
    .venv/bin/python -m lib.steps.edition --prepare-drafts SID
    #   → dispatch one Opus agent per runs/<SID>/edition-draft-batches/batch-NNN
    .venv/bin/python -m lib.steps.edition --apply-drafts SID
    #   → writes the issue batch; dispatch one Opus agent on edition-issue-batches
    .venv/bin/python -m lib.steps.edition --round2 SID [--port 8769] [--no-open]
    #   → round 2 page: final pick from the finished items; Done saves + exits
    .venv/bin/python -m lib.steps.edition --finish SID [--as-edited] [--no-images]
    #   → out/editions/<stamp>/ + out/latest-edition.md, stamps published_at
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
    recent_kickers,
)
from lib.edition_draft import (
    apply_drafts,
    build_draft_batches,
    build_issue_batch,
    hand_added_ids,
)
from lib.edition_session import build_edition_session
from lib.finish import finish_issue
from lib.prompts._edition_common import load_style_docs
from lib.review_server import ReviewApp, start_review_server
from lib.round1 import Round1App, drafting_started
from lib.round2 import Round2App
from lib.sent_sync import not_sent_reason, sync_sent, sync_status
from lib.state import NewsletterAgentState, StepStatus
from lib.steps.bsky_share_v2 import lock_holder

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


def _serve(app: ReviewApp, name: str, port: int | None, env: str, default: int,
           open_browser: bool) -> dict | None:
    """Serve a review page until Done; its result, or None when stopped without it."""
    port = port if port is not None else int(os.environ.get(env, str(default)))
    try:
        server = start_review_server(app, port)
    except OSError as exc:
        raise click.ClickException(
            f"port {port} is in use ({exc.strerror}): an earlier {name} page may be "
            "still running — stop it, or pass --port")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    click.echo(f"{name}: {url}  (press Done in the page)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.thread.join()
    except KeyboardInterrupt:
        pass
    return server.applied_summary


def _round1(sid: str, db_path: str, port: int | None, open_browser: bool) -> None:
    """Serve the round 1 page; block until the editor presses Done (or Ctrl-C)."""
    _require_select(sid, db_path)
    run_dir = _RUNS / sid
    if drafting_started(run_dir):
        raise click.ClickException(
            f"drafting already started for {sid}: re-run from select to change the "
            "story list")
    app = Round1App(sid, db_path, run_dir, load_app_config().curation.min_rating)
    summary = _serve(app, "Round 1", port, "ROUND1_PORT", _ROUND1_PORT, open_browser)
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


def _round2(sid: str, db_path: str, port: int | None, open_browser: bool) -> None:
    """Serve the round 2 page; block until the editor presses Done (or Ctrl-C)."""
    try:
        app = Round2App(sid, db_path, _RUNS / sid, load_app_config().curation.max_items)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    if app.restarted:
        click.echo("The issue edit changed since round 2 was last open: starting from the new one "
                   "(earlier choices are in round2-old.json).")
    for w in app.warnings:
        click.echo(f"  warning: {w}")
    summary = _serve(app, "Round 2", port, "ROUND2_PORT", _ROUND2_PORT, open_browser)
    if summary is None:
        click.echo("Round 2 stopped without Done; every change so far is saved.")
        raise SystemExit(1)
    click.echo(summary["message"])


def _finish(sid: str, db_path: str, now: datetime, no_images: bool, as_edited: bool) -> None:
    state = _require_select(sid, db_path)
    try:
        res = finish_issue(state, _RUNS / sid, db_path, _OUT, _edition_meta(sid)["window_start_iso"],
                           now, images=not no_images, as_edited=as_edited)
    except ValueError as exc:
        raise click.ClickException(str(exc))
    clusters = res["issue"]["clusters"]
    items = {int(it["id"]): it for c in clusters for it in c["items"]}
    name = lambda i: items[i]["kicker"] or items[i]["summary"]  # noqa: E731
    click.echo(f"Wrote {res['path']} (and {_OUT / 'latest-edition.md'}): "
               f"{len(clusters)} sections, {len(items)} stories.")
    click.echo(f"Subtitle: {res['issue']['subtitle']}")
    if res["missing_images"] is not None:
        click.echo(f"Images: {len(items) - len(res['missing_images'])}/{len(items)} stories")
        for i, reason in res["missing_images"].items():
            click.echo(f"  no image: {name(i)} ({reason})")
    st = res["stamped"]
    click.echo(f"Published: stamped {st['stamped']}, released {st['released']}, "
               f"embedded {st['embedded']}.")
    click.echo(f"Automatic fixes: {res['fixes']}. "
               f"Check notes: {sum(map(len, res['flags'].values()))}.")
    for i, flags in res["flags"].items():
        for f in flags:
            click.echo(f"  check: {name(i)}: {f['text']}")
    for t in res["title_flags"]:
        click.echo(f"  check title: {t['title']}: {t['text']}")
    for t in res["subtitle_flags"]:
        click.echo(f"  check subtitle: {t}")
    for note in res["notes"]:
        click.echo(f"  note: {note}")
    for w in res["warnings"]:
        click.echo(f"  warning: {w}")


def _newest_sent_dump() -> Path:
    found = sorted((Path.home() / "Downloads").glob("beehiiv-sent-*.json"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise click.ClickException("no ~/Downloads/beehiiv-sent-*.json; dump the sent issues first "
                                   "(skills/edition/SKILL.md step 0) or pass --sent-dump")
    return found[-1]


def _sync_status(db_path: str) -> None:
    st = sync_status(db_path, _OUT)
    if st["stamp"] is None:
        click.echo("SYNCED: no issue has been published yet.")
    elif st["synced"]:
        click.echo(f"SYNCED: the last issue ({st['stamp']}) matches what beehiiv sent.")
    else:
        click.echo(f"NOT SYNCED: the last issue ({st['stamp']}) hasn't been compared with what beehiiv sent.")


def _sync_sent(db_path: str, dump_path: Path | None, write: bool, today: bool, now: datetime) -> None:
    dump_path = dump_path or _newest_sent_dump()
    dump = json.loads(dump_path.read_text())
    if today and (why := not_sent_reason(db_path, dump, now)):
        raise click.ClickException(f"{why}. Nothing was synced. Run this again once today's issue is out.")
    res = sync_sent(db_path, dump, write=write, out_dir=_OUT)
    click.echo(f"sent dump: {dump_path}")
    verb = "" if write else "would be "
    for p in res["posts"]:
        ed = f"edition {p['edition']}" if p["edition"] else "no matching edition (send time used)"
        click.echo(f"{p['title']} (sent {p['sent_at']}, {p['links']} links): {ed}; "
                   f"{verb}cleared {p['cleared']}, {verb}stamped {p['stamped']}, {verb}added {p['inserted']}, "
                   f"{verb}set {p['headlines']} headlines")
        if p["record"]:
            click.echo(f"  saved as sent: {p['record']}")
        for u in p["inserted_urls"]:
            click.echo(f"  added (not in published_articles): {u}")
    if not res["posts"]:
        click.echo("no sent posts in the dump")
    if write and (pid := lock_holder(db_path)):
        click.echo(f"note: a poster is running (pid {pid}); it will post any newly synced stories.")
    if not write:
        click.echo("Dry run — pass --yes to write.")


_ROUND1_PORT = 8768
_ROUND2_PORT = 8769

_MODES = "--sync-status, --sync-sent, --prepare, --round1, --prepare-drafts, --apply-drafts, --round2, --finish"


@click.command()
@click.option("--sync-status", "sync_status_flag", is_flag=True,
              help="Say whether the last issue has been synced with what beehiiv sent.")
@click.option("--today", is_flag=True,
              help="With --sync-sent: stop, writing nothing, unless today's issue went out.")
@click.option("--sync-sent", "sync_sent_flag", is_flag=True,
              help="Reconcile published_at with the recently sent beehiiv issues (dry run unless --yes).")
@click.option("--sent-dump", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="With --sync-sent: the dump (default newest ~/Downloads/beehiiv-sent-*.json).")
@click.option("--prepare", is_flag=True,
              help="Build the edition session from every rated story in the window; prints Session: SID.")
@click.option("--round1", "round1_sid", default=None, metavar="SID",
              help="After select: page to pick stories; blocks until Done.")
@click.option("--port", default=None, type=int,
              help="With --round1/--round2: port (default $ROUND1_PORT or 8768, $ROUND2_PORT or 8769).")
@click.option("--no-open", is_flag=True,
              help="With --round1/--round2: don't open the browser.")
@click.option("--prepare-drafts", "prepare_drafts_sid", default=None, metavar="SID",
              help="After select: write one draft-loop batch per section.")
@click.option("--apply-drafts", "apply_drafts_sid", default=None, metavar="SID",
              help="Validate the draft results and write the whole-issue batch.")
@click.option("--round2", "round2_sid", default=None, metavar="SID",
              help="After the issue edit: page for the final pick; blocks until Done.")
@click.option("--finish", "finish_sid", default=None, metavar="SID",
              help="After round 2: automatic fixes, render out/editions/<stamp>/, stamp published_at.")
@click.option("--as-edited", is_flag=True,
              help="With --finish: skip round 2 and use the issue as the agents left it.")
@click.option("--yes", is_flag=True, help="With --sync-sent: write the changes.")
@click.option("--kickers", "kicker_count", default=3, show_default=True, type=int,
              help="Alternative kickers (and section title alts) per item.")
@click.option("--since", default=None,
              help="Earliest session id (default: noon yesterday).")
@click.option("--no-images", is_flag=True,
              help="With --finish: skip fetching a candidate image per item.")
@click.option("--db", "db_path", default="newsletter_agent.db", show_default=True)
def cli(sync_status_flag: bool, today: bool, sync_sent_flag: bool, sent_dump: Path | None, prepare: bool, round1_sid: str | None, port: int | None, no_open: bool,
        prepare_drafts_sid: str | None, apply_drafts_sid: str | None,
        round2_sid: str | None, finish_sid: str | None, as_edited: bool, yes: bool,
        kicker_count: int, since: str | None,
        no_images: bool, db_path: str) -> None:
    """Draft the issue from published_articles picks (see skills/edition/SKILL.md)."""
    modes = [sync_status_flag, sync_sent_flag, prepare, bool(round1_sid), bool(prepare_drafts_sid), bool(apply_drafts_sid),
             bool(round2_sid), bool(finish_sid)]
    if sum(modes) != 1:
        raise click.UsageError(f"pass exactly one of {_MODES}")
    if today and not sync_sent_flag:
        raise click.UsageError("--today goes with --sync-sent")
    if kicker_count < 1:
        raise click.UsageError("--kickers must be >= 1")
    now = datetime.now()

    if sync_status_flag:
        _sync_status(db_path)
    elif sync_sent_flag:
        _sync_sent(db_path, sent_dump, yes, today, now)
    elif prepare:
        _prepare(db_path, now, since, kicker_count)
    elif round1_sid:
        _round1(round1_sid, db_path, port, not no_open)
    elif prepare_drafts_sid:
        _prepare_drafts(prepare_drafts_sid, db_path)
    elif apply_drafts_sid:
        _apply_drafts(apply_drafts_sid, db_path, now)
    elif round2_sid:
        _round2(round2_sid, db_path, port, not no_open)
    else:
        assert finish_sid is not None
        _finish(finish_sid, db_path, now, no_images, as_edited)


if __name__ == "__main__":
    cli()
