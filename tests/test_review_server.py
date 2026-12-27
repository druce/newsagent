"""Tests for lib/review_server.py — shared base of the edition's local review pages."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import httpx

from lib.review_server import ReviewApp, ReviewError, SavedChoices, start_review_server


class _App(ReviewApp):
    fail = False

    def page(self):
        return "<html>héllo</html>"

    def routes(self):
        return {"/echo": lambda body: {"got": body}, "/done": self._done}

    def _done(self, body):
        if self.fail:
            raise ReviewError(400, "nothing checked")
        return {"message": "applied"}


@contextmanager
def _server(app=None):
    server = start_review_server(app or _App(), 0)
    try:
        yield server, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        ThreadingHTTPServer.shutdown(server)
        server.server_close()


def test_serves_page_and_404():
    with _server() as (_, base):
        r = httpx.get(base + "/")
        assert r.status_code == 200 and "héllo" in r.text
        assert r.headers["cache-control"] == "no-store"
        assert httpx.get(base + "/nope").status_code == 404
        assert httpx.post(base + "/nope", json={}).status_code == 404


def test_post_checks():
    with _server() as (_, base):
        assert httpx.post(base + "/echo", json={"a": 1}, headers={"Origin": base}).json() == {
            "ok": True, "got": {"a": 1}}
        r = httpx.post(base + "/echo", json={}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert httpx.post(base + "/echo", content="a=1").status_code == 415
        js = {"Content-Type": "application/json"}
        assert httpx.post(base + "/echo", content="[1]", headers=js).status_code == 400
        assert httpx.post(base + "/echo", content="{", headers=js).status_code == 400


def test_done_ends_server():
    with _server() as (server, base):
        assert httpx.post(base + "/done", json={}).json()["message"] == "applied"
        server.thread.join(timeout=5)
        assert not server.thread.is_alive()
        assert server.applied_summary == {"message": "applied"}


def test_post_after_done_is_409():
    with _server() as (server, base):
        server.shutdown = lambda: None  # keep serving after the first Done
        assert httpx.post(base + "/done", json={}).status_code == 200
        for path in ("/done", "/echo"):
            r = httpx.post(base + path, json={})
            assert r.status_code == 409 and "already applied" in r.json()["error"]


def test_failed_done_keeps_serving():
    app = _App()
    app.fail = True
    with _server(app) as (server, base):
        r = httpx.post(base + "/done", json={})
        assert r.status_code == 400 and r.json()["error"] == "nothing checked"
        assert server.applied_summary is None
        assert httpx.get(base + "/").status_code == 200


def test_saved_choices_round_trip_and_corrupt_file(tmp_path):
    s = SavedChoices(tmp_path / "sub" / "x.json")
    assert s.load() == {}
    s.save({"a": 1})
    assert SavedChoices(s.path).load() == {"a": 1}
    for bad in ("{oops", "[1]"):
        s.path.write_text(bad)
        assert s.load() == {}
