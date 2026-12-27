"""Tests for lib/edition_draft.py: draft batches, validation, apply, duplicate shortlist."""
import json
import sqlite3
import subprocess
import sys

import pytest

import lib.edition_draft as ed
from lib.db import init_db
from lib.edition_draft import (
    DRAFT_BATCHES,
    DRAFT_RESULTS,
    apply_drafts,
    build_draft_batches,
    duplicate_shortlist,
    validate_draft,
)
from lib.state import NewsletterAgentState

K = 3


def _entry(pa_id, cat, rating):
    return {"cat": cat, "headline": f"Headline {pa_id}", "link": f"https://ex.com/{pa_id}",
            "site_name": "Example", "rating": rating, "summary": "- a\n- b",
            "id": pa_id - 10, "pa_id": pa_id, "short_summary": f"Short {pa_id}"}


def _state(tmp_db, entries):
    st = NewsletterAgentState(session_id="ed-1", db_path=tmp_db)
    st.newsletter_section_data = entries
    return st


def _item(i):
    return {"id": i, "kicker": "Short kicker", "summary": "A fact.", "source": "Example",
            "alt_kickers": ["a", "b", "c"]}


def _result(ids, **over):
    base = {"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
            "items": [_item(i) for i in ids], "iterations": 1, "scores": [6.0, 8.5],
            "feedbacks": ["f", "g"], "accepted": True}
    base.update(over)
    return base


BATCH = {"kind": "edition-draft", "cat": "Chips", "kicker_count": K, "ids": [11, 12]}


def test_build_draft_batches_groups_by_cat_and_uses_pa_id(tmp_path, tmp_db):
    st = _state(tmp_db, [_entry(13, "Other", 9.9), _entry(12, "Chips", 2.0),
                         _entry(11, "Chips", 5.0)])
    paths = build_draft_batches(st, tmp_path, K, "DOCS")
    assert [p.name for p in paths] == ["batch-000.json", "batch-001.json"]
    b0 = json.loads(paths[0].read_text())
    assert b0["kind"] == "edition-draft" and b0["cat"] == "Chips"
    assert b0["ids"] == [11, 12] and b0["kicker_count"] == K
    assert b0["max_edits"] == 2 and b0["accept_threshold"] == 8.0
    assert "output_schema" in b0
    assert json.loads(paths[1].read_text())["cat"] == "Other"
    md = (tmp_path / DRAFT_BATCHES / "batch-000.md").read_text()
    for h in ("=== WRITE SYSTEM ===", "=== WRITE USER ===", "=== CRITIQUE SYSTEM ===",
              "=== CRITIQUE USER TEMPLATE ===", "=== IMPROVE SYSTEM ===",
              "=== IMPROVE USER TEMPLATE ==="):
        assert h in md
    assert "max_edits=2" in md and "accept_threshold=8.0" in md
    assert "<<SECTION_JSON>>" in md and "<<FEEDBACK>>" in md


def test_validate_draft_ok():
    assert validate_draft(_result([11, 12]), BATCH) == ([], [])


def test_validate_draft_rejects_missing_id_and_wrong_alt_count():
    res = _result([11])
    res["items"][0]["alt_kickers"] = ["a"]
    errors, _ = validate_draft(res, BATCH)
    assert any("missing" in e for e in errors)
    assert any("alt_kickers" in e for e in errors)
    errors, _ = validate_draft(_result([11, 12], title_alts=["x"]), BATCH)
    assert any("title_alts" in e for e in errors)
    errors, _ = validate_draft(_result([11, 12], title=" "), BATCH)
    assert any("empty title" in e for e in errors)


def test_validate_draft_rejects_long_headline():
    res = _result([11, 12])
    res["items"][0]["summary"] = " ".join(["w"] * 31)
    errors, _ = validate_draft(res, BATCH)
    assert any("over 30 words" in e for e in errors)


def test_validate_draft_warnings_and_schema_error():
    res = _result([11, 12], title="one two three four five six seven eight", accepted=False)
    res["items"][0]["kicker"] = " ".join(["k"] * 11)
    errors, warnings = validate_draft(res, BATCH)
    assert errors == []
    assert len(warnings) == 3
    errors, _ = validate_draft({"cat": "x"}, BATCH)
    assert errors and errors[0].startswith("schema")


def _setup_run(tmp_path, tmp_db, results):
    init_db(tmp_db)
    with sqlite3.connect(tmp_db) as conn:
        for pid, cat in ((11, "Chips"), (12, "Chips"), (13, "Other")):
            conn.execute(
                "INSERT INTO published_articles (id, session_id, url, title, short_summary, cat, "
                "embedding) VALUES (?,?,?,?,?,?,?)",
                (pid, "ed-1", f"https://ex.com/{pid}", f"T{pid}", f"S{pid}", cat,
                 json.dumps([1.0, 0.0]) if pid != 13 else None))
    st = _state(tmp_db, [_entry(11, "Chips", 5.0), _entry(12, "Chips", 2.0),
                         _entry(13, "Other", 1.0)])
    build_draft_batches(st, tmp_path, K, "DOCS")
    rd = tmp_path / DRAFT_RESULTS
    rd.mkdir()
    for name, res in results.items():
        (rd / name).write_text(json.dumps(res))


def test_apply_drafts_reports_unready_batch(tmp_path, tmp_db):
    _setup_run(tmp_path, tmp_db, {"batch-000.json": _result([11, 12])})
    sections, problems, _ = apply_drafts(tmp_path, tmp_db)
    assert sections == [] and len(problems) == 1
    assert "batch-001" in problems[0]
    assert not (tmp_path / "sections.json").exists()


def test_apply_drafts_writes_sections_and_duplicates(tmp_path, tmp_db, monkeypatch):
    _setup_run(tmp_path, tmp_db, {
        "batch-000.json": _result([11, 12]),
        "batch-001.json": _result([13], cat="Other")})
    calls = []

    def fake_embed(texts):
        calls.append(texts)
        return [[0.9, 0.1]] * len(texts)  # id 13 only; cosine with [1,0] ~ 0.99

    monkeypatch.setattr(ed, "embed_texts", fake_embed)
    sections, problems, warnings = apply_drafts(tmp_path, tmp_db)
    assert warnings == [] and problems == [] and [s["cat"] for s in sections] == ["Chips", "Other"]
    assert sections[0]["title"] == "Chip shot" and sections[0]["title_alts"] == ["x", "y", "z"]
    assert json.loads((tmp_path / "sections.json").read_text()) == sections
    assert {it["id"]: it["facts"] for s in sections for it in s["items"]} == {
        11: "S11", 12: "S12", 13: "S13"}
    assert calls == [["T13\nS13"]]  # only the NULL embedding is computed
    dups = json.loads((tmp_path / "merge.json").read_text())["duplicates"]
    # 11 and 12 are identical (1.0); 13 is ~0.99 to both
    assert [d["ids"] for d in dups] == [[11, 12], [11, 13], [12, 13]]
    assert dups[0]["reason"] == "cosine 1.00"


def test_duplicate_shortlist_below_threshold_empty():
    rows = [{"id": 1, "title": "a", "short_summary": "", "embedding": [1.0, 0.0], "cat": "A"},
            {"id": 2, "title": "b", "short_summary": "", "embedding": [0.0, 1.0], "cat": "B"}]
    assert duplicate_shortlist(rows) == []
    assert duplicate_shortlist(rows[:1]) == []


def test_check_batch_routes_edition_draft(tmp_path):
    bd, rd = tmp_path / DRAFT_BATCHES, tmp_path / DRAFT_RESULTS
    bd.mkdir(), rd.mkdir()
    (bd / "batch-000.json").write_text(json.dumps(BATCH))
    (rd / "batch-000.json").write_text(json.dumps(_result([11, 12])))
    run = lambda: subprocess.run([sys.executable, "tools/check_batch.py", str(rd / "batch-000.json")],
                                 capture_output=True, text=True)
    ok = run()
    assert ok.returncode == 0 and "OK (edition-draft)" in ok.stdout
    (rd / "batch-000.json").write_text(json.dumps(_result([11])))
    bad = run()
    assert bad.returncode == 1 and "missing" in bad.stdout


def test_apply_drafts_surfaces_warnings(tmp_path, tmp_db, monkeypatch):
    _setup_run(tmp_path, tmp_db, {
        "batch-000.json": _result([11, 12], accepted=False),
        "batch-001.json": _result([13], cat="Other")})
    monkeypatch.setattr(ed, "embed_texts", lambda t: [[0.0, 1.0]] * len(t))
    _, problems, warnings = apply_drafts(tmp_path, tmp_db)
    assert problems == []
    assert warnings == ["batch-000: critic never accepted the final draft"]


# ── whole-issue loop batch ───────────────────────────────────────────────────

def _issue_run(tmp_path):
    secs = [{"cat": "Chips", "title": "Chip shot", "title_alts": ["x", "y", "z"],
             "items": [{**_item(11), "facts": "Short 11"}, {**_item(12), "facts": "Short 12"}]},
            {"cat": "Other", "title": "Odds", "title_alts": ["x", "y", "z"],
             "items": [{**_item(13), "facts": "Short 13"}]}]
    (tmp_path / "sections.json").write_text(json.dumps(secs))
    (tmp_path / "merge.json").write_text(json.dumps(
        {"duplicates": [{"ids": [11, 13], "reason": "cosine 0.83 (Chips / Other)"}]}))
    (tmp_path / DRAFT_BATCHES).mkdir()
    (tmp_path / DRAFT_BATCHES / "batch-000.json").write_text(json.dumps(BATCH))


def _issue(ids_by_cluster):
    return {"subtitle": "Sub", "subtitle_alts": ["1", "2", "3", "4", "5"],
            "clusters": [{"cat": f"c{n}", "title": "T", "title_alts": ["x", "y", "z"],
                          "items": [_item(i) for i in ids]}
                         for n, ids in enumerate(ids_by_cluster)],
            "notes": [], "iterations": 1, "scores": [7.0, 8.5], "feedbacks": ["f", "ok"],
            "accepted": True}


def test_build_issue_batch_includes_duplicates_and_recent(tmp_path):
    from lib.edition_draft import ISSUE_BATCHES, build_issue_batch
    _issue_run(tmp_path)
    path = build_issue_batch(tmp_path, "DOCS-MARKER", ["Frame from last week"])
    assert path == tmp_path / ISSUE_BATCHES / "batch-000.json"
    meta = json.loads(path.read_text())
    assert meta["kind"] == "edition-issue-loop"
    assert meta["ids"] == [11, 12, 13] and meta["kicker_count"] == K
    assert meta["max_edits"] == 2 and meta["accept_threshold"] == 8.0
    assert "iterations" in json.dumps(meta["output_schema"])
    md = (tmp_path / ISSUE_BATCHES / "batch-000.md").read_text()
    for marker in ("=== WRITE SYSTEM ===", "=== WRITE USER ===", "=== CRITIQUE SYSTEM ===",
                   "=== CRITIQUE USER TEMPLATE ===", "=== IMPROVE SYSTEM ===",
                   "=== IMPROVE USER TEMPLATE ===", "<<ISSUE_JSON>>", "<<FEEDBACK>>"):
        assert marker in md
    assert "11, 13" in md and "cosine 0.83 (Chips / Other)" in md
    assert md.count("Frame from last week") == 1  # recent kickers embedded once
    assert md.count("DOCS-MARKER") == 1  # docs embedded once, not per template
    assert '"facts": "Short 11"' in md


def test_build_issue_batch_includes_section_order(tmp_path):
    from lib.edition_draft import ISSUE_BATCHES, build_issue_batch
    _issue_run(tmp_path)
    build_issue_batch(tmp_path, "DOCS", [], section_order=["Nvidia", "China"])
    md = (tmp_path / ISSUE_BATCHES / "batch-000.md").read_text()
    assert "1. Nvidia\n2. China" in md


def test_check_batch_routes_issue_loop(tmp_path):
    from lib.edition_draft import ISSUE_RESULTS, build_issue_batch
    _issue_run(tmp_path)
    build_issue_batch(tmp_path, "DOCS", [])
    rd = tmp_path / ISSUE_RESULTS
    rd.mkdir()
    res = rd / "batch-000.json"
    run = lambda: subprocess.run([sys.executable, "tools/check_batch.py", str(res)],
                                 capture_output=True, text=True)
    res.write_text(json.dumps(_issue([[12, 11], [13]])))
    ok = run()
    assert ok.returncode == 0 and "OK (edition-issue-loop)" in ok.stdout, ok.stdout + ok.stderr
    res.write_text(json.dumps(_issue([[12], [13]])))
    bad = run()
    assert bad.returncode == 1 and "missing" in bad.stdout
    no_loop = {k: v for k, v in _issue([[12, 11], [13]]).items()
               if k not in ("iterations", "scores", "feedbacks", "accepted")}
    res.write_text(json.dumps(no_loop))
    bad = run()
    assert bad.returncode == 1 and "schema" in bad.stdout
    res.write_text(json.dumps({**_issue([[12, 11], [13]]), "accepted": False}))
    warn = run()
    assert warn.returncode == 0 and "critic never accepted the final issue" in warn.stdout


def test_validate_issue_loop():
    from lib.edition_draft import validate_issue_loop
    batch = {"kind": "edition-issue-loop", "kicker_count": K, "ids": [11, 12, 13]}
    assert validate_issue_loop(_issue([[11, 12], [13]]), batch) == ([], [])
    errors, _ = validate_issue_loop({**_issue([[11, 12], [13]]), "scores": "x"}, batch)
    assert errors and errors[0].startswith("schema")
    errors, _ = validate_issue_loop(_issue([[11], [13]]), batch)
    assert any("missing" in e for e in errors)
    _, warnings = validate_issue_loop({**_issue([[11, 12], [13]]), "accepted": False}, batch)
    assert warnings == ["critic never accepted the final issue"]


def test_section_batch_embeds_docs_once(tmp_path, tmp_db):
    st = _state(tmp_db, [_entry(11, "Chips", 5.0)])
    build_draft_batches(st, tmp_path, K, "DOCS-MARKER")
    md = (tmp_path / DRAFT_BATCHES / "batch-000.md").read_text()
    assert md.count("DOCS-MARKER") == 1
    assert md.index("DOCS-MARKER") < md.index("\n=== CRITIQUE SYSTEM ===\n")
    crit = md.split("\n=== CRITIQUE USER TEMPLATE ===\n")[1].split("\n=== IMPROVE SYSTEM ===\n")[0]
    assert "same docs as under THE DOCS in === WRITE USER ===" in crit


def test_rebuilding_batches_clears_stale_results(tmp_path, tmp_db):
    from lib.edition_draft import DRAFT_RESULTS, ISSUE_BATCHES, ISSUE_RESULTS, build_issue_batch
    st = _state(tmp_db, [_entry(11, "Chips", 5.0)])
    stale = tmp_path / DRAFT_RESULTS / "batch-000.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")
    build_draft_batches(st, tmp_path, K, "DOCS")
    assert not stale.exists()
    tmp_path = tmp_path / "issue"
    tmp_path.mkdir()
    _issue_run(tmp_path)
    stale2 = tmp_path / ISSUE_RESULTS / "batch-000.json"
    stale2.parent.mkdir(parents=True)
    stale2.write_text("{}")
    build_issue_batch(tmp_path, "DOCS", [])
    assert not stale2.exists() and (tmp_path / ISSUE_BATCHES / "batch-000.json").exists()


# ── the issue batch carries the item limit ───────────────────────────────────

def test_issue_batch_carries_limit_and_hand_added(tmp_path):
    from lib.edition_draft import build_issue_batch
    _issue_run(tmp_path)
    ids = [it["id"] for s in json.loads((tmp_path / "sections.json").read_text())
           for it in s["items"]]
    path = build_issue_batch(tmp_path, "DOCS", [], max_items=len(ids) - 1, pinned_ids=[ids[0]])
    meta = json.loads(path.read_text())
    assert meta["max_items"] == len(ids) - 1 and meta["pinned_ids"] == [ids[0]]
    text = path.with_suffix(".md").read_text()
    assert text.count("ITEM LIMIT") >= 3 and "exactly 1" in text
    assert "never merge or drop" not in text.lower()


def test_check_batch_rejects_an_untrimmed_issue(tmp_path):
    from lib.edition_draft import ISSUE_RESULTS, build_issue_batch
    _issue_run(tmp_path)
    ids = [it["id"] for s in json.loads((tmp_path / "sections.json").read_text())
           for it in s["items"]]
    build_issue_batch(tmp_path, "DOCS", [], max_items=len(ids) - 1)
    res = tmp_path / ISSUE_RESULTS / "batch-000.json"
    res.parent.mkdir(exist_ok=True)

    def check(kept, benched):
        res.write_text(json.dumps({**_issue([kept]), "benched": [
            {**_item(i), "cat": "Chips", "reason": "Regional"} for i in benched]}))
        return subprocess.run([sys.executable, "tools/check_batch.py", str(res)],
                              capture_output=True, text=True)
    bad = check(ids, [])
    assert bad.returncode == 1 and "over the limit" in bad.stdout
    good = check(ids[:-1], ids[-1:])
    assert good.returncode == 0, good.stdout


def test_hand_added_ids(tmp_db):
    from lib.edition_draft import hand_added_ids
    init_db(tmp_db)
    with sqlite3.connect(tmp_db) as conn:
        for i, manual in ((1, 0), (2, 1), (3, 1)):
            conn.execute("INSERT INTO published_articles (id, session_id, url, manual) "
                         "VALUES (?, 's', ?, ?)", (i, f"u{i}", manual))
    assert hand_added_ids(tmp_db, [1, 2]) == [2] and hand_added_ids(tmp_db, []) == []
