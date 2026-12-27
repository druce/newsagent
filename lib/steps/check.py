"""newsagent:check — lint a beehiiv draft dump (from skills/check/scripts/dump_draft.js).

    .venv/bin/python -m lib.steps.check                       # newest ~/Downloads/beehiiv-check-*.json
    .venv/bin/python -m lib.steps.check --dump PATH --out DIR
    .venv/bin/python -m lib.steps.check --dump PATH --verify-fixes FIXES.txt
    .venv/bin/python -m lib.steps.check --dump PATH --sentences SENTENCES.txt
    .venv/bin/python -m lib.steps.check --site-sql HOST "Name"  # SQL to fix a source's name in sites

Writes DIR/dump.json (a copy), DIR/lint.json (counts, sections, items, findings) and
DIR/view.md (numbered read-through view) and DIR/sources.md (each item's
source facts and article text from published_articles, for the fact-check pass). --verify-fixes checks each `N: "old" → "new"`
line against the dump: old must occur exactly once, inside one formatting run. --sentences checks
that the sentence pass covered every item (`N: ok` or a fix line) and exits 1 if one is missing.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import click

from lib.check import (DEFAULT_DB, check_sentences, lint, parse, parse_fix_lines, render_view, site_sql,
                       verify_fixes)
from lib.check_sources import item_sources, render_sources

DOWNLOADS = Path.home() / "Downloads"


def _newest_dump() -> Path:
    found = sorted(DOWNLOADS.glob("beehiiv-check-*.json"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise click.ClickException(f"no beehiiv-check-*.json in {DOWNLOADS}; pass --dump")
    return found[-1]


@click.command()
@click.option("--dump", "dump_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Draft dump JSON (default: newest ~/Downloads/beehiiv-check-*.json).")
@click.option("--out", "out_dir", type=click.Path(file_okay=False, path_type=Path),
              help="Output dir (default: runs/check-<stamp>).")
@click.option("--verify-fixes", "fixes_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Check a fix list against the dump instead of linting.")
@click.option("--sentences", "sentences_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Check that a sentence-pass file has a line for every item instead of linting.")
@click.option("--site-sql", "site", nargs=2, metavar="HOST NAME",
              help="Print the SQL that sets the sites-table name for HOST (prints nothing to run if it's right).")
@click.option("--db", "db_path", default=DEFAULT_DB, show_default=True, help="newsletter_agent.db path.")
def cli(dump_path: Path | None, out_dir: Path | None, fixes_path: Path | None,
        sentences_path: Path | None,
        site: tuple[str, str] | None, db_path: str) -> None:
    if site:
        sql = site_sql(site[0], site[1], db_path)
        click.echo(sql or f"-- sites already names {site[0]} {site[1]!r}; no SQL needed")
        return
    dump_path = dump_path or _newest_dump()
    dump = json.loads(dump_path.read_text())
    if sentences_path:
        text = sentences_path.read_text()
        ns = [it["n"] for it in parse(dump)["items"]]
        errs = check_sentences(text, ns)
        for e in errs:
            click.echo(f"BAD {e}")
        if errs:
            sys.exit(1)
        n_fix = len({ref for ref, _, _ in parse_fix_lines(text)})
        click.echo(f"{len(ns)}/{len(ns)} items covered, {n_fix} with a fix")
        return
    if fixes_path:
        rows = verify_fixes(dump, parse_fix_lines(fixes_path.read_text()))
        for r in rows:
            mark = "ok " if r["ok"] else "BAD"
            why = "" if r["ok"] else (
                "not found" + (" (new text already present)" if r.get("already") else "") if r["n"] == 0
                else "crosses a formatting boundary (link/italic); split it" if r["uniform"] is False
                else f"{r['n']} matches ({r['n_in_item']} in the item); lengthen old")
            click.echo(f"{mark} {r['item']}: {r['old'][:60]!r} {why}")
        bad = sum(not r["ok"] for r in rows)
        click.echo(f"{len(rows) - bad}/{len(rows)} fixes apply cleanly")
        sys.exit(1 if bad else 0)
    res = lint(dump, db_path=db_path)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    out_dir = out_dir or Path("runs") / f"check-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "dump.json").write_text(json.dumps(dump, ensure_ascii=False, indent=1))
    (out_dir / "lint.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    (out_dir / "view.md").write_text(render_view(res))
    src = item_sources(dump, db_path=db_path)
    (out_dir / "sources.md").write_text(render_sources(src))
    c = res["counts"]
    click.echo(f"dump: {dump_path}")
    click.echo(f"{c['items']} items, {c['sections']} sections, {c['images']} images, {c['asides']} asides; "
               f"{c['findings']} findings ({c['fixable']} with a fix)")
    click.echo(f"sources: {sum(r['found'] for r in src)}/{len(src)} items in DB, "
               f"{sum(bool(r['text']) for r in src)} with article text")
    click.echo(f"out: {out_dir}/lint.json, {out_dir}/view.md, {out_dir}/sources.md")


if __name__ == "__main__":
    cli()
