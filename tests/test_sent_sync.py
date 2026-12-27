"""lib.sent_sync: make published_at match the beehiiv issues actually sent."""
import json
import sqlite3
from datetime import datetime

import pytest
from click.testing import CliRunner

from lib import edition
from lib.db import init_db
from lib.sent_sync import not_sent_reason, sync_sent, sync_status, url_key, write_sent_record

ED = "2026-12-20T10:27:56"       # edition render stamp
OLD = "2026-12-19T08:37:17"      # the previous edition
SENT = "2026-12-20T17:43:34Z"    # beehiiv scheduled_at (UTC)


@pytest.fixture(autouse=True)
def _embed(monkeypatch):
    monkeypatch.setattr(edition, "embed_texts", lambda ts: [[1.0] for _ in ts])


@pytest.fixture(autouse=True)
def _tz(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    import time
    time.tzset()


@pytest.fixture
def db(tmp_db):
    init_db(tmp_db)
    return tmp_db


def _row(db, url, pub=None, selected=1, session="2026-12-20-07-00-09"):
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO published_articles(session_id,url,title,short_summary,published_at,selected)"
                  " VALUES(?,?,'t','s',?,?)", (session, url, pub, selected))


def _get(db, url):
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        r = c.execute("SELECT * FROM published_articles WHERE url=?", (url,)).fetchone()
        return dict(r) if r else None


def _para(url, text="Kick: Some story happened today", source="Src"):
    return {"type": "paragraph", "text": f"{text} - {source}",
            "runs": [{"text": text, "href": url, "italic": False, "bold": False},
                     {"text": " - ", "href": None, "italic": False, "bold": False},
                     {"text": source, "href": None, "italic": True, "bold": False}]}


def _dump(*urls, sent=SENT, extra=()):
    blocks = [{"type": "heading", "level": 1, "text": "Head", "runs": []}]
    blocks += [_para(u) for u in urls] + list(extra)
    return {"version": 1, "kind": "sent", "posts": [
        {"post_id8": "b783e3dc", "title": "AI Reading for Sunday December 20", "sent_at": sent, "blocks": blocks}]}


U = [f"https://ex.com/{i}" for i in range(6)]


def _edition(db):
    for u in U[:4]:
        _row(db, u, ED)


def test_clears_rendered_but_not_sent_and_keeps_sent(db):
    _edition(db)
    _row(db, "https://other.com/x", OLD)
    res = sync_sent(db, _dump(*U[:3]), write=True)
    p = res["posts"][0]
    assert p["edition"] == ED and p["cleared"] == 1
    assert _get(db, U[3])["published_at"] is None
    assert all(_get(db, u)["published_at"] == ED for u in U[:3])
    assert _get(db, "https://other.com/x")["published_at"] == OLD


def test_stamps_sent_rows_that_were_unstamped_or_unselected(db):
    _edition(db)
    _row(db, U[4], None)
    _row(db, U[5], None, selected=0)
    sync_sent(db, _dump(*U[:3], U[4], U[5]), write=True)
    assert _get(db, U[4])["published_at"] == ED
    r = _get(db, U[5])
    assert r["published_at"] == ED and r["selected"] == 1


def test_inserts_hand_added_story_as_manual_row(db):
    _edition(db)
    _row(db, U[4], ED, session="2026-12-19-18-00-10")
    new = "https://added.com/story"
    sync_sent(db, _dump(*U[:3], new), write=True)
    r = _get(db, new)
    assert r["manual"] == 1 and r["selected"] == 1 and r["published_at"] == ED
    assert r["short_summary"] == "Some story happened today" and r["site_name"] == "Src"
    assert r["session_id"] == "2026-12-20-07-00-09"   # the edition's main session
    assert r["embedding"] is not None


def test_matches_through_tracking_params(db):
    _edition(db)
    sync_sent(db, _dump(*(u + "?utm_source=skynet" for u in U[:4])), write=True)
    assert all(_get(db, u)["published_at"] == ED for u in U[:4])
    assert url_key("https://a.com/x (y)?utm_medium=email") == "https://a.com/x%20%28y%29"


def test_earlier_edition_keeps_its_stamp(db):
    _edition(db)
    _row(db, U[4], OLD)
    sync_sent(db, _dump(*U[:4], U[4]), write=True)
    assert _get(db, U[4])["published_at"] == OLD


def test_dry_run_writes_nothing_and_rerun_is_a_noop(db):
    _edition(db)
    d = _dump(*U[:2], "https://added.com/s")
    dry = sync_sent(db, d, write=False)["posts"][0]
    assert (dry["cleared"], dry["inserted"]) == (2, 1)
    assert _get(db, U[3])["published_at"] == ED and _get(db, "https://added.com/s") is None
    sync_sent(db, d, write=True)
    again = sync_sent(db, d, write=True)["posts"][0]
    assert (again["cleared"], again["stamped"], again["inserted"]) == (0, 0, 0)


def test_no_matching_edition_stamps_send_time_and_clears_nothing(db):
    _edition(db)
    res = sync_sent(db, _dump(U[0], "https://n.com/1", "https://n.com/2"), write=True)["posts"][0]
    assert res["edition"] is None and res["cleared"] == 0
    assert _get(db, "https://n.com/1")["published_at"] == "2026-12-20T12:43:34"   # local time
    assert _get(db, U[0])["published_at"] == ED   # already stamped earlier: kept


def test_footer_and_image_links_are_not_stories(db):
    _edition(db)
    foot = {"type": "paragraph", "text": "Follow the latest AI headlines via druce.ai on Bluesky",
            "runs": [{"text": "Follow the latest AI headlines via druce.ai on Bluesky",
                      "href": "https://bsky.app/profile/druce.ai", "italic": False, "bold": False}]}
    res = sync_sent(db, _dump(*U[:4], extra=[foot]), write=True)["posts"][0]
    assert res["inserted"] == 0 and _get(db, "https://bsky.app/profile/druce.ai") is None


def test_cli_dry_run_and_yes(db, tmp_path):
    from lib.steps.edition import cli
    _edition(db)
    p = tmp_path / "sent.json"
    p.write_text(json.dumps(_dump(*U[:3])))
    r = CliRunner().invoke(cli, ["--sync-sent", "--sent-dump", str(p), "--db", db])
    assert r.exit_code == 0, r.output
    assert "dry run" in r.output.lower() and _get(db, U[3])["published_at"] == ED
    r = CliRunner().invoke(cli, ["--sync-sent", "--sent-dump", str(p), "--db", db, "--yes"])
    assert r.exit_code == 0, r.output
    assert _get(db, U[3])["published_at"] is None


# ── final_headline / final_order (read by bsky_share_v3) ─────────────────

def _post(*paras, sent=SENT, pid="b783e3dc"):
    blocks = [{"type": "heading", "level": 1, "text": "Head", "runs": []}] + list(paras)
    return {"post_id8": pid, "title": "AI Reading", "sent_at": sent, "blocks": blocks}


def test_sync_writes_final_headline_and_order(db):
    _edition(db)
    res = sync_sent(db, _dump(U[1], U[0]), write=True)["posts"][0]
    assert _get(db, U[1])["final_headline"] == "Kick: Some story happened today"
    assert (_get(db, U[1])["final_order"], _get(db, U[0])["final_order"]) == (1, 2)
    assert res["headlines"] == 2


def test_sync_final_headline_for_inserted_row(db):
    _edition(db)
    sync_sent(db, _dump(*U[:3], "https://added.com/s"), write=True)
    r = _get(db, "https://added.com/s")
    assert (r["final_headline"], r["final_order"]) == ("Kick: Some story happened today", 4)


def test_sync_final_headline_no_kicker(db):
    _edition(db)
    d = {"posts": [_post(*[_para(u) for u in U[:3]], _para(U[3], text="Plain headline here"))]}
    sync_sent(db, d, write=True)
    assert _get(db, U[3])["final_headline"] == "Plain headline here"


def test_sync_order_skips_footer_and_duplicate_links(db):
    _edition(db)
    foot = {"type": "paragraph", "text": "Follow us",
            "runs": [{"text": "Follow us", "href": "https://bsky.app/profile/druce.ai",
                      "italic": False, "bold": False}]}
    d = {"posts": [_post(_para(U[0]), foot, _para(U[0]), _para(U[1]), _para(U[2]))]}
    sync_sent(db, d, write=True)
    assert [_get(db, u)["final_order"] for u in U[:3]] == [1, 2, 3]


def test_sync_dry_run_writes_no_headlines(db):
    _edition(db)
    res = sync_sent(db, _dump(*U[:3]), write=False)["posts"][0]
    assert _get(db, U[0])["final_headline"] is None and res["headlines"] == 3


def test_sync_rerun_leaves_headlines_alone(db):
    _edition(db)
    d = _dump(*U[:3])
    sync_sent(db, d, write=True)
    assert sync_sent(db, d, write=True)["posts"][0]["headlines"] == 0
    assert _get(db, U[0])["final_headline"] == "Kick: Some story happened today"


def test_sync_later_issue_headline_wins(db):
    _edition(db)
    old = _post(*[_para(u, text="Old: first wording") for u in U[:4]],
                sent="2026-12-19T17:00:00Z", pid="aaaaaaaa")
    new = _post(*[_para(u, text="New: final wording") for u in U[:4]])
    sync_sent(db, {"posts": [new, old]}, write=True)   # sorted oldest first internally
    assert _get(db, U[0])["final_headline"] == "New: final wording"


def test_sync_never_touches_bsky_or_x_columns(db):
    _edition(db)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE published_articles SET bsky_status='posted', x_status='failed' WHERE url=?",
                  (U[0],))
    sync_sent(db, _dump(*U[:3]), write=True)
    r = _get(db, U[0])
    assert (r["bsky_status"], r["x_status"]) == ("posted", "failed")


def test_cli_reports_headlines(db, tmp_path):
    from lib.steps.edition import cli
    _edition(db)
    p = tmp_path / "sent.json"
    p.write_text(json.dumps(_dump(*U[:3])))
    r = CliRunner().invoke(cli, ["--sync-sent", "--sent-dump", str(p), "--db", db, "--yes"])
    assert r.exit_code == 0, r.output
    assert "set 3 headlines" in r.output


# ── "today's issue went out" (--sync-sent --today) ───────────────────────




NOW = datetime(2026, 12, 20, 13, 0)   # SENT is 12:43:34 local


def test_todays_issue_in_the_dump_passes(db):
    _edition(db)
    assert not_sent_reason(db, _dump(*U[:3]), NOW) is None


def test_yesterdays_issue_alone_is_not_enough(db):
    _edition(db)
    for i in range(3):
        _row(db, f"https://old.com/{i}", OLD)
    dump = _dump(*[f"https://old.com/{i}" for i in range(3)], sent="2026-12-19T17:00:00Z")
    assert "no issue sent today" in not_sent_reason(db, dump, NOW)
    assert "no issue sent today" in not_sent_reason(db, {"posts": []}, NOW)


def test_another_post_sent_today_is_not_the_issue(db):
    _edition(db)
    why = not_sent_reason(db, _dump("https://roundup.com/1", "https://roundup.com/2"), NOW)
    assert ED in why


def test_sent_before_midnight_and_synced_after(db):
    _row(db, U[0], "2026-12-20T22:00:00")
    dump = _dump(U[0], sent="2026-12-21T04:50:00Z")   # 23:50 local
    assert not_sent_reason(db, dump, datetime(2026, 12, 21, 0, 30)) is None
    assert not_sent_reason(db, dump, datetime(2026, 12, 21, 13, 0)) is not None


def test_an_edition_past_the_posting_window_does_not_block(db):
    _row(db, "https://old.com/1", "2026-12-15T09:00:00")
    assert not_sent_reason(db, _dump("https://byhand.com/1"), NOW) is None


def test_rerun_after_an_unmatched_issue_was_synced(db):
    dump = _dump("https://byhand.com/1", "https://byhand.com/2")
    sync_sent(db, dump, write=True)
    assert not_sent_reason(db, dump, NOW) is None


def test_cli_today_stops_before_writing(db, tmp_path):
    from lib.steps.edition import cli
    _edition(db)
    p = tmp_path / "sent.json"
    p.write_text(json.dumps(_dump(*U[:3])))   # sent long before the test runs
    r = CliRunner().invoke(cli, ["--sync-sent", "--today", "--yes", "--sent-dump", str(p), "--db", db])
    assert r.exit_code == 1 and "no issue sent today" in r.output
    assert _get(db, U[3])["published_at"] == ED and _get(db, U[0])["final_headline"] is None


def test_cli_today_needs_sync_sent(db):
    from lib.steps.edition import cli
    assert CliRunner().invoke(cli, ["--sync-status", "--today", "--db", db]).exit_code == 2


# ── sent.json and --sync-status ──────────────────────────────────────────

FOLDER = "2026-12-20-102756"   # ED in the folder's format


def _folder(out):
    d = out / "editions" / FOLDER
    d.mkdir(parents=True)
    return d


def test_sync_adds_sent_json_to_the_issue_folder(db, tmp_path):
    _edition(db)
    d = _folder(tmp_path)
    dump = _dump(*U[:3])
    assert sync_sent(db, dump, write=False, out_dir=tmp_path)["posts"][0]["record"] is None
    assert not (d / "sent.json").exists()
    res = sync_sent(db, dump, write=True, out_dir=tmp_path)["posts"][0]
    assert res["record"] == d / "sent.json"
    rec = json.loads((d / "sent.json").read_text())
    assert rec["title"] == "AI Reading for Sunday December 20" and rec["sent_at"] == "2026-12-20T12:43:34"
    assert [s["title"] for s in rec["sections"]] == ["Head"]
    assert rec["sections"][0]["items"][1] == {
        "order": 2, "kicker": "Kick", "summary": "Some story happened today", "source": "Src", "url": U[1]}
    assert rec["blocks"] == dump["posts"][0]["blocks"]


def test_issue_without_a_folder_gets_no_sent_json(db, tmp_path):
    _edition(db)
    assert sync_sent(db, _dump(*U[:3]), write=True, out_dir=tmp_path)["posts"][0]["record"] is None
    assert not (tmp_path / "editions").exists()
    assert write_sent_record(tmp_path, ED, _dump(U[0])["posts"][0]) is None


def test_sync_status_from_the_folder(db, tmp_path):
    _edition(db)
    d = _folder(tmp_path)
    with sqlite3.connect(db) as c:   # headlines left over from an earlier issue don't count
        c.execute("UPDATE published_articles SET final_headline='Old: x'")
    assert sync_status(db, tmp_path) == {"stamp": ED, "synced": False}
    (d / "sent.json").write_text("{}")
    assert sync_status(db, tmp_path) == {"stamp": ED, "synced": True}


def test_sync_status_of_an_issue_from_before_the_folders(db, tmp_path):
    _edition(db)
    assert sync_status(db, tmp_path)["synced"] is False
    sync_sent(db, _dump(*U[:3]), write=True)
    assert sync_status(db, tmp_path) == {"stamp": ED, "synced": True}


def test_sync_status_with_nothing_published(db, tmp_path):
    assert sync_status(db, tmp_path) == {"stamp": None, "synced": True}


def test_cli_sync_status(db, tmp_path, monkeypatch):
    import lib.steps.edition as step
    monkeypatch.setattr(step, "_OUT", tmp_path)
    _edition(db)
    r = CliRunner().invoke(step.cli, ["--sync-status", "--db", db])
    assert r.exit_code == 0 and f"NOT SYNCED: the last issue ({ED})" in r.output
    sync_sent(db, _dump(*U[:3]), write=True)
    r = CliRunner().invoke(step.cli, ["--sync-status", "--db", db])
    assert r.exit_code == 0 and r.output.startswith("SYNCED")


def test_a_special_post_today_does_not_stand_in_for_todays_issue(db):
    """Yesterday's edition was sent yesterday; only an unrelated post went out today."""
    for i in range(3):
        _row(db, f"https://y.com/{i}", "2026-12-19T09:00:00")
    dump = _dump(*[f"https://y.com/{i}" for i in range(3)], sent="2026-12-19T15:00:00Z")
    dump["posts"] += _dump("https://sponsor.com/a", "https://sponsor.com/b")["posts"]
    assert "2026-12-19T09:00:00" in not_sent_reason(db, dump, datetime(2026, 12, 20, 13, 0))


def test_cli_sync_mentions_a_running_poster(db, tmp_path, monkeypatch):
    import lib.steps.edition as step
    monkeypatch.setattr(step, "_OUT", tmp_path)
    _edition(db)
    p = tmp_path / "sent.json"
    p.write_text(json.dumps(_dump(*U[:3])))
    args = ["--sync-sent", "--yes", "--sent-dump", str(p), "--db", db]
    assert "poster" not in CliRunner().invoke(step.cli, args).output
    monkeypatch.setattr(step, "lock_holder", lambda d: 4242)
    assert "poster is running (pid 4242)" in CliRunner().invoke(step.cli, args).output
