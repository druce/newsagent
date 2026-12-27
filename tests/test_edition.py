"""Tests for the edition draft: strip_tracking_params, lib/edition.py."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from lib.db import init_db
from lib.edition import (
    _check_items,
    apply_edit,
    embed_missing_published,
    recent_kickers,
    stamp_edition,
    render_edition_md,
    validate_issue,
)
from lib.prompts._dispatch_schemas import EditionSection
from lib.utilities import strip_tracking_params

SINCE = "2026-11-14-12-00-00"
IN_SID = "2026-11-15-07-00-14"


def _insert(db, **cols) -> int:
    init_db(db)
    row = {"session_id": IN_SID, "url": f"https://ex.com/{len(cols)}-{id(cols)}",
           "title": "T", "short_summary": "Short", "summary": "- a\n- b",
           "site_name": "Example", "cat": "Alpha", "rating": 1.0, "selected": 1}
    row.update(cols)
    with sqlite3.connect(db) as conn:
        return conn.execute(
            f"INSERT INTO published_articles ({', '.join(row)}) "
            f"VALUES ({', '.join('?' for _ in row)})", tuple(row.values()),
        ).lastrowid


# ── strip_tracking_params ────────────────────────────────────────────────────

@pytest.mark.parametrize("url,expected", [
    ("https://x.com/a?utm_source=n&utm_medium=e", "https://x.com/a"),
    ("https://x.com/a?id=5&utm_campaign=z", "https://x.com/a?id=5"),
    ("https://x.com/a?_bhlid=abc&guccounter=1&guce_referrer=q", "https://x.com/a"),
    ("https://x.com/a?twclid=1&smid=nytcore&ck_subscriber_id=9", "https://x.com/a"),
    ("https://x.com/a?syn-25a6b1a6=1&st=abc", "https://x.com/a"),
    ("https://x.com/a?accessToken=t&gift=g&unlocked_article_code=u&utm_x=1",
     "https://x.com/a?accessToken=t&gift=g&unlocked_article_code=u"),
    ("https://x.com/a?utm_source=n#frag", "https://x.com/a#frag"),
    ("https://x.com/a", "https://x.com/a"),
    ("https://x.com/a?q=a%20b&utm_x=1", "https://x.com/a?q=a%20b"),
])
def test_strip_tracking_params(url, expected):
    assert strip_tracking_params(url) == expected


# ── validators ───────────────────────────────────────────────────────────────

def _item(i, **kw):
    base = {"id": i, "kicker": "Brin it on", "summary": "Sergey Brin says things",
            "source": "Business Insider", "alt_kickers": ["a", "b", "c"]}
    base.update(kw)
    return base


T = {"title": "Tim Cooked", "title_alts": ["A", "B", "C"]}


def _check_section(section, batch):
    return _check_items(EditionSection.model_validate(section).items, batch)


SECTION_BATCH = {"kind": "edition-draft", "ids": [1, 2], "kicker_count": 3}


def test_check_items_ok():
    errors, _ = _check_section({**T, "cat": "A", "items": [_item(1), _item(2)]}, SECTION_BATCH)
    assert errors == []


def test_check_items_missing_extra_and_alt_count():
    errors, _ = _check_section(
        {**T, "cat": "A", "items": [_item(1, alt_kickers=["a", "b"]), _item(3)]}, SECTION_BATCH)
    text = " ".join(errors)
    assert "missing" in text and "2" in text
    assert "extra" in text and "3" in text
    assert "alt_kickers" in text


def test_check_items_duplicate_and_long_kicker_warning():
    errors, warnings = _check_section(
        {**T, "cat": "A", "items": [_item(1), _item(1), _item(2, kicker="one two three four five six seven eight nine ten eleven")]},
        SECTION_BATCH)
    assert any("duplicate" in e for e in errors)
    assert any("10 words" in w for w in warnings)


def test_check_items_summary_length():
    long = " ".join(["word"] * 31)
    mid = " ".join(["word"] * 26)
    errors, warnings = _check_section(
        {**T, "cat": "A", "items": [_item(1, summary=long), _item(2, summary=mid)]}, SECTION_BATCH)
    assert any("id 1" in e and "summary over 30 words (31)" in e for e in errors)
    assert not any("id 2" in e for e in errors)
    assert any("id 2" in w and "summary over 25 words (26)" in w for w in warnings)


def test_validate_issue_flattens_clusters():
    batch = {"kind": "edition-issue", "ids": [1, 2], "kicker_count": 3}
    ok = {"subtitle": "Hacktoberfest", "subtitle_alts": list("abcde"),
          "clusters": [{**T, "cat": "A", "items": [_item(2)]}, {**T, "cat": "B", "items": [_item(1)]}],
          "notes": []}
    assert validate_issue(ok, batch)[0] == []
    bad = dict(ok, clusters=[{**T, "cat": "A", "items": [_item(2)]}], subtitle="")
    text = " ".join(validate_issue(bad, batch)[0])
    assert "missing" in text and "subtitle" in text


def test_validate_issue_requires_titles():
    batch = {"kind": "edition-issue", "ids": [1], "kicker_count": 3}
    issue = {"subtitle": "S", "subtitle_alts": list("abcde"), "notes": [],
             "clusters": [{"cat": "A", "title": "", "title_alts": ["x", "y"],
                           "items": [_item(1)]}]}
    errors = validate_issue(issue, batch)[0]
    assert "cluster 0: empty title" in errors
    assert "cluster 0: title_alts has 2, need 3" in errors


# ── renderer ─────────────────────────────────────────────────────────────────

ISSUE = {
    "subtitle": "Software eats itself",
    "subtitle_alts": ["s1", "s2", "s3", "s4", "s5"],
    "clusters": [
        {**T, "cat": "Lead", "items": [
            _item(1, kicker="Brin it on", summary="Sergey Brin says [Argon] helps",
                   source="Business_Insider"),
            _item(2, kicker="Sparking joy?", summary="Meta releases a thing",
                   flag="possible duplicate of 1 --> check"),
        ]},
        {**T, "cat": "Tail", "items": [_item(3, kicker="", summary="No kicker here")]},
    ],
    "notes": [],
}
URLS = {1: "https://a.com/x?utm_source=z", 2: "https://b.com/(y)", 3: "https://c.com/z"}


def test_render_cluster_title():
    md = render_edition_md(ISSUE, URLS, "AI Reading")
    block = "## Tim Cooked\n- Alt titles: A | B | C\n"
    assert block in md
    assert md.index(block) < md.index("[Brin it on")


def test_render_edition_md_format():
    md = render_edition_md(ISSUE, URLS, "AI Reading for Sunday November 15")
    lines = md.splitlines()
    assert lines[0] == "# AI Reading for Sunday November 15"
    assert "Software eats itself" in lines[1]
    assert "- Alt subtitles: s1 | s2 | s3 | s4 | s5" in md
    assert "<!--" not in md
    assert ("[Brin it on: Sergey Brin says \\[Argon\\] helps](https://a.com/x)"
            " - _Business\\_Insider_") in md
    assert "[Sparking joy? Meta releases a thing](https://b.com/%28y%29) - _Business Insider_" in md
    assert "[No kicker here](https://c.com/z)" in md
    assert "- Alt kickers: a | b | c" in md
    assert "- Flag: possible duplicate of 1 --> check" in md
    assert md.count("\n---\n") == 1
    assert lines[-1] == "Follow the latest AI headlines via druce.ai on Bluesky"


def test_render_image_line_and_no_image_bullet():
    imgs = {1: ("../download/edition-images/x.jpg", ""), 2: (None, "logo")}
    lines = render_edition_md(ISSUE, URLS, "T", images=imgs).splitlines()
    i1 = next(i for i, l in enumerate(lines) if l.startswith("[Brin it on"))
    assert lines[i1 - 1] == "![](../download/edition-images/x.jpg)"
    i2 = next(i for i, l in enumerate(lines) if l.startswith("[Sparking joy?"))
    assert lines[i2 - 1] == "- No image: logo"
    i3 = next(i for i, l in enumerate(lines) if l.startswith("[No kicker"))
    assert lines[i3 - 1] == "- No image: no og:image"


def test_render_no_images_kwarg_emits_nothing():
    md = render_edition_md(ISSUE, URLS, "T")
    assert "![" not in md and "No image" not in md


# ── recent_kickers ───────────────────────────────────────────────────────────

def test_recent_kickers_parses_recent_files_only(tmp_path):
    (tmp_path / "edition-2026-11-10-070000.md").write_text(
        "# AI Reading\nsub\n\n[Brin it on: Sergey says](u) - _X_\n"
        "<!-- alts: a | b -->\n[Sparking joy? Meta](u) - _Y_\n[No kicker](u) - _Z_\n")
    (tmp_path / "edition-2026-09-01-070000.md").write_text("[Old one: x](u) - _X_\n")
    got = recent_kickers(tmp_path, datetime(2026, 11, 15), days=30)
    assert got == ["Brin it on", "Sparking joy?"]


def test_render_dupes_bullet_under_each_item():
    out = render_edition_md(ISSUE, {1: "https://a.com", 2: "https://b.com", 3: "https://c.com"},
                            "AI Reading", dupes={1: ['"Sparking joy?" (same launch)'],
                                                 2: ['"Brin it on" (same launch)']})
    assert out.count("- Possible duplicate:") == 2
    assert '- Possible duplicate: "Sparking joy?" (same launch)' in out
    plain = render_edition_md(ISSUE, {1: "u", 2: "u", 3: "u"}, "AI Reading")
    assert "Possible duplicate:" not in plain


def test_render_notes_as_bullets_under_subtitle():
    md = render_edition_md({**ISSUE, "notes": ["kept both IPO clusters"]}, URLS, "T")
    lines = md.splitlines()
    assert lines[1] == ISSUE["subtitle"]
    assert lines[2].startswith("- Alt subtitles: ")
    assert lines[3] == "- Stories: 3"
    assert lines[4] == "- Note: kept both IPO clusters"


# ── stamp / release / cut note / issue-loop dirs ─────────────────────────────

def _fake_embed(monkeypatch, calls=None):
    import lib.edition as edition_mod

    def fake(texts):
        if calls is not None:
            calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]
    monkeypatch.setattr(edition_mod, "embed_texts", fake)


def _pa(db, rid):
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT published_at, embedding FROM published_articles "
                            "WHERE id=?", (rid,)).fetchone()


def test_stamp_edition_stamps_issue_rows_and_embeds_missing(tmp_db, monkeypatch):
    calls: list = []
    _fake_embed(monkeypatch, calls)
    a = _insert(tmp_db, url="https://a.com/1", embedding="[0.5, 0.5]")
    b = _insert(tmp_db, url="https://a.com/2", title="TB", short_summary="SB")
    c = _insert(tmp_db, url="https://a.com/3")
    res = stamp_edition(tmp_db, [a, b], "2026-11-14T12:00:00", "2026-11-15T09:00:00")
    assert res == {"stamped": 2, "released": 0, "embedded": 1}
    assert _pa(tmp_db, a) == ("2026-11-15T09:00:00", "[0.5, 0.5]")
    assert _pa(tmp_db, b) == ("2026-11-15T09:00:00", "[1.0, 0.0]")
    assert _pa(tmp_db, c) == (None, None)
    assert calls == [["TB\nSB"]]


def test_stamp_marks_restored_story_selected_so_crossdedupe_sees_it(tmp_db, monkeypatch):
    from lib.db import PublishedArticle
    _fake_embed(monkeypatch)
    a = _insert(tmp_db, url="https://a.com/1", selected=0)
    b = _insert(tmp_db, url="https://a.com/2", selected=0)
    stamp_edition(tmp_db, [a], "2026-11-14T12:00:00", "2026-11-15T09:00:00")
    with sqlite3.connect(tmp_db) as conn:
        assert dict(conn.execute("SELECT id, selected FROM published_articles")) == {a: 1, b: 0}
        seen = PublishedArticle.recent(conn, datetime(2026, 11, 14))
    assert [r.id for r in seen] == [a]


def test_stamp_rerun_releases_cut_rows(tmp_db, monkeypatch):
    _fake_embed(monkeypatch)
    ids = [_insert(tmp_db, url=f"https://a.com/{i}") for i in (1, 2, 3)]
    old = _insert(tmp_db, url="https://a.com/old", published_at="2026-11-14T09:00:00")
    ws = "2026-11-14T12:00:00"
    stamp_edition(tmp_db, ids, ws, "2026-11-15T09:00:00", pool_ids=ids)
    late = _insert(tmp_db, url="https://a.com/late", published_at="2026-11-15T15:00:00")
    res = stamp_edition(tmp_db, ids[:2], ws, "2026-11-15T09:30:00", pool_ids=ids)
    assert res["stamped"] == 2 and res["released"] == 1
    assert _pa(tmp_db, late)[0] == "2026-11-15T15:00:00"  # not in the pool: untouched
    assert _pa(tmp_db, ids[2])[0] is None
    assert _pa(tmp_db, ids[0])[0] == _pa(tmp_db, ids[1])[0] == "2026-11-15T09:30:00"
    assert _pa(tmp_db, old)[0] == "2026-11-14T09:00:00"


def test_stamp_without_pool_never_releases(tmp_db, monkeypatch):
    _fake_embed(monkeypatch)
    a = _insert(tmp_db, url="https://a.com/1", published_at="2026-11-15T09:00:00")
    b = _insert(tmp_db, url="https://a.com/2")
    res = stamp_edition(tmp_db, [b], "2026-11-14T12:00:00", "2026-11-15T09:30:00")
    assert res["released"] == 0 and _pa(tmp_db, a)[0] == "2026-11-15T09:00:00"


def test_embed_missing_published_skips_existing(tmp_db, monkeypatch):
    _fake_embed(monkeypatch)
    a = _insert(tmp_db, url="https://a.com/1", embedding="[9]")
    b = _insert(tmp_db, url="https://a.com/2")
    with sqlite3.connect(tmp_db) as conn:
        assert embed_missing_published(conn, [a, b]) == 1
        assert embed_missing_published(conn, []) == 0
    assert _pa(tmp_db, a)[1] == "[9]"


def test_apply_edit_reads_issue_loop_dirs(tmp_path, tmp_db, monkeypatch):
    _fake_embed(monkeypatch)
    a = _insert(tmp_db, url="https://a.com/1")
    b = _insert(tmp_db, url="https://a.com/2")
    run_dir = tmp_path / "runs" / "x"
    (run_dir / "edition-issue-batches").mkdir(parents=True)
    (run_dir / "edition-issue-results").mkdir(parents=True)
    (run_dir / "edition-issue-batches" / "batch-000.json").write_text(json.dumps(
        {"ids": [a, b], "kicker_count": 3, "kind": "edition-issue-loop"}))
    result = {"subtitle": "Sub", "subtitle_alts": list("abcde"),
              "clusters": [{**T, "cat": "Alpha", "items": [_item(a), _item(b)]}],
              "notes": [], "iterations": 1, "scores": [8.0], "feedbacks": [""],
              "accepted": True}
    (run_dir / "edition-issue-results" / "batch-000.json").write_text(json.dumps(result))
    (run_dir / "merge.json").write_text(json.dumps(
        {"duplicates": [{"ids": [a, b], "reason": "same"}]}))
    path, stats, st = apply_edit(
        run_dir, tmp_db, tmp_path / "out", now=datetime(2026, 11, 15, 9, 0, 0),
        images=False, batches="edition-issue-batches", results="edition-issue-results",
        window_start_iso="2026-11-14T12:00:00", merge_notes=False)
    md = path.read_text()
    assert stats is None and st == {"stamped": 2, "released": 0, "embedded": 2}
    assert "- Cut" not in md and "Possible duplicate" not in md
    assert _pa(tmp_db, a)[0] == "2026-11-15T09:00:00"


def test_apply_edit_looks_up_urls_strips_tracking_and_places_images(tmp_db, tmp_path, monkeypatch):
    import lib.edition as edition_mod
    a = _insert(tmp_db, url="https://a.com/1?utm_source=n")
    b = _insert(tmp_db, url="https://b.com/2")
    run_dir, out_dir = tmp_path / "runs" / "x", tmp_path / "out"
    for d in ("edition-issue-batches", "edition-issue-results"):
        (run_dir / d).mkdir(parents=True)
    (run_dir / "edition-issue-batches" / "batch-000.json").write_text(
        json.dumps({"ids": [a, b], "kicker_count": 3}))
    (run_dir / "edition-issue-results" / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub", "subtitle_alts": list("abcde"), "notes": [],
         "clusters": [{**T, "cat": "Beta", "items": [_item(b)]},
                      {**T, "cat": "Alpha", "items": [_item(a)]}]}))
    img = tmp_path / "download" / "edition-images" / "abc.jpg"
    monkeypatch.setattr(edition_mod, "fetch_item_images",
                        lambda urls, cache_dir: {a: (img, ""), b: (None, "fetch failed")})
    now = datetime(2026, 11, 15, 9, 0, 0)
    path, stats, _ = apply_edit(run_dir, tmp_db, out_dir, now=now, image_dir=img.parent)
    md = path.read_text()
    assert path.name == "edition-2026-11-15-090000.md"
    assert (out_dir / "latest-edition.md").resolve() == path.resolve()
    assert stats == {"with": 1, "total": 2}
    assert "![](../download/edition-images/abc.jpg)" in md
    assert "- No image: fetch failed" in md
    assert md.index("https://b.com/2") < md.index("https://a.com/1)")
    assert "utm_source" not in md and "# AI Reading for Sunday November 15" in md


# ── the issue edit may bench stories (max_items) ─────────────────────────────

def _trim(kept, benched, *, max_items=2, pinned=(), ids=None):
    """validate_issue errors for an issue keeping `kept` and benching `benched`."""
    issue = {"subtitle": "S", "subtitle_alts": list("abcde"), "notes": [],
             "clusters": [{**T, "cat": "A", "items": [_item(i) for i in kept]}],
             "benched": [{**_item(i), "cat": "A", "reason": "Regional"} for i in benched]}
    batch = {"ids": ids or sorted({*kept, *benched}), "kicker_count": 3,
             "max_items": max_items, "pinned_ids": list(pinned)}
    if max_items is None:
        del batch["max_items"]
    return validate_issue(issue, batch)[0]


def test_bench_exact_surplus_is_valid():
    assert _trim([1, 2], [3]) == []
    assert _trim([1, 2], []) == []


@pytest.mark.parametrize("kept,benched,kw,expect", [
    ([1, 2, 3], [], {}, "over the limit of 2"),
    ([1], [2, 3], {}, "keep exactly 2"),
    ([1], [2], {}, "keep exactly 2"),
    ([1, 2], [2], {}, "duplicate ids"),
    ([1, 2], [], {"ids": [1, 2, 3]}, "missing ids"),
    ([1, 2], [3], {"pinned": [3]}, "added by hand"),
    ([1, 2], [3], {"max_items": None}, "takes no benched"),
])
def test_bench_rules(kept, benched, kw, expect):
    assert any(expect in e for e in _trim(kept, benched, **kw))


def test_hand_added_stories_may_exceed_the_limit():
    assert _trim([1, 2, 3], [4], pinned=[1, 2, 3]) == []
    assert any("over the limit of 3" in e for e in _trim([1, 2, 3, 4], [], pinned=[1, 2, 3]))


def test_bench_needs_a_reason_and_clusters_need_items():
    issue = {"subtitle": "S", "subtitle_alts": list("abcde"),
             "clusters": [{**T, "cat": "A", "items": [_item(1)]}, {**T, "cat": "B", "items": []}],
             "benched": [{**_item(2), "cat": "A", "reason": " "}]}
    errors = validate_issue(issue, {"ids": [1, 2], "kicker_count": 3, "max_items": 1})[0]
    assert "id 2: benched without a reason" in errors
    assert "cluster 1: no items" in errors


def test_apply_edit_renders_and_stamps_only_kept_stories(tmp_db, tmp_path, monkeypatch):
    _fake_embed(monkeypatch)
    a = _insert(tmp_db, url="https://a.com/1")
    b = _insert(tmp_db, url="https://a.com/2", published_at="2026-11-15T08:00:00")
    run_dir = tmp_path / "runs" / "x"
    for d in ("edition-issue-batches", "edition-issue-results"):
        (run_dir / d).mkdir(parents=True)
    (run_dir / "edition-issue-batches" / "batch-000.json").write_text(
        json.dumps({"ids": [a, b], "kicker_count": 3, "max_items": 1, "pinned_ids": []}))
    (run_dir / "edition-issue-results" / "batch-000.json").write_text(json.dumps(
        {"subtitle": "Sub", "subtitle_alts": list("abcde"), "notes": [],
         "clusters": [{**T, "cat": "A", "items": [_item(a)]}],
         "benched": [{**_item(b), "cat": "A", "reason": "Regional"}]}))
    path, _, st = apply_edit(run_dir, tmp_db, tmp_path / "out", images=False,
                             now=datetime(2026, 11, 15, 9), pool_ids=[a, b],
                             window_start_iso="2026-11-14T12:00:00")
    assert "a.com/1" in path.read_text() and "a.com/2" not in path.read_text()
    assert (st["stamped"], st["released"]) == (1, 1) and _pa(tmp_db, b)[0] is None
