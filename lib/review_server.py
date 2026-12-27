"""Shared base for the edition's local review pages (round 1 and round 2).

A page is a `ReviewApp`: `page()` renders the HTML and `routes()` maps POST paths to
functions taking the JSON body and returning a JSON-able dict. A successful POST to
/done records its result as `server.applied_summary` and shuts the server down, so the
background process exits and wakes the driver. Localhost only, no auth: POSTs must be
same-origin JSON.
"""
from __future__ import annotations

import html
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from typing import Callable
from urllib.parse import urlparse


# Shared by the pages' scripts: selectors, JSON POST, and the header's error line (#err).
BASE_JS = """
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => [...(el || document).querySelectorAll(s)];
async function post(path, obj) {
  const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'},
                               body: JSON.stringify(obj)});
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
function fail(e) {
  $('#err').textContent = e instanceof TypeError
    ? 'Not saved: the page has lost its server. Restart it, then reload.' : e.message;
}

"""


class ReviewError(Exception):
    """A refused request; `status` is the HTTP status to return."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class SavedChoices:
    """The editor's choices, in one JSON file written atomically on every change."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)


class ReviewApp:
    def page(self) -> str:
        raise NotImplementedError

    def routes(self) -> dict[str, Callable[[dict], dict]]:
        raise NotImplementedError


class _Handler(BaseHTTPRequestHandler):
    server: "ReviewServer"  # pyright: ignore[reportIncompatibleVariableOverride]

    def _send(self, status: int, body: str, content_type: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, status: int, obj: dict) -> None:
        self._send(status, json.dumps(obj), "application/json")

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        if urlparse(self.path).path != "/":
            self._send(404, "<html><body>Not found</body></html>", "text/html; charset=utf-8")
            return
        try:
            with self.server.lock:
                page = self.server.app.page()
        except ReviewError as e:
            self._send(e.status, html.escape(str(e)), "text/plain; charset=utf-8")
            return
        self._send(200, page, "text/html; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        path = urlparse(self.path).path
        try:
            if not self._same_origin():
                raise ReviewError(403, "cross-origin request refused")
            route = self.server.app.routes().get(path)
            if route is None:
                raise ReviewError(404, "not found")
            body = self._read_json()
            with self.server.lock:
                if self.server.applied_summary is not None:
                    raise ReviewError(409, "already applied; run the command again to change it")
                result = route(body)
                if path == "/done":
                    self.server.applied_summary = result
        except ReviewError as e:
            self._json(e.status, {"error": str(e)})
            return
        except Exception as e:  # noqa: BLE001 — the page must show it, not just hang
            self._json(500, {"error": f"{type(e).__name__}: {e}"})
            return
        try:
            self._json(200, {"ok": True, **result})
        finally:
            if path == "/done":
                Thread(target=self.server.shutdown, daemon=True).start()

    def _same_origin(self) -> bool:
        """Refuse browser POSTs from other sites (no auth on this server)."""
        origin = self.headers.get("Origin")
        if not origin:
            return True  # non-browser client
        return urlparse(origin).netloc == (self.headers.get("Host") or "")

    def _read_json(self) -> dict:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            # Forces a CORS preflight for cross-site fetches, which we never answer.
            raise ReviewError(415, "Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise ReviewError(400, "body must be JSON") from None
        if not isinstance(body, dict):
            raise ReviewError(400, "body must be a JSON object")
        return body

    def log_message(self, format, *args) -> None:  # silence default stderr logging
        pass


class ReviewServer(ThreadingHTTPServer):
    app: ReviewApp
    thread: Thread
    lock: Lock
    applied_summary: dict | None


def start_review_server(app: ReviewApp, port: int) -> ReviewServer:
    """Serve `app` on 127.0.0.1:port from a daemon thread (`server.thread`)."""
    httpd = ReviewServer(("127.0.0.1", port), _Handler)
    httpd.app, httpd.lock, httpd.applied_summary = app, Lock(), None
    httpd.thread = Thread(target=httpd.serve_forever, daemon=True)
    httpd.thread.start()
    return httpd
