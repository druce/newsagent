"""lib.sent_sync: make published_at match the beehiiv issues actually sent."""
import json
import sqlite3

import pytest
from click.testing import CliRunner

from lib import edition
from lib.db import init_db
from lib.sent_sync import sync_sent, url_key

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
