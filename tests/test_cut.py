"""Tests for lib/cut.py — newsagent:cut's deterministic half (count, DB join, prior issues)."""
import json
import sqlite3
from datetime import datetime

import pytest
from click.testing import CliRunner

from lib import check
from lib.cut import build_context, cut_count, archive_dump, render_view
from lib.db import init_db
from lib.steps.cut import cli


# ---- count ----

@pytest.mark.parametrize("n_items,expected", [
    (67, 17), (52, 5), (51, 5), (50, 5), (45, 5), (43, 3), (41, 1), (40, 0), (30, 0), (0, 0),
])
def test_default_count(n_items, expected):
    assert cut_count(n_items) == expected


@pytest.mark.parametrize("n_items,asked,expected", [
    (45, 10, 10),   # explicit n may go below 40
    (67, 3, 3),
    (5, 10, 5),     # never more than there are
    (40, 0, 0),
])
def test_explicit_count(n_items, asked, expected):
    assert cut_count(n_items, asked) == expected


def test_negative_count_rejected():
    with pytest.raises(ValueError):
        cut_count(50, -1)


# ---- dump / DB builders ----

def run(text, href=None, italic=False):
    return {"text": text, "href": href, "italic": italic, "bold": False}


def item(kicker, summary, href, source="Bloomberg"):
    lt = f"{kicker}: {summary}"
    return {"type": "paragraph", "text": f"{lt} - {source}",
            "runs": [run(lt, href), run(" - "), run(source, italic=True)]}


def head(t):
    return {"type": "heading", "level": 1, "text": t, "runs": [run(t)]}


FOOT = {"type": "paragraph", "text": check.FOOTER,
        "runs": [run(check.FOOTER, "https://bsky.app/profile/druce.ai")]}
HR = {"type": "horizontalRule"}


def dump(blocks, fetched_at="2026-12-20T15:30:00.000Z"):
    return {"version": 1, "fetched_at": fetched_at, "post_id8": "abcd1234",
            "post": {"title": "AI Reading for Sunday December 20"}, "blocks": blocks}


ED = "2026-12-20T10:27:56"          # this draft's edition stamp
PRIOR = ["2026-12-19T08:37:17", "2026-12-18T09:35:27"]


def add(conn, url, *, published_at=None, selected=1, manual=0, rating: float | None = 3.0, title="t",
        short="s", site="Bloomberg", cat="Business", session="2026-12-19-18-00-10", emb=None):
    conn.execute(
        "INSERT INTO published_articles (session_id, url, title, short_summary, embedding, "
        "published_at, site_name, cat, selected, rating, manual) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (session, url, title, short, json.dumps(emb) if emb else None, published_at, site, cat,
         selected, rating, manual))


@pytest.fixture
def db(tmp_db):
    init_db(tmp_db)
    with sqlite3.connect(tmp_db) as c:
        add(c, "https://www.bloomberg.com/a", published_at=ED, rating=4.2, emb=[1, 0, 0])
        add(c, "https://www.bloomberg.com/b", published_at=ED, rating=1.1, emb=[0, 1, 0])
        add(c, "https://www.example.com/hand", published_at=ED, manual=1, rating=None)
        add(c, "https://www.ft.com/old", published_at=PRIOR[0], session="2026-12-18-18-00-11",
            title="Old FT story", short="Nvidia buys a thing")
        add(c, "https://www.wsj.com/older", published_at=PRIOR[1], session="2026-12-17-18-00-11",
            title="WSJ story", short="Pew poll on AI", emb=[0, 0.99, 0.1])
        add(c, "https://www.wsj.com/cut-before-send", published_at=None, selected=1,
            session="2026-12-17-18-00-11", title="never sent", emb=[0, 1, 0])
    return tmp_db


def draft():
    return dump([
        head("Bubble trouble"),
        item("Joke one", "Nvidia does a thing", "https://www.bloomberg.com/a?utm_source=x"),
        item("Joke two", "Pew poll again", "https://www.bloomberg.com/b/"),
        HR, head("Odds and ends"),
        item("Hand pick", "Editor added this via curate", "https://www.example.com/hand"),
        item("Beehiiv add", "Editor pasted this in beehiiv", "https://www.newsite.com/x", "New Site"),
        item("Rerun", "This ran three days ago", "https://www.ft.com/old", "FT"),
        FOOT,
    ])


NOW = datetime(2026, 12, 20, 16, 0)


def by_n(ctx):
    return {it["n"]: it for it in ctx["items"]}


# ---- context ----

def test_numbering_matches_check_parse(db):
    d = draft()
    ctx = build_context(d, db, now=NOW)
    assert [(it["n"], it["kicker"]) for it in ctx["items"]] == \
        [(it["n"], it["kicker"]) for it in check.parse(d)["items"]]
    assert ctx["N"] == 5 and ctx["cut"] == 0


def test_explicit_n_in_context(db):
    ctx = build_context(draft(), db, now=NOW, n=2)
    assert ctx["cut"] == 2 and ctx["left"] == 3


def test_db_join_by_normalized_url(db):
    it = by_n(build_context(draft(), db, now=NOW))
    assert it[1]["db"] == "pipeline" and it[1]["rating"] == 4.2   # utm stripped
    assert it[2]["db"] == "pipeline" and it[2]["rating"] == 1.1   # trailing slash
    assert it[3]["db"] == "manual" and it[3]["rating"] is None
    assert it[4]["db"] == "missing"                               # added in beehiiv
    assert it[5]["db"] == "pipeline"


def test_edition_stamp_is_majority_and_excluded_from_prior(db):
    ctx = build_context(draft(), db, now=NOW)
    assert ctx["edition"] == ED
    assert [p["published_at"] for p in ctx["prior_issues"]] == PRIOR
    urls = {r["url"] for r in ctx["prior_rows"]}
    assert "https://www.bloomberg.com/a" not in urls             # this edition's own rows
    assert "https://www.wsj.com/cut-before-send" not in urls     # never sent


def test_prior_issue_limit(db):
    with sqlite3.connect(db) as c:
        for d in range(1, 10):
            add(c, f"https://x.com/{d}", published_at=f"2026-12-0{d}T08:00:00")
    ctx = build_context(draft(), db, now=NOW, issues=7)
    stamps = [p["published_at"] for p in ctx["prior_issues"]]
    assert len(stamps) == 7 and stamps[0] == PRIOR[0] and stamps == sorted(stamps, reverse=True)


def test_already_run_by_url(db):
    it = by_n(build_context(draft(), db, now=NOW))
    assert it[5]["ran"] == PRIOR[0]
    assert it[1]["ran"] is None


def test_story_neighbors_from_stored_embeddings(db):
    it = by_n(build_context(draft(), db, now=NOW))
    nb = it[2]["prior_similar"]
    assert nb and nb[0]["url"] == "https://www.wsj.com/older" and nb[0]["cos"] > 0.9
    assert it[1]["prior_similar"] == []        # orthogonal → below the floor
    assert it[4]["prior_similar"] == []        # no embedding, nothing computed


def test_in_draft_duplicate_hints(db):
    with sqlite3.connect(db) as c:
        add(c, "https://www.reuters.com/a2", published_at=ED, emb=[0.98, 0.05, 0])
    d = draft()
    d["blocks"].insert(2, item("Same story", "Nvidia does a thing, Reuters", "https://www.reuters.com/a2"))
    ctx = build_context(d, db, now=NOW)
    assert any({p["a"], p["b"]} == {1, 2} for p in ctx["draft_similar"])


def test_same_link_twice_is_a_duplicate_hint(db):
    d = draft()
    d["blocks"].insert(3, item("Again", "Same link", "https://www.bloomberg.com/a"))
    ctx = build_context(d, db, now=NOW)
    assert any(p["same_link"] and {p["a"], p["b"]} == {1, 3} for p in ctx["draft_similar"])


def test_old_rows_outside_window_not_joined(db):
    with sqlite3.connect(db) as c:
        add(c, "https://www.newsite.com/x", published_at=None, session="2026-11-01-07-00-00")
    it = by_n(build_context(draft(), db, now=NOW))
    assert it[4]["db"] == "missing"


def test_no_matches_means_no_edition(tmp_db):
    init_db(tmp_db)
    ctx = build_context(draft(), tmp_db, now=NOW)
    assert ctx["edition"] is None and all(it["db"] == "missing" for it in ctx["items"])


# ---- archive + view + CLI ----

def test_archive_name_is_local_fetch_time(tmp_path):
    d = draft()
    p = archive_dump(d, tmp_path)
    local = datetime.fromisoformat("2026-12-20T15:30:00+00:00").astimezone()
    assert p.name == local.strftime("%Y-%m-%d-%H-%M") + ".json"
    assert json.loads(p.read_text()) == d
    assert archive_dump(d, tmp_path) == p      # idempotent


def test_view_lines(db):
    v = render_view(build_context(draft(), db, now=NOW))
    assert "#4 Beehiiv add :: Editor pasted this in beehiiv - New Site <www.newsite.com> | NOT IN DB" in v
    assert "MANUAL" in v and "RAN 2026-12-19" in v
    assert "Cut 0 of 5" in v


def test_cli_writes_context_and_archive(db, tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps(draft()))
    out, arch = tmp_path / "out", tmp_path / "arch"
    r = CliRunner().invoke(cli, ["--dump", str(p), "--db", db, "--out", str(out),
                                          "--archive-dir", str(arch), "--n", "2"])
    assert r.exit_code == 0, r.output
    assert "Cut 2 of 5" in r.output
    ctx = json.loads((out / "context.json").read_text())
    assert ctx["cut"] == 2
    assert (out / "view.md").exists() and len(list(arch.glob("*.json"))) == 1
