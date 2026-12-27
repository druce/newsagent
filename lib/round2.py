"""Edition round 2: the page where the editor makes the final pick from finished items.

Each row is the item as it will be printed (kicker, headline, source, link) with alternate kickers
to swap in; section titles and the subtitle work the same way. Stories the issue edit left
out and stories round 1 passed over can be brought back. Everything lives in one working
document, runs/<SID>/round2.json, saved on every change; Done writes issue-final.json, which
`edition --finish` renders. Served by `edition --round2 SID`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from lib.edition import ISSUE_BATCHES, ISSUE_RESULTS
from lib.edition_draft import validate_issue_loop
from lib.issue_lint import (autofix, leftovers, live_flag, split_flag,
                            strip_tracking_params)
from lib.review_server import BASE_JS, ReviewApp, ReviewError, SavedChoices
from lib.state import NewsletterAgentState
from lib.utilities import _strip_no_content

WORK_FILE = "round2.json"
OLD_FILE = "round2-old.json"
FINAL_FILE = "issue-final.json"
_ITEM_KEYS = ("id", "kicker", "summary", "source", "alt_kickers", "flag", "partner", "dismissed")


# ── the working document ─────────────────────────────────────────────────────

def load_issue(run_dir: Path) -> tuple[dict, list[str]]:
    """(the issue agent's validated result, warnings). ValueError when missing or invalid."""
    path = Path(run_dir) / ISSUE_RESULTS / "batch-000.json"
    if not path.exists():
        raise ValueError(f"no issue result at {path}")
    batch = json.loads((Path(run_dir) / ISSUE_BATCHES / "batch-000.json").read_text())
    result = json.loads(path.read_text())
    errors, warnings = validate_issue_loop(result, batch)
    if errors:
        raise ValueError("issue result failed validation: " + "; ".join(errors))
    return result, warnings


def urls_by_id(db_path: str, ids: list[int]) -> dict[int, str]:
    with sqlite3.connect(db_path) as conn:
        return dict(conn.execute(
            f"SELECT id, url FROM published_articles WHERE id IN ({','.join('?' for _ in ids)})", ids))


def edited_urls(items: list[dict]) -> dict[int, str]:
    """{story id: link} for the stories whose link was edited in round 2 (rows or final items)."""
    return {int(it["id"]): it["url"] for it in items if it.get("url")}


def digest(issue: dict) -> str:
    return hashlib.sha256(json.dumps(issue, sort_keys=True).encode()).hexdigest()


def _homes(issue: dict, run_dir: Path) -> tuple[dict[int, str], dict[str, int]]:
    """({story id: its draft section}, {draft section: the cluster that took most of it})."""
    path = Path(run_dir) / "sections.json"
    sections = json.loads(path.read_text()) if path.exists() else []
    cat = {int(it["id"]): s["cat"] for s in sections for it in s["items"]}
    votes: dict[str, Counter] = {}
    for n, c in enumerate(issue["clusters"]):
        for it in c["items"]:
            if int(it["id"]) in cat:
                votes.setdefault(cat[int(it["id"])], Counter())[n] += 1
    return cat, {k: min(v, key=lambda n: (-v[n], n)) for k, v in votes.items()}


def new_doc(result: dict, state: NewsletterAgentState, run_dir: Path, urls: dict[int, str]) -> dict:
    """The working document: the tidied issue plus every story it leaves out, as rows."""
    cat, home = _homes(result, run_dir)
    last = len(result["clusters"]) - 1
    inside = {int(it["id"]) for c in result["clusters"] for it in c["items"]} | {
        int(b["id"]) for b in result.get("benched") or []}
    rejects = [h for h in state.headline_data
               if h.get("pa_id") is not None and int(h["pa_id"]) not in inside]
    rejects.sort(key=lambda h: -float(h.get("rating") or 0.0))
    by_kicker = {it["kicker"].strip().lower(): int(it["id"])
                 for it in [*(it for c in result["clusters"] for it in c["items"]),
                            *(result.get("benched") or [])]}
    spare = [{"id": int(h["pa_id"]), "kicker": "", "alt_kickers": [], "flag": None,
              "summary": _strip_no_content(h.get("short_summary")) or h.get("title") or "(no title)",
              "source": h.get("site_name") or "", "section": h.get("cluster_name") or "Other"}
             for h in rejects]
    fixed, _, fixes = autofix(
        {**result, "benched": [*(result.get("benched") or []), *spare]}, urls)
    left_out = fixed["benched"]

    def row(it: dict, origin: str, note: str = "") -> dict:
        flag = it.get("flag")
        if origin == "benched" and split_flag(it.get("reason"))[0] == "duplicate":
            flag = it["reason"]  # if both come back, the pair is still a duplicate
        partner = by_kicker.get((split_flag(flag)[1] or "").strip().lower())
        return {"id": int(it["id"]), "kicker": it["kicker"].strip(), "kicker_was": it["kicker"].strip(),
                "summary": it["summary"].strip(), "source": it["source"].strip(),
                "alt_kickers": list(it["alt_kickers"]), "flag": flag,
                "partner": partner if partner != int(it["id"]) else None,
                "origin": origin, "note": note, "checked": origin == "kept", "dismissed": []}

    clusters = [{"cat": c["cat"], "title": c["title"].strip(), "title_was": c["title"].strip(),
                 "title_alts": list(c["title_alts"]), "first": int(c["items"][0]["id"]),
                 "rows": [row(it, "kept") for it in c["items"]]} for c in fixed["clusters"]]
    index = {c["cat"]: n for n, c in reversed(list(enumerate(clusters)))}
    for it in left_out:
        if "section" in it:
            n = home.get(it["section"], last)
            r = row(it, "round1", f"not picked in round 1 ({it['section']})")
        else:
            n = index.get(it["cat"], home.get(cat.get(int(it["id"]), ""), last))
            r = row(it, "benched", f"left out by the edit: {it['reason']}")
        clusters[n]["rows"].append(r)
    return {"base": digest(result), "fixes": fixes, "subtitle": fixed["subtitle"].strip(),
            "subtitle_was": fixed["subtitle"].strip(), "subtitle_alts": list(fixed["subtitle_alts"]),
            "clusters": clusters}


def final_issue(doc: dict) -> dict:
    """The issue as the editor left it: selected stories in order, the rest of the edit's in `benched`."""
    def item(r: dict) -> dict:
        out = {k: copy.deepcopy(r[k]) for k in _ITEM_KEYS}
        return {**out, "url": r["url"]} if r.get("url") else out  # only an edited link

    return {
        "subtitle": doc["subtitle"], "subtitle_alts": doc["subtitle_alts"],
        "clusters": [{"cat": c["cat"], "title": c["title"], "title_alts": c["title_alts"], "items": items}
                     for c in doc["clusters"]
                     if (items := [item(r) for r in c["rows"] if r["checked"]])],
        "benched": [{**item(r), "cat": c["cat"], "reason": r["note"] or "unchecked in round 2"}
                    for c in doc["clusters"] for r in c["rows"]
                    if not r["checked"] and r["origin"] != "round1"]}


# ── flags ────────────────────────────────────────────────────────────────────

def open_flags(final: dict, urls: dict[int, str]) -> dict:
    """What still needs a look in a final issue, after the automatic fixes:
    {"items": {id: [{key, text}]}, "titles": {cluster index: [text]}, "subtitle": [text]}."""
    fixed, urls, _ = autofix(final, urls)
    items = {int(it["id"]): it for c in fixed["clusters"] for it in c["items"]}
    out: dict[int, list[dict]] = {}
    for rid, it in items.items():
        partner = it.get("partner")
        text = live_flag(it.get("flag"), None if partner is None else partner in items)
        if text and partner in items:  # name the other story by the kicker it has now
            old = split_flag(it["flag"])[1]
            text = text.replace(f'"{old}"', f'"{items[partner]["kicker"] or items[partner]["summary"]}"')
        if text:
            out.setdefault(rid, []).append({"key": "flag", "text": text})
    titles: dict[int, list[str]] = {}
    subtitle: list[str] = []
    for f in leftovers(fixed, urls):
        if f["id"] is not None:
            out.setdefault(f["id"], []).append({"key": f["key"], "text": f["text"]})
        elif f["section"] is not None:
            titles.setdefault(f["section"], []).append(f["text"])
        else:
            subtitle.append(f["text"])
    out = {rid: kept for rid, fl in out.items()
           if (kept := [f for f in fl if f["key"] not in (items[rid].get("dismissed") or [])])}
    return {"items": out, "titles": titles, "subtitle": subtitle}


def _view(doc: dict, urls: dict[int, str]) -> dict:
    """Flags and hints for the page, keyed by story id and by position in doc["clusters"]."""
    final = final_issue(doc)
    flags = open_flags(final, urls)
    used = [n for n, c in enumerate(doc["clusters"]) if any(r["checked"] for r in c["rows"])]
    titles: list[list[str]] = [[] for _ in doc["clusters"]]
    for k, n in enumerate(used):
        c = doc["clusters"][n]
        titles[n] = list(flags["titles"].get(k, []))
        if c["title"] == c["title_was"] and not any(
                r["id"] == c["first"] and r["checked"] for r in c["rows"]):
            titles[n].insert(0, "its first story is out: does the title still fit?")
    subtitle = list(flags["subtitle"])
    if used and used[0] != 0 and doc["subtitle"] == doc["subtitle_was"]:
        subtitle.insert(0, "the lead section is out: does the subtitle still fit?")
    return {"flags": {str(i): f for i, f in flags["items"].items()}, "titles": titles,
            "subtitle": subtitle}


# ── app ──────────────────────────────────────────────────────────────────────

def _clean(value: object) -> str:
    if not isinstance(value, str):
        raise ReviewError(400, "value must be text")
    return " ".join(value.split())


def _link(value: str) -> str:
    """A typed link without tracking parameters; ReviewError unless it's a web address."""
    try:
        parts = urlsplit(value)
        ok = parts.scheme in ("http", "https") and bool(parts.hostname) and " " not in value
    except ValueError:
        ok = False
    if not ok:
        raise ReviewError(400, "the link must be a full address starting with http:// or https://")
    return strip_tracking_params(value)


def _set(d: dict, field: str, alts: str, was: str, value: str) -> None:
    """Type over a joke: the agents' original stays on offer, and nothing is offered twice."""
    d[field] = value
    d[alts] = [a for a in d[alts] if a != value]
    if d[was] and d[was] != value and d[was] not in d[alts]:
        d[alts].append(d[was])


def _swap(d: dict, field: str, alts: str, alt: object) -> None:
    if alt not in d[alts]:
        raise ReviewError(409, "that alternative is gone; reload the page")
    i = d[alts].index(alt)
    d[alts][i:i + 1] = [d[field]] if d[field] else []
    d[field] = alt


class Round2App(ReviewApp):
    """Raises ValueError when the issue agent's result is missing or invalid."""

    def __init__(self, sid: str, db_path: str, run_dir: Path, max_items: int):
        self.sid, self.run_dir, self.max_items = sid, Path(run_dir), max_items
        self.db_path = db_path
        result, self.warnings = load_issue(self.run_dir)
        state = NewsletterAgentState(session_id=sid, db_path=db_path).load_latest_from_db()
        if state is None:
            raise ValueError(f"no state for {sid}")
        ids = {int(h["pa_id"]) for h in state.headline_data if h.get("pa_id") is not None}
        ids |= {int(it["id"]) for c in result["clusters"] for it in c["items"]}
        self.urls = urls_by_id(db_path, sorted(ids))
        self.saved = SavedChoices(self.run_dir / WORK_FILE)
        self.doc = self.saved.load()
        self.restarted = False
        if self.doc.get("base") != digest(result):
            if self.doc:  # the issue edit was re-run: start over, keep the old choices to look at
                SavedChoices(self.run_dir / OLD_FILE).save(self.doc)
                self.restarted = True
            self.doc = new_doc(result, state, self.run_dir, self.urls)
            self.saved.save(self.doc)

    # reading

    def _urls(self, doc: dict) -> dict[int, str]:
        """Every story's link: the database's, or the one typed here."""
        return {**self.urls, **edited_urls([r for c in doc["clusters"] for r in c["rows"]])}

    def model(self) -> dict:
        d, urls = self.doc, self._urls(self.doc)
        return {
            "subtitle": d["subtitle"], "subtitle_alts": d["subtitle_alts"], "max_items": self.max_items,
            "sections": [{"title": c["title"], "alts": c["title_alts"], "rows": [
                {"id": r["id"], "kicker": r["kicker"], "summary": r["summary"], "source": r["source"],
                 "alts": r["alt_kickers"], "url": urls.get(r["id"], ""), "note": r["note"],
                 "checked": r["checked"], "round1": r["origin"] != "round1"} for r in c["rows"]]}
                for c in d["clusters"]],
            "view": _view(d, urls)}

    def page(self) -> str:
        data = json.dumps(self.model(), ensure_ascii=False).replace("<", "\\u003c")
        return _PAGE.replace("%DATA%", data)

    def routes(self) -> dict[str, Callable[[dict], dict]]:
        return {"/check": self.check, "/edit": self.edit, "/title": self.title,
                "/subtitle": self.subtitle, "/swap": self.swap, "/move": self.move,
                "/dismiss": self.dismiss, "/done": self.done}

    # writing: change a copy, save it, then keep it, so a failed save changes nothing

    def _save(self, doc: dict, **extra) -> dict:
        doc["at"] = datetime.now().isoformat(timespec="seconds")
        self.saved.save(doc)
        self.doc = doc
        return {**extra, "view": _view(doc, self._urls(doc))}

    def _row(self, doc: dict, rid: object) -> tuple[dict, dict]:
        if isinstance(rid, int) and not isinstance(rid, bool):
            for c in doc["clusters"]:
                for r in c["rows"]:
                    if r["id"] == rid:
                        return c, r
        raise ReviewError(400, f"unknown story: {rid!r}")

    def _check_link_free(self, doc: dict, rid: int, url: str) -> None:
        """A link belongs to one story (published_articles.url is UNIQUE)."""
        urls = self._urls(doc)
        name = next((r["kicker"] or r["summary"] for c in doc["clusters"] for r in c["rows"]
                     if r["id"] != rid and urls.get(r["id"]) == url), None)
        if name is None:
            with sqlite3.connect(self.db_path) as conn:
                hit = conn.execute("SELECT COALESCE(short_summary, title, '') FROM published_articles "
                                   "WHERE url = ? AND id != ?", (url, rid)).fetchone()
            name = hit and (hit[0] or "(no headline)")
        if name is not None:
            raise ReviewError(409, f'that link already belongs to another story: "{name}"')

    def _section(self, doc: dict, n: object) -> dict:
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < len(doc["clusters"]):
            raise ReviewError(400, f"unknown section: {n!r}")
        return doc["clusters"][n]

    def check(self, body: dict) -> dict:
        doc = copy.deepcopy(self.doc)
        _, r = self._row(doc, body.get("id"))
        if not isinstance(body.get("checked"), bool):
            raise ReviewError(400, "checked must be true or false")
        r["checked"] = body["checked"]
        return self._save(doc)

    def edit(self, body: dict) -> dict:
        doc = copy.deepcopy(self.doc)
        _, r = self._row(doc, body.get("id"))
        field, value = body.get("field"), _clean(body.get("value"))
        if field == "kicker":
            _set(r, "kicker", "alt_kickers", "kicker_was", value)
        elif field in ("summary", "source"):
            if not value:
                raise ReviewError(400, f"the {'headline' if field == 'summary' else 'source'} can't be empty")
            r[field] = value
        elif field == "url":
            value = _link(value)
            self._check_link_free(doc, r["id"], value)
            r["url"] = value
        else:
            raise ReviewError(400, f"unknown field: {field!r}")
        return self._save(doc, value=value, alts=r["alt_kickers"])

    def title(self, body: dict) -> dict:
        doc = copy.deepcopy(self.doc)
        c, value = self._section(doc, body.get("section")), _clean(body.get("value"))
        _set(c, "title", "title_alts", "title_was", value)
        return self._save(doc, value=value, alts=c["title_alts"])

    def subtitle(self, body: dict) -> dict:
        doc, value = copy.deepcopy(self.doc), _clean(body.get("value"))
        _set(doc, "subtitle", "subtitle_alts", "subtitle_was", value)
        return self._save(doc, value=value, alts=doc["subtitle_alts"])

    def swap(self, body: dict) -> dict:
        doc = copy.deepcopy(self.doc)
        if body.get("subtitle") is True:
            d, field, alts = doc, "subtitle", "subtitle_alts"
        elif "section" in body:
            d, field, alts = self._section(doc, body["section"]), "title", "title_alts"
        else:
            d, field, alts = self._row(doc, body.get("id"))[1], "kicker", "alt_kickers"
        _swap(d, field, alts, body.get("alt"))
        return self._save(doc, value=d[field], alts=d[alts])

    def move(self, body: dict) -> dict:
        """Put a story `before` or `after` another in `section`; with neither, after the
        section's last selected story."""
        doc = copy.deepcopy(self.doc)
        c, r = self._row(doc, body.get("id"))
        to = self._section(doc, body.get("section"))
        anchor = body.get("before", body.get("after"))
        if anchor is not None and self._row(doc, anchor)[0] is not to:
            raise ReviewError(400, f"story {anchor} isn't in that section")
        if anchor != r["id"]:
            c["rows"].remove(r)
            rows = to["rows"]
            if anchor is None:
                at = max((i + 1 for i, x in enumerate(rows) if x["checked"]), default=0)
            else:
                at = [x["id"] for x in rows].index(anchor) + ("before" not in body)
            rows.insert(at, r)
        return self._save(doc, order=[x["id"] for x in to["rows"]])

    def dismiss(self, body: dict) -> dict:
        doc = copy.deepcopy(self.doc)
        _, r = self._row(doc, body.get("id"))
        r["dismissed"] = [*r["dismissed"], _clean_key(body.get("key"))]
        return self._save(doc)

    def done(self, body: dict) -> dict:
        """Write the SAVED document as the final issue; anything a stale tab sends is ignored."""
        rows = [r for c in self.doc["clusters"] for r in c["rows"]]
        n = sum(r["checked"] for r in rows)
        if not n:
            raise ReviewError(400, "Select at least one story first.")
        SavedChoices(self.run_dir / FINAL_FILE).save(final_issue(self.doc))
        back = sum(r["checked"] and r["origin"] != "kept" for r in rows)
        out = sum(not r["checked"] and r["origin"] == "kept" for r in rows)
        return {"message": f"Round 2 saved: {n} stories ({back} restored, {out} removed)."}


def _clean_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise ReviewError(400, "key must be text")
    return key


# ── page ─────────────────────────────────────────────────────────────────────

_CSS = """
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:940px;
 margin:0 auto;padding:0 16px 60px;color:#222}
header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ddd;padding:10px 0;
 z-index:10;display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;font-size:14px}
#count{font-size:17px;font-weight:600}
#count.over{color:#b00020}
header .grow{flex:1}
.views{display:flex;gap:10px}
.views label{cursor:pointer}
button,select{font:inherit;font-size:13px;padding:4px 8px;border:1px solid #999;border-radius:4px;
 background:#fff;color:#222;cursor:pointer}
#done{border-color:#2e7d32;background:#2e7d32;color:#fff;font-size:14px;padding:6px 18px}
button:disabled{opacity:.4;cursor:default}
#err{flex-basis:100%;color:#b00020}
#err:empty,.alts:empty,.hints:empty{display:none}
input[type=text],textarea{font:inherit;box-sizing:border-box;width:100%;padding:4px 6px;
 border:1px solid #ccc;border-radius:4px;background:#fff;color:#222}
input[type=text]:focus,textarea:focus{border-color:#2e7d32;outline:1px solid #2e7d32}
.unsaved{border-color:#b00020 !important;background:#fff4f4 !important}
textarea{resize:none;overflow:hidden;line-height:1.35;display:block}
#sub{margin:16px 0}
#sub>label{font-size:13px;color:#555}
section{margin-top:28px}
.head{display:flex;align-items:center;gap:10px;border-bottom:1px solid #ddd;padding-bottom:6px;
 margin-bottom:8px}
.head input{font-size:17px;font-weight:600}
.head .n{color:#666;font-size:13px;white-space:nowrap}
.row{display:flex;gap:10px;margin-bottom:10px;padding:8px 10px;border-left:3px solid #ccc}
.row.on{border-left-color:#2e7d32;background:#f1f8f1}
.row:not(.on) .f{opacity:.65}
.row.hide,section.hide{display:none}
.row>input{margin-top:7px;width:17px;height:17px;flex:none;cursor:pointer}
.body{flex:1;min-width:0}
.top,.bot{display:flex;gap:6px;align-items:center}
.top .kicker{font-weight:600}
.bot{margin-top:5px;align-items:flex-start}
.bot .source{width:170px;flex:none}
.top select{width:130px;flex:none}
.link{flex:none;font-size:13px;color:#0366d6;padding-top:5px}
.link button{font-size:12px;padding:1px 6px;margin-left:6px}
.urlrow{margin-top:5px}
.urlrow.shut{display:none}
.alts{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}
.alts button{background:#e8eefc;border-color:#c5d2ef;color:#234;text-align:left}
.note{margin-top:5px;font-size:12px;color:#666}
.head~.alts{margin-bottom:10px}
.hints{margin-top:5px;font-size:12px;color:#8a5a00}
.hints div{margin-top:2px}
.hints button{font-size:11px;padding:0 6px;margin-left:6px}
#msg{font-size:16px;margin:40px 0}
"""

_JS = r"""
const M = JSON.parse($('#data').textContent), VIEW = 'round2-view';
const el = (tag, cls, props) => Object.assign(document.createElement(tag), {className: cls || ''}, props);
const rows = () => $$('.row'), box = r => $(':scope > input', r), body = $('#issue');
const NAMES = {all: r => true, on: r => r.dataset.round1 === '1', off: r => r.dataset.round1 !== '1'};

// Saves run one at a time, in the order they were made.
let chain = Promise.resolve();
const queue = job => (chain = chain.then(job));

function paint(v) {
  for (const r of rows()) {
    const h = $('.hints', r);
    h.replaceChildren(...(v.flags[r.dataset.id] || []).map(f => {
      const d = el('div', '', {textContent: f.text});
      d.append(el('button', 'dismiss', {type: 'button', textContent: 'dismiss', value: f.key}));
      return d;
    }));
  }
  const hints = (h, list) => h.replaceChildren(...list.map(t => el('div', '', {textContent: t})));
  $$('section').forEach((s, n) => hints($('.head + .hints', s), v.titles[n]));
  hints($('#sub .hints'), v.subtitle);
}
function counts() {
  const all = rows(), n = all.filter(r => box(r).checked).length, c = $('#count');
  c.textContent = `${n} selected` + (n > M.max_items ? ` (${n - M.max_items} over ${M.max_items})` : '');
  c.classList.toggle('over', n > M.max_items);
  for (const r of all) r.classList.toggle('on', box(r).checked);
  for (const s of $$('section'))
    $('.n', s).textContent = `${$$('.row', s).filter(r => box(r).checked).length} stories`;
}
function grow(t) { t.style.height = 'auto'; t.style.height = (t.scrollHeight + 2) + 'px'; }
// Runs only when the view changes, so a row never vanishes under the click.
function view() {
  const v = $('input[name=view]:checked').value;
  for (const r of rows()) r.classList.toggle('hide', !NAMES[v](r));
  for (const s of $$('section')) s.classList.toggle('hide', !$('.row:not(.hide)', s));
  $$('.row:not(.hide) textarea').forEach(grow);
  arrows();
  sessionStorage.setItem(VIEW, v);
}
const near = (r, dir) => {
  do r = r[dir + 'ElementSibling']; while (r && (!r.classList.contains('row') || r.classList.contains('hide')));
  return r;
};
function arrows() {
  for (const r of $$('.row:not(.hide)')) {
    $('.up', r).disabled = !near(r, 'previous');
    $('.down', r).disabled = !near(r, 'next');
  }
}

function alts(holder, list) {
  holder.replaceChildren(...list.map(a => el('button', 'alt', {type: 'button', textContent: a, value: a})));
}
// A text box: `at` says what it edits, `path` where it saves.
function field(tag, cls, value, path, at, label) {
  const f = el(tag, cls, {value, autocomplete: 'off'});
  if (tag === 'input') f.type = 'text'; else f.rows = 1;
  f.setAttribute('aria-label', label);
  f.saved = value; f.save = () => ({path, at});
  return f;
}
function altsFor(f) {
  const h = f.closest('.row, section, #sub');
  return f.matches('.summary, .source, .url') ? null : $('.alts', h);
}
function accept(f, j, value) {
  f.saved = j.value;
  // Only the newest save may touch the box: an earlier reply must not undo later typing.
  if (f.value === value && document.activeElement !== f) f.value = f.sent = j.value;
  if (f.matches('.url')) $('.open', f.closest('.row')).href = j.value;
  const a = altsFor(f);
  if (a) alts(a, j.alts);
}
function saveText(f) {
  clearTimeout(f.timer);
  if (f.value === f.sent || (f.sent === undefined && f.value === f.saved)) return;
  const value = f.sent = f.value, {path, at} = f.save();
  queue(async () => {
    try {
      const j = await post(path, {...at(), value});
      f.classList.remove('unsaved');
      accept(f, j, value); paint(j.view);
      if (!$('.unsaved')) $('#err').textContent = '';
    } catch (x) {
      f.classList.add('unsaved'); if (f.sent === value) f.sent = null; fail(x);
      if (f.matches('.url')) f.parentElement.classList.remove('shut');  // keep the problem in view
    }
  });
}
const act = (path, obj, ok, undo) => queue(async () => {
  try {
    const j = await post(path, obj);
    if (!$('.unsaved')) $('#err').textContent = '';
    ok(j); paint(j.view); counts();
  } catch (x) { if (undo) undo(); counts(); fail(x); }
});

function rowEl(s) {
  const r = el('div', 'row');
  r.dataset.id = s.id; r.dataset.round1 = s.round1 ? '1' : '0';
  const b = el('input', '', {type: 'checkbox', checked: s.checked, autocomplete: 'off'});
  b.setAttribute('aria-label', 'Select');
  const at = name => () => ({id: s.id, field: name});
  const k = field('input', 'f kicker', s.kicker, '/edit', at('kicker'), 'Kicker');
  k.placeholder = 'kicker';
  const sel = el('select', 'sec'); sel.setAttribute('aria-label', 'Section');
  const link = el('span', 'link'), urlrow = el('div', 'urlrow shut');
  link.append(el('a', 'open', {href: s.url, target: '_blank', rel: 'noopener', textContent: 'open'}),
              el('button', 'editlink', {type: 'button', textContent: 'edit link'}));
  urlrow.append(field('input', 'f url', s.url, '/edit', at('url'), 'Link'));
  const top = el('div', 'top'), bot = el('div', 'bot'), main = el('div', 'body'), al = el('div', 'alts');
  top.append(k, sel, el('button', 'up', {type: 'button', textContent: '↑', title: 'Move up'}),
             el('button', 'down', {type: 'button', textContent: '↓', title: 'Move down'}));
  bot.append(field('textarea', 'f summary', s.summary, '/edit', at('summary'), 'Headline'),
             field('input', 'f source', s.source, '/edit', at('source'), 'Source'),
             link);
  alts(al, s.alts);
  main.append(top, bot, urlrow, al);
  if (s.note) main.append(el('div', 'note', {textContent: s.note}));
  main.append(el('div', 'hints'));
  r.append(b, main);
  return r;
}
function sectionNames() {
  const names = $$('section .head input').map((t, n) => t.value || `Section ${n + 1}`);
  for (const s of $$('.sec')) {
    const n = $$('section').indexOf(s.closest('section'));
    s.replaceChildren(...names.map((t, i) => new Option(t, i, false, i === n)));
  }
}

const sub = $('#sub'), subF = field('input', '', M.subtitle, '/subtitle', () => ({}), 'Subtitle');
subF.id = 'subtitle';
$('label', sub).after(subF);
alts($('.alts', sub), M.subtitle_alts);
M.sections.forEach((s, n) => {
  const sec = el('section'), head = el('div', 'head'), al = el('div', 'alts');
  head.append(field('input', 'title', s.title, '/title', () => ({section: n}), 'Section title'),
              el('span', 'n'));
  alts(al, s.alts);
  sec.append(head, el('div', 'hints'), al, ...s.rows.map(rowEl));
  body.append(sec);
});

document.addEventListener('input', e => {
  const f = e.target;
  if (!f.save) return;
  if (f.tagName === 'TEXTAREA') grow(f);
  clearTimeout(f.timer);
  f.timer = setTimeout(() => saveText(f), 600);
});
document.addEventListener('focusout', e => { if (e.target.save) saveText(e.target); });
document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.save) { e.preventDefault(); e.target.blur(); }
});
document.addEventListener('change', e => {
  const t = e.target;
  if (t.name === 'view') { view(); return; }
  if (t.classList.contains('title')) { sectionNames(); return; }
  const r = t.closest('.row');
  if (!r) return;
  if (t === box(r)) {
    const want = t.checked;
    counts();
    act('/check', {id: +r.dataset.id, checked: want}, () => {}, () => { t.checked = !want; });
  } else if (t.classList.contains('sec')) move(r, {section: +t.value});
});
function move(r, to) {
  const secs = $$('section');
  if (to.section === undefined) to.section = secs.indexOf(r.closest('section'));
  act('/move', {id: +r.dataset.id, ...to}, j => {
    const by = Object.fromEntries(rows().map(x => [x.dataset.id, x]));
    secs[to.section].append(...j.order.map(i => by[i]));
    secs[to.section].classList.remove('hide');
    sectionNames(); arrows();
    r.scrollIntoView({block: 'nearest'});
  }, sectionNames);
}
document.addEventListener('click', e => {
  const t = e.target, r = t.closest('.row');
  if (t.classList.contains('alt')) {
    const h = t.closest('.row, section, #sub');
    const f = r ? $('.kicker', r) : h === sub ? subF : $('.title', h);
    const at = r ? {id: +r.dataset.id} : h === sub ? {subtitle: true} : {section: $$('section').indexOf(h)};
    act('/swap', {...at, alt: t.value}, j => {
      f.value = f.sent = j.value; accept(f, j, j.value);
      if (!r && h !== sub) sectionNames();
    });
  } else if (t.classList.contains('editlink')) {
    if (!$('.urlrow', r).classList.toggle('shut')) $('.url', r).select();
  } else if (t.classList.contains('dismiss')) {
    act('/dismiss', {id: +r.dataset.id, key: t.value}, () => {});
  } else if (t.classList.contains('up')) move(r, {before: +near(r, 'previous').dataset.id});
  else if (t.classList.contains('down')) move(r, {after: +near(r, 'next').dataset.id});
});
$('#done').addEventListener('click', async () => {
  const btn = $('#done');
  btn.disabled = true;
  $$('input, textarea').forEach(f => { if (f.save) saveText(f); });  // includes failed ones: try again
  await chain;
  const bad = $$('.unsaved').length;
  if (bad) {
    $('#err').textContent = `${bad} edit${bad > 1 ? 's' : ''} not saved (marked in red). ` + $('#err').textContent;
    btn.disabled = false; return;
  }
  try {
    const j = await post('/done', {});
    document.body.replaceChildren(el('div', '', {id: 'msg', textContent: j.message + ' You can close this tab.'}));
  } catch (x) { fail(x); btn.disabled = false; }
});
const v0 = $(`input[name=view][value="${sessionStorage.getItem(VIEW)}"]`);
if (v0) v0.checked = true;
sectionNames(); paint(M.view); counts(); view();
"""

_PAGE = (
    "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
    f"<title>Round 2: final selection</title><style>{_CSS}</style></head><body>"
    '<header><span id="count"></span><span class="views">'
    '<label><input type="radio" name="view" value="on" checked> selected in round 1</label>'
    '<label><input type="radio" name="view" value="off"> not selected in round 1</label>'
    '<label><input type="radio" name="view" value="all"> all</label></span>'
    '<span class="grow"></span><button id="done" type="button">Done</button>'
    '<span id="err" role="alert"></span></header>'
    '<div id="sub"><label for="subtitle">Subtitle</label><div class="hints"></div>'
    '<div class="alts"></div></div><main id="issue"></main>'
    f'<script type="application/json" id="data">%DATA%</script><script>{BASE_JS}{_JS}</script>'
    "</body></html>")
