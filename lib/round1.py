"""Edition round 1: the page where the editor picks stories, before anything is written.

Lists every story in an edition session's pool by section, each with its one-line and
bullet summaries, MMR's picks and hand-added stories pre-checked. Every click is saved
to runs/<SID>/round1.json; Done makes the checked stories the selected list
(lib.steps.select.apply_keep_list). Served by `edition --round1 SID`.
"""
from __future__ import annotations

import html
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Callable

from lib.curate import CurateError, create_article, update_article
from lib.edition_draft import DRAFT_BATCHES, DRAFT_RESULTS, duplicate_shortlist
from lib.embeddings import embed_texts
from lib.review_server import ReviewApp, ReviewError, SavedChoices
from lib.state import NewsletterAgentState
from lib.utilities import _strip_no_content

_OTHER = "Other"
CHOICES_FILE = "round1.json"


def drafting_started(run_dir: Path) -> bool:
    """True once any edition draft batch or result exists (round 1 is pre-drafting only)."""
    return any(any((Path(run_dir) / d).glob("batch-*.json"))
               for d in (DRAFT_BATCHES, DRAFT_RESULTS))


def mmr_baseline(state: NewsletterAgentState, run_dir: Path) -> list[int]:
    """Indices MMR kept, in MMR order (mmr-kept.json; else the state's current list)."""
    p = Path(run_dir) / "mmr-kept.json"
    if p.exists():
        return [int(i) for i in json.loads(p.read_text())]
    return [int(r["id"]) for r in state.newsletter_section_data]


def _line(h: dict) -> str:
    return _strip_no_content(h.get("short_summary")) or h.get("title") or "(no title)"


def similar_pairs(state: NewsletterAgentState) -> dict[int, list[int]]:
    """Pool index → indices of stories that look like the same news, closest first.
    Empty when the embedding call fails: the markers are a help, not a requirement."""
    try:
        vectors = embed_texts([f'{h.get("title") or ""}\n{h.get("short_summary") or ""}'
                               for h in state.headline_data])
    except Exception:  # noqa: BLE001
        return {}
    out: dict[int, list[int]] = {}
    for d in duplicate_shortlist([{"id": i, "embedding": v} for i, v in enumerate(vectors)]):
        a, b = d["ids"]
        out.setdefault(a, []).append(b)
        out.setdefault(b, []).append(a)
    return out


def _story(i: int, h: dict, kept: set[int], choices: dict, min_rating: float,
           similar: dict[int, list[int]]) -> dict:
    pinned, line = bool(h.get("pinned")), _line(h)
    bullets = _strip_no_content(h.get("summary")).strip()
    rating = float(h.get("rating") or 0.0)
    return {
        "idx": i, "line": line, "bullets": "" if bullets == line else bullets,
        "url": h.get("final_url") or h.get("url") or "", "site": h.get("site_name") or "",
        "rating": rating, "pinned": pinned, "mmr_kept": i in kept,
        "checked": bool(choices.get(str(i), pinned or i in kept)),
        "low": rating < min_rating and not pinned, "similar": similar.get(i, []),
    }


def round1_model(state: NewsletterAgentState, run_dir: Path, min_rating: float,
                 similar: dict[int, list[int]] | None = None) -> dict:
    """Every pool story grouped by section: sections with the most MMR picks first."""
    kept = mmr_baseline(state, run_dir)
    choices = SavedChoices(Path(run_dir) / CHOICES_FILE).load().get("choices") or {}
    groups: dict[str, list[dict]] = {}
    for i, h in enumerate(state.headline_data):
        groups.setdefault(h.get("cluster_name") or _OTHER, []).append(
            _story(i, h, set(kept), choices, min_rating, similar or {}))
    sections = [{"label": label, "stories": sorted(st, key=lambda s: -s["rating"])}
                for label, st in groups.items()]
    sections.sort(key=lambda s: (s["label"] == _OTHER,
                                 -sum(st["mmr_kept"] for st in s["stories"])))
    return {"sid": state.session_id, "total": len(state.headline_data),
            "mmr_count": len(kept), "min_rating": min_rating, "sections": sections}


# ── page ─────────────────────────────────────────────────────────────────────

_CSS = """
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:940px;
 margin:0 auto;padding:0 16px 60px;color:#222}
header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 0;
 z-index:10;display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;font-size:14px}
#count{font-size:17px;font-weight:600}
header .grow{flex:1}
header label,.views label{cursor:pointer}
.views{display:flex;gap:10px}
button{font:inherit;font-size:13px;padding:4px 10px;border:1px solid #999;border-radius:4px;
 background:#fff;color:#222;cursor:pointer}
#done{border-color:#2e7d32;background:#2e7d32;color:#fff;font-size:14px;padding:6px 18px}
button:disabled{opacity:.5;cursor:default}
#err{flex-basis:100%;color:#b00020}
#err:empty{display:none}
h2{font-size:16px;margin:26px 0 8px;border-bottom:1px solid #ddd;padding-bottom:4px}
h2 .n{color:#666;font-weight:normal;font-size:13px;margin-left:8px}
.row{display:flex;gap:10px;margin-bottom:10px;padding:8px 10px;border-left:3px solid #ccc}
.row.on{border-left-color:#2e7d32;background:#f1f8f1}
.row.hide,section.hide{display:none}
.row>input{margin-top:3px;width:17px;height:17px;flex:none;cursor:pointer}
.body{flex:1;min-width:0}
.t{font-size:15px;line-height:1.35}
.t a{color:#0366d6;text-decoration:none}
.r,.src{color:#666}
.badge{font-size:11px;padding:1px 6px;border-radius:3px;margin-left:6px;background:#e8eefc;color:#335}
.b{margin:4px 0 0;color:#444;font-size:13px;line-height:1.45}
.sim{margin-top:4px;font-size:12px;color:#8a5a00}
.sim:empty{display:none}
.edit{float:right;margin-left:10px}
.ef{margin:8px 0;padding:10px;border:1px solid #ccc;border-radius:4px;background:#fafafa;font-size:13px}
.ef label{display:block;margin-bottom:6px;color:#555}
.ef input,.ef textarea,.ef select{display:block;width:100%;box-sizing:border-box;font:inherit;
 font-size:14px;padding:5px;margin-top:2px}
.ef .err{color:#b00020;margin-left:6px}
#msg{font-size:16px;margin:40px 0}
"""

_JS = """
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => [...(el || document).querySelectorAll(s)];
const rows = () => $$('.row');
const box = el => $(':scope > input', el);
const pending = new Set();
const VIEW = 'round1-view', LOW = 'round1-low';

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

// Counts always cover the whole pool, whatever the view.
function counts() {
  const all = rows();
  $('#count').textContent = `${all.filter(r => box(r).checked).length}/${all.length} selected`;
  $('#nlow').textContent = all.filter(r => r.classList.contains('low') && !box(r).checked).length;
  for (const r of all) r.classList.toggle('on', box(r).checked);
  for (const s of $$('section')) {
    const b = $$('.row', s);
    $('.n', s).textContent = `${b.filter(r => box(r).checked).length}/${b.length}`;
  }
  for (const s of $$('.sim')) {
    s.textContent = 'similar to: ' + s.dataset.sim.split(',').slice(0, 3).map(i => {
      const o = $(`.row[data-idx="${i}"]`);
      return o ? `\\u201c${o.dataset.line}\\u201d${box(o).checked ? ' (selected)' : ''}` : '';
    }).filter(Boolean).join('; ');
  }
}
// Runs only when the view changes, so a row never vanishes under the click.
function view() {
  const v = $('input[name=view]:checked').value, low = $('#low').checked;
  for (const r of rows()) {
    const on = box(r).checked;
    r.classList.toggle('hide', (v === 'on' && !on) || (v === 'off' && on)
                               || (!on && !low && r.classList.contains('low')));
  }
  for (const s of $$('section')) s.classList.toggle('hide', !$('.row:not(.hide)', s));
  sessionStorage.setItem(VIEW, v);
  sessionStorage.setItem(LOW, low ? '1' : '');
}

document.addEventListener('change', async e => {
  if (e.target.name === 'view' || e.target.id === 'low') { view(); return; }
  const row = e.target.parentElement;
  if (!row.classList.contains('row') || e.target !== box(row)) return;
  const b = e.target, want = b.checked;
  b.disabled = true;
  counts();
  const p = post('/choose', {idx: +row.dataset.idx, checked: want})
    .then(() => { $('#err').textContent = ''; return true; },
          x => { b.checked = !want; counts(); fail(x); return false; })
    .finally(() => { b.disabled = false; pending.delete(p); });
  pending.add(p);
});

function form(vals, sections) {
  const f = document.createElement('form');
  f.className = 'ef';
  f.innerHTML = '<label>URL<input name="url"></label>'
    + '<label>Headline<textarea name="line" rows="2"></textarea></label>'
    + '<label>Source<input name="site"></label>'
    + (sections ? '<label>Section<select name="section"></select></label>' : '')
    + '<button type="submit">Save</button> <button type="button" class="cancel">Cancel</button>'
    + '<span class="err"></span>';
  f.elements.url.value = vals.url; f.elements.line.value = vals.line;
  f.elements.site.value = vals.site;
  for (const s of sections || []) f.elements.section.add(new Option(s, s));
  return f;
}
function onSave(f, path, extra, then) {
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const btn = $('button[type=submit]', f), err = $('.err', f), el = f.elements;
    btn.disabled = true; err.textContent = '';
    const body = {url: el.url.value, short_summary: el.line.value, site_name: el.site.value, ...extra};
    if (el.section) body.section = el.section.value;
    try { then(await post(path, body)); }
    catch (x) { err.textContent = x.message; btn.disabled = false; }
  });
}
document.addEventListener('click', e => {
  if (e.target.closest('.cancel')) { e.target.closest('.ef').remove(); return; }
  const ed = e.target.closest('.edit');
  if (ed) {
    const row = ed.closest('.row');
    if ($('.ef', row)) return;
    const f = form(row.dataset);
    $('.body', row).append(f);
    f.elements.line.focus();
    onSave(f, '/update', {idx: +row.dataset.idx}, j => { row.outerHTML = j.html; counts(); });
    return;
  }
  if (e.target.closest('#add') && !$('#addform')) {
    const f = form({url: '', line: '', site: ''}, $$('section').map(s => s.dataset.label));
    f.id = 'addform';
    $('header').after(f);
    window.scrollTo(0, 0);
    f.elements.url.focus();
    onSave(f, '/create', {}, () => location.reload());
  }
});
$('#done').addEventListener('click', async () => {
  const btn = $('#done');
  if ($('.ef')) { $('#err').textContent = 'Save or cancel the open form first.'; return; }
  btn.disabled = true;
  try {
    if ((await Promise.all([...pending])).includes(false)) { btn.disabled = false; return; }
    const j = await post('/done', {});
    document.body.innerHTML = '<div id="msg"></div>';
    $('#msg').textContent = j.message + ' You can close this tab.';
  } catch (x) { fail(x); btn.disabled = false; }
});
const v0 = $(`input[name=view][value="${sessionStorage.getItem(VIEW)}"]`);
if (v0) v0.checked = true;
$('#low').checked = !!sessionStorage.getItem(LOW);
counts(); view();
"""


def _row(s: dict) -> str:
    e = html.escape
    cls = "row" + (" low" if s["low"] else "") + (" on" if s["checked"] else "")
    bullets = e(s["bullets"]).replace("\n", "<br>")
    sim = ",".join(map(str, s["similar"]))
    return (
        f'<div class="{cls}" data-idx="{s["idx"]}" data-url="{e(s["url"])}" '
        f'data-line="{e(s["line"])}" data-site="{e(s["site"])}">'
        f'<input type="checkbox" autocomplete="off" aria-label="Select"'
        f'{" checked" if s["checked"] else ""}>'
        f'<div class="body"><button class="edit" type="button">Edit</button>'
        f'<div class="t"><span class="r">{s["rating"]:.2f}</span> '
        f'<a href="{e(s["url"])}" target="_blank" rel="noopener">{e(s["line"])}</a> '
        f'<span class="src">&mdash; {e(s["site"])}</span>'
        + ('<span class="badge">added by hand</span>' if s["pinned"] else "")
        + "</div>" + (f'<div class="b">{bullets}</div>' if bullets else "")
        + (f'<div class="sim" data-sim="{sim}"></div>' if sim else "")
        + "</div></div>")


def render_page(model: dict) -> str:
    e = html.escape
    body = "".join(
        f'<section data-label="{e(sec["label"])}"><h2>{e(sec["label"])}<span class="n"></span></h2>'
        + "".join(_row(s) for s in sec["stories"]) + "</section>"
        for sec in model["sections"])
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Round 1: pick stories</title><style>{_CSS}</style></head><body>"
        '<header><span id="count"></span><span class="views">'
        '<label><input type="radio" name="view" value="all" checked> all</label>'
        '<label><input type="radio" name="view" value="on"> selected</label>'
        '<label><input type="radio" name="view" value="off"> unselected</label></span>'
        f'<label><input type="checkbox" id="low"> include rated &lt; {model["min_rating"]:g} '
        '(<span id="nlow"></span>)</label><span class="grow"></span>'
        '<button id="add" type="button">+ Add story</button>'
        '<button id="done" type="button">Done</button><span id="err" role="alert"></span></header>'
        + body + f"<script>{_JS}</script></body></html>")


# ── app ──────────────────────────────────────────────────────────────────────

class Round1App(ReviewApp):
    def __init__(self, sid: str, db_path: str, run_dir: Path, min_rating: float):
        self.sid, self.db_path, self.run_dir = sid, db_path, Path(run_dir)
        self.min_rating = min_rating
        self.saved = SavedChoices(self.run_dir / CHOICES_FILE)
        state = self._state()
        self.total = len(state.headline_data)
        self.similar = similar_pairs(state)

    def _state(self) -> NewsletterAgentState:
        st = NewsletterAgentState(session_id=self.sid,
                                  db_path=self.db_path).load_latest_from_db()
        if st is None:
            raise ReviewError(404, f"no state for {self.sid}")
        return st

    def model(self) -> dict:
        return round1_model(self._state(), self.run_dir, self.min_rating, self.similar)

    def page(self) -> str:
        return render_page(self.model())

    def routes(self) -> dict[str, Callable[[dict], dict]]:
        return {"/choose": self.choose, "/update": self.update, "/create": self.create,
                "/done": self.done}

    def _check_open(self) -> None:
        if drafting_started(self.run_dir):
            raise ReviewError(409, "drafting already started; re-run from select to change "
                                   "the story list")

    def _idx(self, body: dict) -> int:
        i = body.get("idx")
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < self.total:
            raise ReviewError(400, f"unknown story: {i!r}")
        return i

    def choose(self, body: dict) -> dict:
        self._check_open()
        i, checked = self._idx(body), body.get("checked")
        if not isinstance(checked, bool):
            raise ReviewError(400, "checked must be true or false")
        data = self.saved.load()
        choices = {**(data.get("choices") or {}), str(i): checked}
        self.saved.save({"choices": choices, "at": datetime.now().isoformat(timespec="seconds")})
        return {"idx": i, "checked": checked}

    def update(self, body: dict) -> dict:
        self._check_open()
        i = self._idx(body)
        state = self._state()
        h = state.headline_data[i]
        try:
            row = update_article(self.db_path, int(h["pa_id"]), str(body.get("url") or ""),
                                 str(body.get("short_summary") or ""),
                                 str(body.get("site_name") or ""))
        except CurateError as e:
            raise ReviewError(e.status, str(e)) from None
        h.update(url=row["url"], final_url=row["url"], short_summary=row["short_summary"],
                 site_name=row["site_name"])
        state.save_checkpoint("select")
        choices = self.saved.load().get("choices") or {}
        return {"html": _row(_story(i, h, set(mmr_baseline(state, self.run_dir)), choices,
                                    self.min_rating, self.similar))}

    def create(self, body: dict) -> dict:
        self._check_open()
        state = self._state()
        section = str(body.get("section") or "")
        if section not in {h.get("cluster_name") or _OTHER for h in state.headline_data}:
            raise ReviewError(400, f"unknown section: {section!r}")
        url = str(body.get("url") or "").strip()
        for h in state.headline_data:
            if url and url in (h.get("url"), h.get("final_url")):
                raise ReviewError(409, f"already in this list: “{_line(h)}”. Check it there "
                                       "(it may be hidden by the view or the rating filter).")
        try:
            row = create_article(self.db_path, url, str(body.get("short_summary") or ""),
                                 str(body.get("site_name") or ""))
        except CurateError as e:
            raise ReviewError(e.status, str(e)) from None
        state.headline_data.append({
            "pa_id": row["id"], "pinned": True, "title": row["title"], "url": row["url"],
            "final_url": row["url"], "site_name": row["site_name"],
            "summary": row["short_summary"], "short_summary": row["short_summary"],
            "rating": statistics.median(float(h.get("rating") or 0.0)
                                        for h in state.headline_data),
            "text_path": None, "cat": row["cat"], "cluster_name": section,
        })
        state.save_checkpoint("select")
        self.total = len(state.headline_data)
        return {"idx": self.total - 1}

    def done(self, body: dict) -> dict:
        """Apply the SAVED choices; anything a (possibly stale) tab sends is ignored."""
        from lib.steps.select import apply_keep_list
        self._check_open()
        state = self._state()
        model = round1_model(state, self.run_dir, self.min_rating)
        keep = [s["idx"] for sec in model["sections"] for s in sec["stories"] if s["checked"]]
        if not keep:
            raise ReviewError(400, "Select at least one story first.")
        summary = apply_keep_list(state, keep, mmr_baseline(state, self.run_dir), self.run_dir)
        state.save_checkpoint("select")
        return {**summary, "message": (
            f"Round 1 applied: {summary['selected']} of {model['total']} selected "
            f"(MMR {summary['mmr']}, +{summary['restored']} added, "
            f"−{summary['dropped']} removed).")}
