"""lib/steps/bsky_share_v3.py — post the sent issue's final headlines to Bluesky + X (Buffer)."""
import sqlite3
from datetime import datetime, timedelta

import httpx
import pytest
from click.testing import CliRunner

import lib.steps.bsky_share_v3 as v3
from lib.buffer_api import BufferError, BufferRateLimited
from lib.db import init_db

SINCE = "2026-01-01T00:00:00"
X = {"api_key": "K", "channel_id": "C"}
_n = 0


def _ago(h):
    return (datetime.now() - timedelta(hours=h)).isoformat(timespec="seconds")


def _insert(db, **cols) -> int:
    global _n
    init_db(db)
    _n += 1
    row = {"session_id": "s", "url": f"https://ex.com/{_n}", "title": f"T{_n}",
           "short_summary": f"S{_n}", "selected": 1, "rating": 1.0,
           "final_headline": f"Kick: H{_n}", "final_order": _n, "published_at": _ago(2)}
    row.update(cols)
    with sqlite3.connect(db) as c:
        return c.execute(f"INSERT INTO published_articles ({', '.join(row)}) "
                         f"VALUES ({', '.join('?' for _ in row)})", tuple(row.values())).lastrowid


def _row(db, rid):
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        return dict(c.execute("SELECT * FROM published_articles WHERE id=?", (rid,)).fetchone())


@pytest.fixture
def posts(monkeypatch):
    calls = []

    def fake(session, item, image_dir):
        calls.append(item)
        return f"at://x/{len(calls)}"
    monkeypatch.setattr(v3, "post_item", fake)
    return calls


@pytest.fixture
def xposts(monkeypatch):
    calls = []

    def fake(text, *, api_key, channel_id, client=None):
        calls.append(text)
        return f"buf{len(calls)}"
    monkeypatch.setattr(v3, "buffer_post", fake)
    return calls


@pytest.fixture
def cli_env(monkeypatch):
    rec = {"logins": 0, "sleeps": []}
    monkeypatch.setenv("BSKY_USERNAME", "u")
    monkeypatch.setenv("BSKY_SECRET", "s")
    monkeypatch.setenv("BUFFER_API_KEY", "K")
    monkeypatch.setenv("BUFFER_CHANNEL_ID", "C")

    def login(user, secret):
        rec["logins"] += 1
        return {"accessJwt": "j", "did": "d"}
    monkeypatch.setattr(v3, "bsky_login", login)
    monkeypatch.setattr(v3.time, "sleep", lambda s: rec["sleeps"].append(s))
    return rec


def test_post_next_posts_final_headline_in_order(tmp_db, posts, xposts):
    a = _insert(tmp_db, final_order=2, final_headline="Second: b", rating=9.0)
    b = _insert(tmp_db, final_order=1, final_headline="First: a", rating=0.0)
    assert v3.post_next(tmp_db, SINCE, {}, x=X)["id"] == b
    assert v3.post_next(tmp_db, SINCE, {}, x=X)["id"] == a
    assert v3.post_next(tmp_db, SINCE, {}, x=X) is None
    assert [p["title"] for p in posts] == ["First: a", "Second: b"]
    r = _row(tmp_db, b)
    assert (r["bsky_status"], r["bsky_uri"], r["x_status"], r["x_id"]) == \
        ("posted", "at://x/1", "posted", "buf1")


def test_post_next_posts_to_x_with_url(tmp_db, posts, xposts):
    rid = _insert(tmp_db, final_headline="Kick: story", url="https://e.com/s")
    v3.post_next(tmp_db, SINCE, {}, x=X)
    assert xposts == ["Kick: story https://e.com/s"]
    assert _row(tmp_db, rid)["x_status"] == "posted"


def test_post_next_truncates_long_headline(tmp_db, posts, xposts):
    _insert(tmp_db, final_headline="Kick: " + "word " * 80)
    res = v3.post_next(tmp_db, SINCE, {}, x=X)
    assert res["bsky"]["truncated"] and len(posts[0]["title"]) <= 300
    head, url = xposts[0].rsplit(" ", 1)
    assert res["x"]["truncated"] and len(head) <= 256 and url.startswith("https://")


def test_x_failure_does_not_block_bsky(tmp_db, posts, monkeypatch):
    def boom(*a, **k):
        raise BufferError("nope")
    monkeypatch.setattr(v3, "buffer_post", boom)
    rid = _insert(tmp_db)
    res = v3.post_next(tmp_db, SINCE, {}, x=X)
    assert res["bsky"]["ok"] and not res["x"]["ok"]
    r = _row(tmp_db, rid)
    assert (r["bsky_status"], r["x_status"], r["x_error"]) == ("posted", "failed", "nope")
    assert v3.post_next(tmp_db, SINCE, {}, x=X) is None


def test_bsky_failure_does_not_block_x(tmp_db, xposts, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bsky down")
    monkeypatch.setattr(v3, "post_item", boom)
    rid = _insert(tmp_db)
    res = v3.post_next(tmp_db, SINCE, {}, x=X)
    assert not res["bsky"]["ok"] and res["x"]["ok"]
    assert (_row(tmp_db, rid)["bsky_status"], _row(tmp_db, rid)["x_status"]) == ("failed", "posted")


def test_v2_posted_row_goes_to_x_only(tmp_db, posts, xposts):
    _insert(tmp_db, bsky_status="posted")
    res = v3.post_next(tmp_db, SINCE, {}, x=X)
    assert res["bsky"] is None and res["x"]["ok"] and posts == []


def test_post_next_relogins_once_on_auth_error(tmp_db, xposts, monkeypatch):
    calls = []

    def flaky(session, item, image_dir):
        calls.append(session.get("accessJwt"))
        if len(calls) == 1:
            req = httpx.Request("POST", "https://bsky.social")
            raise httpx.HTTPStatusError("expired", request=req,
                                        response=httpx.Response(400, request=req))
        return "at://ok"
    monkeypatch.setattr(v3, "post_item", flaky)
    _insert(tmp_db)
    session = {"accessJwt": "old"}
    res = v3.post_next(tmp_db, SINCE, session, relogin=lambda: {"accessJwt": "new"}, x=X)
    assert res["bsky"]["ok"] and calls == ["old", "new"]


def test_cli_posts_all_then_exits_sleeping_between(tmp_db, posts, xposts, cli_env):
    for _ in range(3):
        _insert(tmp_db)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db])
    assert r.exit_code == 0, r.output
    assert len(posts) == 3 and len(xposts) == 3
    assert cli_env["sleeps"] == [300, 300]
    assert "Bluesky + X" in r.output and "0 left" in r.output


def test_cli_hours_window(tmp_db, posts, xposts, cli_env):
    _insert(tmp_db, published_at=_ago(30), final_headline="Recent: r")
    _insert(tmp_db, published_at=_ago(40), final_headline="Old: o")
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db, "--dry-run"])
    assert "Recent: r" in r.output and "Old: o" not in r.output
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db, "--dry-run", "--hours", "48"])
    assert "Old: o" in r.output


def test_cli_dry_run_lists_and_flags_long(tmp_db, posts, xposts, cli_env):
    _insert(tmp_db, final_order=1, final_headline="Short: s")
    _insert(tmp_db, final_order=2, final_headline="L" * 400)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db, "--dry-run"])
    assert r.exit_code == 0, r.output
    lines = [l for l in r.output.splitlines() if "[" in l]
    assert "Short: s" in lines[0] and "LONG" not in lines[0]
    assert "LONG bsky (400" in lines[1] and "LONG X (400" in lines[1]
    assert "[bsky,x]" in lines[0]
    assert cli_env["logins"] == 0 and posts == [] and xposts == []


def test_x_rate_limit_disables_x_for_run(tmp_db, posts, cli_env, monkeypatch):
    calls = []

    def limited(*a, **k):
        calls.append(1)
        raise BufferRateLimited("slow", retry_after=120)
    monkeypatch.setattr(v3, "buffer_post", limited)
    a = _insert(tmp_db)
    b = _insert(tmp_db)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db])
    assert r.exit_code == 0, r.output
    assert len(calls) == 1 and len(posts) == 2
    assert _row(tmp_db, a)["x_status"] == "none" and _row(tmp_db, b)["x_status"] == "none"
    assert "retry after 120s" in r.output


def test_cli_without_buffer_env_posts_bsky_only(tmp_db, posts, xposts, cli_env, monkeypatch):
    monkeypatch.delenv("BUFFER_CHANNEL_ID")
    rid = _insert(tmp_db)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db])
    assert r.exit_code == 0, r.output
    assert "X disabled" in r.output and xposts == [] and len(posts) == 1
    assert _row(tmp_db, rid)["x_status"] == "none"


def test_cli_no_x_flag(tmp_db, posts, xposts, cli_env):
    _insert(tmp_db)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db, "--no-x"])
    assert r.exit_code == 0 and xposts == [] and len(posts) == 1


def test_cli_nothing_to_post_exits_without_login(tmp_db, posts, cli_env):
    init_db(tmp_db)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db])
    assert r.exit_code == 0 and "Nothing to post" in r.output and cli_env["logins"] == 0


def test_cli_requires_credentials(tmp_db, posts, monkeypatch):
    _insert(tmp_db)
    monkeypatch.delenv("BSKY_USERNAME", raising=False)
    monkeypatch.delenv("BSKY_SECRET", raising=False)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db, "--no-x"])
    assert r.exit_code == 1 and "BSKY_USERNAME" in r.output


def test_ctrl_c_while_recording_still_marks_posted(tmp_db, posts, xposts, monkeypatch):
    rid = _insert(tmp_db)
    real = v3.mark_posted
    state = {"n": 0}

    def flaky(db, row_id, uri):
        state["n"] += 1
        if state["n"] == 1:
            raise KeyboardInterrupt
        real(db, row_id, uri)
    monkeypatch.setattr(v3, "mark_posted", flaky)
    with pytest.raises(KeyboardInterrupt):
        v3.post_next(tmp_db, SINCE, {}, x=X)
    assert _row(tmp_db, rid)["bsky_status"] == "posted"


def _dns_fail(*a, **k):
    raise httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")


def test_network_error_leaves_both_channels_none(tmp_db, monkeypatch):
    monkeypatch.setattr(v3, "post_item", _dns_fail)
    monkeypatch.setattr(v3, "buffer_post", _dns_fail)
    rid = _insert(tmp_db)
    res = v3.post_next(tmp_db, SINCE, {}, x=X)
    assert res["bsky"]["network"] and res["x"]["network"]
    r = _row(tmp_db, rid)
    assert (r["bsky_status"], r["x_status"]) == ("none", "none")
    assert r["bsky_error"] is None and r["x_error"] is None


def test_connect_timeout_counts_as_network_error(tmp_db, xposts, monkeypatch):
    def slow(*a, **k):
        raise httpx.ConnectTimeout("timed out")
    monkeypatch.setattr(v3, "post_item", slow)
    rid = _insert(tmp_db)
    v3.post_next(tmp_db, SINCE, {}, x=X)
    assert (_row(tmp_db, rid)["bsky_status"], _row(tmp_db, rid)["x_status"]) == ("none", "posted")


def test_read_timeout_is_still_a_failure(tmp_db, xposts, monkeypatch):
    # the request was sent, so the post may have gone out: don't requeue it
    def slow(*a, **k):
        raise httpx.ReadTimeout("timed out")
    monkeypatch.setattr(v3, "post_item", slow)
    rid = _insert(tmp_db)
    v3.post_next(tmp_db, SINCE, {}, x=X)
    assert _row(tmp_db, rid)["bsky_status"] == "failed"


def test_post_next_skips_ids(tmp_db, posts, xposts):
    a = _insert(tmp_db)
    b = _insert(tmp_db)
    res = v3.post_next(tmp_db, SINCE, {}, x=X, skip={a})
    assert res["id"] == b
    assert v3.post_next(tmp_db, SINCE, {}, x=X, skip={a, b}) is None


def test_cli_network_error_moves_on_and_leaves_row_queued(tmp_db, xposts, cli_env, monkeypatch):
    a = _insert(tmp_db)
    b = _insert(tmp_db)
    calls = []

    def flaky(session, item, image_dir):
        calls.append(item["url"])
        if len(calls) == 1:
            _dns_fail()
        return "at://x/ok"
    monkeypatch.setattr(v3, "post_item", flaky)
    r = CliRunner().invoke(v3.cli, ["--db", tmp_db])
    assert r.exit_code == 0, r.output
    assert len(calls) == 2  # tried a once, moved on to b, didn't loop on a
    assert _row(tmp_db, a)["bsky_status"] == "none" and _row(tmp_db, a)["x_status"] == "posted"
    assert _row(tmp_db, b)["bsky_status"] == "posted"
    assert "network error" in r.output and "1 story left queued" in r.output
