"""Edition MMR cut review: a local page that lists every story in an edition session's
pool after select's MMR, lets the editor check/uncheck each, and on Done makes that the
selected list (lib.steps.select.apply_keep_list) before drafting starts.

Served by `edition --review-cuts SID` (lib/steps/edition.py). POST /done applies, saves
the select checkpoint, then shuts the server down so the (background) process exits.
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlparse

from lib.edition_draft import DRAFT_BATCHES, DRAFT_RESULTS
from lib.state import NewsletterAgentState

_OTHER = "Other"


def drafting_started(run_dir: Path) -> bool:
    """True once any edition draft batch or result exists (review is pre-drafting only)."""
    return any(any((Path(run_dir) / d).glob("batch-*.json"))
               for d in (DRAFT_BATCHES, DRAFT_RESULTS))


def mmr_baseline(state: NewsletterAgentState, run_dir: Path) -> list[int]:
    """Indices MMR kept, in MMR order (mmr-kept.json; else the state's current list)."""
    p = Path(run_dir) / "mmr-kept.json"
    if p.exists():
        return [int(i) for i in json.loads(p.read_text())]
    return [int(r["id"]) for r in state.newsletter_section_data]


def _prior_keep(run_dir: Path) -> set[int] | None:
    p = Path(run_dir) / "cut-review.json"
    if not p.exists():
        return None
    try:
        return {int(i) for i in json.loads(p.read_text()).get("keep", [])}
    except (ValueError, TypeError, AttributeError):
        return None


def review_model(state: NewsletterAgentState, run_dir: Path) -> dict:
    """Every pool story grouped by section, with MMR / pinned / checked flags."""
    kept = mmr_baseline(state, run_dir)
    kept_set = set(kept)
    prior = _prior_keep(run_dir)
    checked = prior if prior is not None else kept_set
    groups: dict[str, list[dict]] = {}
    for i, h in enumerate(state.headline_data):
        pinned = bool(h.get("pinned"))
        groups.setdefault(h.get("cluster_name") or _OTHER, []).append({
            "idx": i, "title": h.get("title") or "",
            "url": h.get("final_url") or h.get("url") or "",
            "site": h.get("site_name") or "", "rating": float(h.get("rating") or 0.0),
            "short_summary": h.get("short_summary") or "",
            "mmr_kept": i in kept_set, "pinned": pinned,
            "checked": pinned or i in checked,
        })
    sections = []
    for label, stories in groups.items():
        stories.sort(key=lambda s: -s["rating"])
        sections.append({"label": label, "stories": stories})
    sections.sort(key=lambda s: (s["label"] == _OTHER,
                                 -sum(st["mmr_kept"] for st in s["stories"])))
    return {"sid": state.session_id, "mmr_count": len(kept), "sections": sections}


_CSS = (
    "body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
    "max-width:900px;margin:0 auto;padding:0 16px 40px;color:#222;}"
    "header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;"
    "padding:10px 0;z-index:10;display:flex;align-items:center;gap:14px;}"
    "header h1{font-size:16px;margin:0;}"
    "#count{font-size:15px;font-weight:600;flex:1;}"
    "header label{font-size:13px;color:#444;}"
    "#done{padding:6px 16px;border:1px solid #4CAF50;background:#4CAF50;color:#fff;"
    "border-radius:4px;cursor:pointer;font-size:14px;}"
    "h2{font-size:16px;margin:24px 0 8px;border-bottom:1px solid #ddd;padding-bottom:4px;}"
    "h2 .n{color:#666;font-weight:normal;font-size:13px;margin-left:8px;}"
    ".row{display:flex;gap:10px;margin-bottom:10px;padding:8px 10px;border-left:3px solid #ccc;}"
    ".row.on{border-left-color:#4CAF50;background:#f1f8f1;}"
    ".row input{margin-top:3px;transform:scale(1.3);}"
    ".row .t{font-size:15px;}.row .t a{color:#0366d6;text-decoration:none;}"
    ".meta{color:#666;font-size:12px;margin-top:2px;}"
    ".row p{margin:4px 0 0;color:#444;font-size:13px;line-height:1.4;}"
    ".badge{font-size:11px;padding:1px 6px;border-radius:3px;margin-left:6px;}"
    ".cut{background:#fde2e1;color:#a33;}.pin{background:#e8eefc;color:#335;}"
    "body.cutonly .row.mmr{display:none;}"
    "#msg{font-size:16px;margin:40px 0;}"
)

_JS = """
const MMR = %(mmr)d;
function rows(){return [...document.querySelectorAll('.row')];}
function update(){
  let n=0, r=0, d=0;
  for (const el of rows()) {
    const on = el.querySelector('input').checked, mmr = el.classList.contains('mmr');
    el.classList.toggle('on', on);
    if (on) n++; if (on && !mmr) r++; if (!on && mmr) d++;
  }
  document.getElementById('count').textContent =
    `${n} selected (MMR ${MMR}) \\u00b7 +${r} restored \\u00b7 \\u2212${d} dropped`;
  for (const sec of document.querySelectorAll('section')) {
    const ins = [...sec.querySelectorAll('input')];
    sec.querySelector('.n').textContent =
      `${ins.filter(i => i.checked).length}/${ins.length}`;
  }
}
document.addEventListener('change', e => {
  if (e.target.id === 'cutonly') document.body.classList.toggle('cutonly', e.target.checked);
  else update();
});
document.getElementById('done').addEventListener('click', async () => {
  const keep = rows().filter(el => el.querySelector('input').checked)
                     .map(el => +el.dataset.idx);
  const btn = document.getElementById('done'); btn.disabled = true;
  try {
    const r = await fetch('/done', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({keep})});
    const j = await r.json();
    if (!r.ok) { alertBox(j.error || r.status); btn.disabled = false; return; }
    document.body.innerHTML = '<div id="msg"></div>';
    document.getElementById('msg').textContent = j.message + ' You can close this tab.';
  } catch (err) { alertBox(String(err)); btn.disabled = false; }
});
function alertBox(t){ document.getElementById('count').textContent = 'Error: ' + t; }
update();
"""


def _row(s: dict) -> str:
    e = html.escape
    cls = "row" + (" mmr" if s["mmr_kept"] else "") + (" on" if s["checked"] else "")
    badges = ("" if s["mmr_kept"] else '<span class="badge cut">cut by MMR</span>') + \
             ('<span class="badge pin">&#128204; pinned</span>' if s["pinned"] else "")
    attrs = (" checked" if s["checked"] else "") + (" disabled" if s["pinned"] else "")
    return (f'<div class="{cls}" data-idx="{s["idx"]}"><input type="checkbox"{attrs}>'
            f'<div><div class="t"><a href="{e(s["url"])}" target="_blank" rel="noopener">'
            f'{e(s["title"])}</a>{badges}</div>'
            f'<div class="meta">{e(s["site"])} &middot; {s["rating"]:.2f}</div>'
            f'<p>{e(s["short_summary"])}</p></div></div>')


def render_page(model: dict) -> str:
    parts = []
    for sec in model["sections"]:
        rows = "".join(_row(s) for s in sec["stories"])
        parts.append(f'<section><h2>{html.escape(sec["label"])}<span class="n"></span></h2>'
                     f"{rows}</section>")
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>Cut review</title><style>{_CSS}</style></head><body>"
        f"<header><h1>Cut review &middot; {html.escape(model['sid'])}</h1>"
        '<span id="count"></span>'
        '<label><input type="checkbox" id="cutonly"> show cut only</label>'
        '<button id="done">Done</button></header>'
        + "".join(parts)
        + f"<script>{_JS % {'mmr': model['mmr_count']}}</script></body></html>"
    )


class _ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def summary_message(summary: dict) -> str:
    return (f"Cut review applied: {summary['selected']} selected (MMR {summary['mmr']}, "
            f"+{summary['restored']} restored, −{summary['dropped']} dropped).")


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

    def _state(self) -> NewsletterAgentState:
        st = NewsletterAgentState(session_id=self.server.sid,
                                  db_path=self.server.db_path).load_latest_from_db()
        if st is None:
            raise _ReviewError(404, f"no state for {self.server.sid}")
        return st

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        if urlparse(self.path).path != "/":
            self._send(404, "<html><body>Not found</body></html>", "text/html; charset=utf-8")
            return
        try:
            page = render_page(review_model(self._state(), self.server.run_dir))
        except _ReviewError as e:
            self._send(e.status, html.escape(str(e)), "text/plain; charset=utf-8")
            return
        self._send(200, page, "text/html; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        if not self._same_origin():
            self._json(403, {"error": "cross-origin request refused"})
            return
        if urlparse(self.path).path != "/done":
            self._json(404, {"error": "not found"})
            return
        try:
            summary = self._done(self._read_json())
        except _ReviewError as e:
            self._json(e.status, {"error": str(e)})
            return
        self._json(200, {"ok": True, **summary, "message": summary_message(summary)})
        Thread(target=self.server.shutdown, daemon=True).start()

    def _done(self, body: dict) -> dict:
        from lib.steps.select import apply_keep_list
        keep = body.get("keep")
        if not isinstance(keep, list) or not keep or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in keep):
            raise _ReviewError(400, "keep must be a non-empty list of story indices")
        with self.server.lock:
            if self.server.applied_summary is not None:
                raise _ReviewError(409, "already applied; re-run --review-cuts to change it")
            if drafting_started(self.server.run_dir):
                raise _ReviewError(409, "drafting already started; re-run from select "
                                        "to change the story list")
            state = self._state()
            bad = [i for i in keep if not 0 <= i < len(state.headline_data)]
            if bad:
                raise _ReviewError(400, f"unknown story indices: {bad[:5]}")
            run_dir = self.server.run_dir
            (run_dir / "cut-review.json").write_text(json.dumps(
                {"keep": keep, "at": datetime.now().isoformat(timespec="seconds")}))
            summary = apply_keep_list(state, keep, mmr_baseline(state, run_dir), run_dir)
            state.save_checkpoint("select")
            self.server.applied_summary = {**summary, "message": summary_message(summary)}
            return summary

    def _same_origin(self) -> bool:
        """Refuse browser POSTs from other sites (no auth on this server)."""
        origin = self.headers.get("Origin")
        if not origin:
            return True  # non-browser client
        return urlparse(origin).netloc == (self.headers.get("Host") or "")

    def _read_json(self) -> dict:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise _ReviewError(415, "Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise _ReviewError(400, "body must be JSON") from None
        if not isinstance(body, dict):
            raise _ReviewError(400, "body must be a JSON object")
        return body

    def log_message(self, format, *args) -> None:  # silence default stderr logging
        pass


class ReviewServer(ThreadingHTTPServer):
    sid: str
    db_path: str
    run_dir: Path
    thread: Thread
    lock: Lock
    applied_summary: dict | None


def start_server(sid: str, db_path: str, run_dir: Path, port: int) -> ReviewServer:
    """Start the review server on a daemon thread (`server.thread`); return the server.
    `server.applied_summary` is set once Done has been applied."""
    httpd = ReviewServer(("127.0.0.1", port), _Handler)
    httpd.sid, httpd.db_path, httpd.run_dir = sid, db_path, Path(run_dir)
    httpd.lock, httpd.applied_summary = Lock(), None
    httpd.thread = Thread(target=httpd.serve_forever, daemon=True)
    httpd.thread.start()
    return httpd
