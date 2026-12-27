"""Tests for lib/check_sources.py — each draft item's source facts for /check's fact-check pass."""
import json
import sqlite3

from click.testing import CliRunner

from lib.check_sources import item_sources, render_sources
from tests.test_check import FOOT, HR, IMG, dump, head, item


def _db(tmp_path, rows):
    p = tmp_path / "n.db"
    with sqlite3.connect(p) as c:
        c.execute("CREATE TABLE published_articles (id INTEGER PRIMARY KEY, url TEXT UNIQUE, title TEXT, "
                  "summary TEXT, text_path TEXT, site_name TEXT)")
        c.execute("CREATE TABLE sites (id INTEGER PRIMARY KEY, domain TEXT UNIQUE, name TEXT)")
        c.executemany("INSERT INTO published_articles (url, title, summary, text_path, site_name) "
                      "VALUES (?, ?, ?, ?, ?)", rows)
    return str(p)


def _issue(*links):
    blocks = [head("Section one"), IMG]
    for k, href in enumerate(links, 1):
        blocks.append(item(f"Joke {k}: Meta releases a model that beats rivals on 12 benchmarks", "Bloomberg",
                           href=href))
    return dump(blocks + [HR, FOOT])


def test_item_gets_facts_and_text_excerpt(tmp_path):
    txt = tmp_path / "a.txt"
    txt.write_text("The   council's transportation committee\n\nvoted 3-3. " + "x" * 5000)
    db = _db(tmp_path, [("https://www.wired.com/a", "DC stalls robotaxis", "- Committee tie 3-3\n- Labor opposed",
                         str(txt), "WIRED")])
    rows = item_sources(_issue("https://www.wired.com/a"), db_path=db, chars=100)
    r = rows[0]
    assert r["n"] == 1 and r["found"] and r["title"] == "DC stalls robotaxis"
    assert "Committee tie 3-3" in r["facts"]
    assert r["text"].startswith("The council's transportation committee voted 3-3.")  # whitespace collapsed
    assert len(r["text"]) <= 101 and r["text"].endswith("…")


def test_tracking_params_and_trailing_slash_still_match(tmp_path):
    db = _db(tmp_path, [("https://www.wired.com/a/", "T", "- fact", None, "WIRED")])
    rows = item_sources(_issue("https://www.wired.com/a?utm_source=x"), db_path=db)
    assert rows[0]["found"] and rows[0]["facts"] == "- fact"


def test_missing_row_and_missing_text(tmp_path):
    db = _db(tmp_path, [("https://www.ft.com/b", "FT headline", "no content", str(tmp_path / "gone.txt"), "FT")])
    rows = item_sources(_issue("https://www.ft.com/b", "https://elsewhere.com/c"), db_path=db)
    assert rows[0]["found"] and rows[0]["text"] is None
    assert not rows[1]["found"]
    md = render_sources(rows)
    assert "#1 Joke 1 ::" in md and "no article text" in md
    assert "#2 Joke 2 ::" in md and "not in published_articles" in md


def test_cli_writes_sources_md(tmp_path):
    from lib.steps.check import cli
    db = _db(tmp_path, [("https://www.wired.com/a", "DC stalls robotaxis", "- Committee tie 3-3", None, "WIRED")])
    p = tmp_path / "dump.json"
    p.write_text(json.dumps(_issue("https://www.wired.com/a")))
    r = CliRunner().invoke(cli, ["--dump", str(p), "--out", str(tmp_path / "o"), "--db", db])
    assert r.exit_code == 0, r.output
    md = (tmp_path / "o" / "sources.md").read_text()
    assert "Committee tie 3-3" in md
    assert "sources: 1/1 items in DB, 0 with article text" in r.output
