"""newsagent:cut — context for proposing cuts from a beehiiv draft dump (skills/check/scripts/dump_draft.js).

    .venv/bin/python -m lib.steps.cut                    # newest ~/Downloads/beehiiv-check-*.json
    .venv/bin/python -m lib.steps.cut --dump PATH --n 8

Writes DIR/context.json and DIR/view.md (default DIR: runs/cut-<stamp>) and archives the dump
to beehiiv-dumps/YYYY-MM-DD-HH-MM.json. Read-only on the DB and the draft.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import click

from lib.check import DEFAULT_DB
from lib.cut import ARCHIVE_DIR, archive_dump, build_context, render_view
from lib.steps.check import _newest_dump


@click.command()
@click.option("--dump", "dump_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Draft dump JSON (default: newest ~/Downloads/beehiiv-check-*.json).")
@click.option("--n", "n", type=click.IntRange(min=0), default=None,
              help="Propose exactly this many cuts (default: max(N-50, 5), keeping at least 40).")
@click.option("--out", "out_dir", type=click.Path(file_okay=False, path_type=Path),
              help="Output dir (default: runs/cut-<stamp>).")
@click.option("--archive-dir", type=click.Path(file_okay=False, path_type=Path), default=ARCHIVE_DIR,
              show_default=True, help="Where the dump is archived as YYYY-MM-DD-HH-MM.json.")
@click.option("--db", "db_path", default=DEFAULT_DB, show_default=True, help="newsletter_agent.db path.")
def cli(dump_path: Path | None, n: int | None, out_dir: Path | None, archive_dir: Path, db_path: str) -> None:
    dump_path = dump_path or _newest_dump()
    dump = json.loads(dump_path.read_text())
    if dump.get("kind") == "sent":
        raise click.ClickException(f"{dump_path} is a sent-issues dump, not a draft")
    ctx = build_context(dump, db_path, n=n)
    out_dir = out_dir or Path("runs") / f"cut-{datetime.now():%Y-%m-%d-%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "context.json").write_text(json.dumps(ctx, ensure_ascii=False, indent=1))
    (out_dir / "view.md").write_text(render_view(ctx))
    arch = archive_dump(dump, archive_dir)
    missing = sum(i["db"] == "missing" for i in ctx["items"])
    manual = sum(i["db"] == "manual" for i in ctx["items"])
    click.echo(f"dump: {dump_path}  (archived: {arch})")
    click.echo(f"Cut {ctx['cut']} of {ctx['N']} → {ctx['left']} left")
    click.echo(f"edition stamp {ctx['edition']}; {len(ctx['prior_issues'])} prior issues; "
               f"{manual} manual, {missing} not in DB; {len(ctx['draft_similar'])} in-draft duplicate candidates")
    click.echo(f"out: {out_dir}/view.md, {out_dir}/context.json")


if __name__ == "__main__":
    cli()
