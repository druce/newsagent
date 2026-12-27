"""Tests for lib/issue_lint.py: automatic style fixes and leftover flags on an edition issue."""
import copy
import json

import pytest

from lib.check import lint
from lib.issue_lint import AUTO_KINDS, autofix, issue_to_dump, leftovers, live_flag, split_flag

URL = "https://ex.com/a"


def _item(i=1, **kw):
    return {"id": i, "kicker": "Chip shot", "summary": "Nvidia ships a new chip to nine buyers in Ohio",
            "source": "Reuters", "alt_kickers": ["One", "Two"], "flag": None, **kw}


def _issue(*items, title="Gray market gold rush", subtitle="Born to be wild", **kw):
    return {"subtitle": subtitle, "subtitle_alts": ["Alt sub"],
            "clusters": [{"cat": "Chips", "title": title, "title_alts": ["Alt title"],
                          "items": list(items) or [_item()]}], **kw}


def _fix(field, text):
    issue, _, fixes = autofix(_issue(_item(**{field: text})), {1: URL})
    return issue["clusters"][0]["items"][0][field], fixes


@pytest.mark.parametrize("before,after", [
    ("Meta’s “open” model ships", "Meta's \"open\" model ships"),
    ("The U.S. and U.K. sign an A.I. pact", "The US and UK sign an AI pact"),
    ("Nvidia raises $40b and $150M", "Nvidia raises $40 billion and $150 million"),
    ("Prices rise 12.5 percent", "Prices rise 12.5%"),
    ("A vote is set for October 14 and Sep 3", "A vote is set for Oct. 14 and Sept. 3"),
    ("Costs rise 100–150% a year", "Costs rise 100-150% a year"),
    ("Meta  ships   a model", "Meta ships a model"),
    ("Banks analyse data centres in grey zones", "Banks analyze data centers in gray zones"),
    ("Defence firms buy drones", "Defense firms buy drones"),  # sentence start: not a name
    ("OpenAI ships a model.", "OpenAI ships a model"),
    ("Greyhound races return", "Greyhound races return"),
    ("Meta says it paused... and waits...", "Meta says it paused... and waits..."),
    ("Suit names Example Inc.", "Suit names Example Inc."),
])
def test_summary_fixes(before, after):
    got, fixes = _fix("summary", before)
    assert got == after
    assert bool(fixes) == (before != after)


@pytest.mark.parametrize("kicker", [
    "Bye bye", "Grey's anatomy", "The 7 percent solution", "Born in the U.S.A.",
    "Remember, remember the November 5", "Improv—OH GOD", "Colour me surprised"])
def test_jokes_in_kickers_are_left_alone(kicker):
    assert _fix("kicker", kicker) == (kicker, [])


def test_safe_fixes_do_reach_kickers_titles_subtitle_and_alternates():
    issue, _, fixes = autofix(
        _issue(_item(kicker="It’s  $5b", alt_kickers=["Don’t", "Two"]),
               title="Who’s there.", subtitle="It’s A.I."), {1: URL})
    it, c = issue["clusters"][0]["items"][0], issue["clusters"][0]
    assert it["kicker"] == "It's $5 billion" and it["alt_kickers"] == ["Don't", "Two"]
    assert c["title"] == "Who's there" and issue["subtitle"] == "It's AI"
    assert {f["where"] for f in fixes} == {"kicker", "alt kicker", "title", "subtitle"}


def test_title_keeps_question_mark_and_ellipsis():
    for t in ("Who regulates the watchmen?", "And then..."):
        assert autofix(_issue(title=t), {1: URL})[0]["clusters"][0]["title"] == t


def test_british_name_is_flagged_not_changed():
    text = "UK Ministry of Defence and Labour back an AI test"
    assert _fix("summary", text) == (text, [])
    keys = [f["text"] for f in leftovers(_issue(_item(summary=text)), {1: URL})]
    assert any("Defence" in t for t in keys) and any("Labour" in t for t in keys)


def test_source_label_and_tracking_params():
    issue, urls, fixes = autofix(_issue(_item(source=" theregister ")), {1: URL + "?utm_source=x&id=2"})
    assert issue["clusters"][0]["items"][0]["source"] == "The Register"
    assert urls == {1: URL + "?id=2"}
    assert {"id": 1, "where": "link", "kind": "tracking_params", "old": URL + "?utm_source=x&id=2",
            "new": URL + "?id=2"} in fixes


def test_benched_items_are_fixed_too_and_input_is_not_mutated():
    issue = _issue(benched=[_item(2, summary="It’s out", cat="Chips", reason="Regional")])
    before = copy.deepcopy(issue)
    out, _, fixes = autofix(issue, {1: URL, 2: URL + "b"})
    assert issue == before and out["benched"][0]["summary"] == "It's out"
    assert fixes[0]["id"] == 2 and (fixes[0]["old"], fixes[0]["new"]) == ("It’s out", "It's out")


def test_second_run_changes_nothing():
    messy = _issue(_item(summary="The U.S. “A.I.” plan costs $40b, 5 percent more, by August 5."),
                   title="It’s on.")
    once, urls, fixes = autofix(messy, {1: URL + "?utm_medium=x"})
    assert fixes and autofix(once, urls) == (once, urls, [])


def test_check_finds_nothing_left_from_the_automatic_list():
    items = [_item(1, summary="The U.S. “A.I.” plan costs $40b, 5 percent more, by August 5."),
             _item(2, source="BBC", kicker="Don’t  look"),
             _item(3, summary="Costs of data centres rise 5–10 percent")]
    out, urls, _ = autofix(_issue(*items, title="It’s on."),
                           {1: URL + "?utm_medium=x", 2: URL + "2", 3: URL + "3"})
    left = [f for f in lint(issue_to_dump(out, urls), db_path=None)["findings"]
            if f["kind"] in AUTO_KINDS and f["where"] in ("summary", "label", "link")]
    assert left == []


# ── leftovers ────────────────────────────────────────────────────────────────

def test_leftovers_point_at_items_and_skip_layout_findings():
    long = " ".join(["word"] * 31)
    issue = {**_issue(), "clusters": [
        {"cat": "A", "title": "Gray market gold rush", "title_alts": [], "items": [_item(7)]},
        {"cat": "B", "title": "One", "title_alts": [],
         "items": [_item(9, kicker="Bye bye"), _item(8, summary=long)]}]}
    got = leftovers(issue, {7: URL, 8: URL + "8", 9: URL + "9"})
    by = {(f["id"], f["kind"]) for f in got}
    assert (8, "summary_length") in by and (9, "typo") in by
    assert not any(f["id"] == 7 for f in got)
    assert [f["section"] for f in got if f["kind"] == "headline_length"] == [1]
    kinds = {f["kind"] for f in got}
    assert not kinds & {"missing_image", "footer", "content_break", "subject", "title", "preview"}


def test_leftover_keys_are_stable_and_change_with_the_text():
    a = leftovers(_issue(_item(kicker="Bye bye")), {1: URL})
    b = leftovers(_issue(_item(0, kicker="Fine"), _item(kicker="Bye bye")), {0: URL + "0", 1: URL})
    c = leftovers(_issue(_item(kicker="No no")), {1: URL})
    assert a[0]["key"] == b[0]["key"] != c[0]["key"]


def test_leftover_text_names_stories_not_numbers():
    issue = _issue(_item(1), _item(2, kicker="Same link"))
    text = next(f["text"] for f in leftovers(issue, {1: URL, 2: URL}) if f["kind"] == "duplicate_link")
    assert "Chip shot" in text and "#1" not in text


def test_kicker_with_colon_brackets_and_markup():
    issue = _issue(_item(kicker='Alien: [sic] <b>"x"</b>'), _item(2, kicker=""))
    d = issue_to_dump(issue, {1: URL, 2: URL + "2"})
    texts = [b["runs"][0]["text"] for b in d["blocks"] if b.get("runs") and b["runs"][0].get("href")]
    assert texts[0].startswith('Alien: [sic] <b>"x"</b>: Nvidia')
    assert texts[1].startswith("Nvidia ships")
    assert {f["id"] for f in leftovers(issue, {1: URL, 2: URL + "2"})} <= {1, 2, None}


# ── the issue agent's own flags ──────────────────────────────────────────────

@pytest.mark.parametrize("flag,want", [
    (None, (None, None)), ("", (None, None)),
    ('possible duplicate of "Board stiff"', ("duplicate", "Board stiff")),
    ('possible duplicate of "Full-duplex, half-privacy" (same launch)',
     ("duplicate", "Full-duplex, half-privacy")),
    ("weak: rating 2.6", ("cut", None)),
    ("Weak hook", ("cut", None)),
    ("§5: opinion essay", ("cut", None)),
    ("Vendor PR: launch without a hook", ("cut", None)),
    ("Small round: $8 million seed", ("cut", None)),
    ("Paper, no hook: medical study", ("cut", None)),
    ("Already run: Dec. 22", ("cut", None)),
    ("no content: summary from headline only", ("problem", None)),
    ("§5: think piece off the theme; source label 'MIT' is ambiguous, verify publication",
     ("problem", None)),
    ("quote may be misattributed", ("problem", None)),
])
def test_split_flag(flag, want):
    assert split_flag(flag) == want


def test_live_flag():
    dup = 'possible duplicate of "Board stiff"'
    assert live_flag(dup, partner_kept=True) == dup
    assert live_flag(dup, partner_kept=False) is None
    assert live_flag(dup, partner_kept=None) == dup  # partner not found: keep the warning
    assert live_flag("weak: rating 2", None) is None
    assert live_flag("§5: essay; source label is ambiguous, verify", None) == \
        "source label is ambiguous, verify"
    assert live_flag("no content: summary from headline only", None).startswith("no content")
