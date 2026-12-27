"""newsagent:check — lint a beehiiv draft dump against docs/style/.

The dump is what `skills/check/scripts/dump_draft.js` writes from the live editor
model: {"version", "post": {title, subject, subtitle, preview, status}, "blocks": [...]}.
Each block is {"type", "text", "runs": [{text, href, italic, bold}]} for text blocks,
{"type": "imageBlock", "src"} for images, {"type": "bulletList"|"orderedList",
"items": [str]} for lists, and {"type": "horizontalRule"} for content breaks.

`lint()` finds the mechanical problems deterministically (counts, structure, labels,
links, house-style §3 patterns) so the model can spend its attention on judgment calls
(typos, grammar, kickers, copy). Each finding is
    {kind, severity, item, where, old, new, explain}
where `new` is None for flag-only findings. `severity` is "error" (wrong), "warn"
(probably wrong) or "check" (a heuristic hit the model must confirm before proposing).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from lib.utilities import strip_tracking_params

STYLE_DIR = Path(__file__).resolve().parents[1] / "docs" / "style"
DEFAULT_DB = str(Path(__file__).resolve().parents[1] / "newsletter_agent.db")
FOOTER = "Follow the latest AI headlines via druce.ai on Bluesky"
MAX_ITEMS = 50
MAX_SUMMARY_WORDS = 30
MAX_KICKER_WORDS = 10
HEADLINE_WORDS = (2, 6)
SUBTITLE_WORDS = (2, 8)

TEXT_TYPES = {"paragraph", "heading"}
LIST_TYPES = {"bulletList", "orderedList"}
IMAGE_TYPES = {"imageBlock", "image"}
HR_TYPES = {"horizontalRule"}

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
TITLE_RE = re.compile(r"^AI Reading for (%s) (%s) (\d{1,2})$" % ("|".join(WEEKDAYS), "|".join(MONTHS)))


# ---------------------------------------------------------------- helpers

def _f(kind, explain, *, item=None, where=None, old=None, new=None, severity="error", suggest=None):
    """`new` = a fix to apply; `suggest` = the replacement IF a flagged problem turns out to be real."""
    return {"kind": kind, "severity": severity, "item": item, "where": where,
            "old": old, "new": new, "suggest": suggest, "explain": explain}


def _words(s: str) -> int:
    return len(s.split())


def _host(href: Optional[str]) -> Optional[str]:
    if not href:
        return None
    try:
        return urlsplit(href).hostname
    except ValueError:
        return None


def _norm_link(href: str) -> str:
    return strip_tracking_params(href).rstrip("/").lower()


def _tracking_keys(href: str) -> list[str]:
    stripped = strip_tracking_params(href)
    if stripped == href:
        return []
    query = urlsplit(href).query
    kept = set(urlsplit(stripped).query.split("&"))
    return [p.split("=", 1)[0] for p in query.split("&") if p and p not in kept]


def label_table(style_dir: Path = STYLE_DIR) -> dict[str, str]:
    """house-style §2 'Use | Not' table → {wrong form: right form}."""
    out: dict[str, str] = {}
    try:
        text = (style_dir / "house-style.md").read_text()
    except OSError:
        return out
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith("| Use ") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if len(cells) != 2:
            continue
        use, nots = (c.replace("\\|", "|") for c in cells)
        for bad in nots.split(", "):
            bad = re.sub(r" \((?:for|in) [^)]*\)$", "", bad).strip()
            if bad and bad != use:
                out[bad] = use
    return out


# ---------------------------------------------------------------- parsing

def _split_kicker(link_text: str) -> tuple[Optional[str], str]:
    """'Kicker: Summary' → (kicker, summary). A question kicker keeps its '?'."""
    i = link_text.find(": ")
    if 0 < i and _words(link_text[:i]) <= 20:
        return link_text[:i], link_text[i + 2:]
    m = re.match(r"^(.{1,140}?\?) (?=[A-Z0-9\"'“‘$])", link_text)
    if m and _words(m.group(1)) <= 20:
        return m.group(1), link_text[m.end():]
    return None, link_text


def _item_from_block(b: dict) -> dict:
    runs = b.get("runs") or []
    first = next(k for k, r in enumerate(runs) if r.get("href"))
    last = max(k for k, r in enumerate(runs) if r.get("href"))
    link_runs = runs[first:last + 1]
    hrefs = []
    for r in link_runs:
        if r.get("href") and r["href"] not in hrefs:
            hrefs.append(r["href"])
    link_text = "".join(r["text"] for r in link_runs)
    lead = "".join(r["text"] for r in runs[:first])
    tail_runs = runs[last + 1:]
    tail = "".join(r["text"] for r in tail_runs)
    kicker, summary = _split_kicker(link_text)
    m = re.match(r"^ - (.+)$", tail, re.S)
    source = m.group(1) if m else None
    label_runs = []
    if m:  # runs that make up the label (everything after " - ")
        pos = 0
        for r in tail_runs:
            end = pos + len(r["text"])
            if end > 3 and r["text"].strip():
                label_runs.append(r)
            pos = end
    return {"link_text": link_text, "kicker": kicker, "summary": summary,
            "source": source.strip() if source else None, "raw_source": source,
            "tail": tail, "lead": lead, "hrefs": hrefs, "href": hrefs[0] if hrefs else None,
            "host": _host(hrefs[0] if hrefs else None),
            "label_italic": bool(label_runs) and all(r.get("italic") for r in label_runs),
            "label_linked": any(r.get("href") for r in tail_runs)}


def _is_footer(b: dict) -> bool:
    return FOOTER.lower() in (b.get("text") or "").lower()


def parse(dump: dict) -> dict:
    """Walk the blocks → sections, items (numbered #1… in body order), stray blocks."""
    sections: list[dict] = []
    items: list[dict] = []
    stray: list[dict] = []  # {kind, block, text, section, after_item}
    footer_at = None
    footer_break = False
    pending_break = False
    cur = {"n": 0, "headline": None, "block": None, "images": [], "items": [],
           "break_before": False, "first_content": None}
    sections.append(cur)
    blocks = dump.get("blocks") or []

    def new_section(headline, bi, broke):
        nonlocal cur
        cur = {"n": len(sections), "headline": headline, "block": bi, "images": [], "items": [],
               "break_before": broke, "first_content": None}
        sections.append(cur)

    for bi, b in enumerate(blocks):
        t = b.get("type")
        text = (b.get("text") or "").strip()
        if t in HR_TYPES:
            if pending_break:
                stray.append({"kind": "double_break", "block": bi, "text": "", "section": cur["n"],
                              "after_item": items[-1]["n"] if items else None})
            pending_break = True
            continue
        if t == "paragraph" and not text and not b.get("runs"):
            continue  # truly empty paragraph: beehiiv adds these freely
        if t == "paragraph" and _is_footer(b):
            footer_at, footer_break = bi, pending_break  # house style: a break above the footer
            pending_break = False
            continue
        if t == "heading":
            new_section(text, bi, pending_break)
            pending_break = False
            continue
        if pending_break:  # a break not followed by a headline starts an untitled section
            new_section("", bi, True)
            pending_break = False
        if cur["first_content"] is None:
            cur["first_content"] = t
        if t in IMAGE_TYPES:
            cur["images"].append({"block": bi, "before_item": len(items) + 1,
                                  "first": not cur["items"] and not cur["images"]})
            continue
        if t in LIST_TYPES:
            stray.append({"kind": "list", "block": bi, "text": " | ".join(b.get("items") or []),
                          "section": cur["n"], "after_item": items[-1]["n"] if items else None})
            continue
        if t == "paragraph":
            runs = b.get("runs") or []
            if any(r.get("href") for r in runs):
                it = _item_from_block(b)
                it.update(n=len(items) + 1, block=bi, section=cur["n"], aside=None, aside_blocks=[])
                items.append(it)
                cur["items"].append(it["n"])
                continue
            if text and runs and all(r.get("italic") for r in runs if r["text"].strip()) and items \
                    and items[-1]["section"] == cur["n"]:
                prev = items[-1]
                prev["aside"] = (prev["aside"] + "\n" + text) if prev["aside"] else text
                prev["aside_blocks"].append(bi)
                continue
            stray.append({"kind": "text", "block": bi, "text": text, "section": cur["n"],
                          "after_item": items[-1]["n"] if items else None})
            continue
        if text:  # embeds etc. with text are recorded, not flagged
            stray.append({"kind": "embed:" + str(t), "block": bi, "text": text, "section": cur["n"],
                          "after_item": items[-1]["n"] if items else None})
    if not sections[0]["items"] and not sections[0]["images"]:
        sections.pop(0)
    last_content = max((i for i, b in enumerate(blocks)
                        if (b.get("text") or "").strip() or b.get("type") in IMAGE_TYPES | LIST_TYPES),
                       default=None)
    return {"sections": sections, "items": items, "stray": stray, "footer_at": footer_at,
            "footer_break": footer_break,
            "footer_last": footer_at is not None and footer_at == last_content}


# ---------------------------------------------------------------- mechanics

_CURLY = {"‘": "'", "’": "'", "“": '"', "”": '"'}
_MONEY_RE = re.compile(r"\$(\d+(?:\.\d+)?)\s?(bn|mn|tn|B|b|M|m|T|t)\b")
_MONEY_WORD = {"bn": "billion", "b": "billion", "mn": "million", "m": "million", "tn": "trillion", "t": "trillion"}
_AP_MONTH = {"January": "Jan.", "February": "Feb.", "August": "Aug.", "September": "Sept.",
             "October": "Oct.", "November": "Nov.", "December": "Dec."}
_ABBR_OK = {"Jan": "Jan.", "Feb": "Feb.", "Aug": "Aug.", "Sep": "Sept.", "Sept": "Sept.",
            "Oct": "Oct.", "Nov": "Nov.", "Dec": "Dec."}
_ABBR_FULL = {"Mar": "March", "Apr": "April", "Jun": "June", "Jul": "July"}
_UNITS = {"GW", "MW", "kW", "KW", "GB", "TB", "MB", "PB", "ms", "nm", "GHz", "MHz", "kg", "km", "mph", "B", "M",
          "million", "billion", "trillion"}
_BRIT = {"centre": "center", "centres": "centers", "centred": "centered", "defence": "defense",
         "defences": "defenses", "behaviour": "behavior", "behaviours": "behaviors",
         "labour": "labor", "favour": "favor", "favourite": "favorite", "colour": "color",
         "programme": "program", "programmes": "programs", "cheque": "check", "catalogue": "catalog",
         "travelled": "traveled", "modelling": "modeling", "labelled": "labeled", "cancelled": "canceled",
         "licence": "license", "analyse": "analyze", "analysed": "analyzed", "analyses": "analyzes",
         "analysing": "analyzing", "neighbour": "neighbor", "neighbours": "neighbors", "honour": "honor",
         "rumour": "rumor", "rumours": "rumors", "fulfil": "fulfill", "grey": "gray", "tyre": "tire"}
_ISE_STEMS = ["real", "organ", "recogn", "priorit", "optim", "critic", "emphas", "summar", "util",
              "minim", "maxim", "author", "apolog", "standard", "capital", "monet", "digit", "central",
              "legal", "normal", "scrutin", "mobil", "penal", "subsid", "weapon", "industrial",
              "commercial", "democrat", "character", "categor", "special", "global", "modern"]
for _s in _ISE_STEMS:
    for _a, _b in (("ise", "ize"), ("ises", "izes"), ("ised", "ized"), ("ising", "izing"),
                   ("isation", "ization"), ("isations", "izations")):
        _BRIT[_s + _a] = _s + _b


def _token_at(s: str, i: int) -> str:
    a = i
    while a > 0 and not s[a - 1].isspace():
        a -= 1
    b = i
    while b < len(s) and not s[b].isspace():
        b += 1
    return s[a:b]


def _match_case(word: str, repl: str) -> str:
    return repl[0].upper() + repl[1:] if word[:1].isupper() else repl


def _mechanics(text: str, n: Optional[int], where: str, *, summary: bool) -> list[dict]:
    """House-style §3 pattern checks on one piece of text (a summary, kicker, label, …)."""
    out: list[dict] = []
    seen: set[tuple] = set()

    def add(kind, old, new, explain, severity="error"):
        if (kind, old) in seen:
            return
        seen.add((kind, old))
        out.append(_f(kind, explain, item=n, where=where, old=old, new=new, severity=severity))

    for i, ch in enumerate(text):
        if ch in _CURLY:
            tok = _token_at(text, i)
            add("curly_quotes", tok, "".join(_CURLY.get(c, c) for c in tok), "straight quotes (§3)")
    for m in re.finditer(r"(?<![\w.])(A\.I\.|U\.S\.|U\.K\.|U\.N\.)(?!\w)", text):
        add("abbrev", m.group(1), m.group(1).replace(".", ""), "AI, US, UK, UN without periods (§3)")
    for m in _MONEY_RE.finditer(text):
        add("money", m.group(0), f"${m.group(1)} {_MONEY_WORD[m.group(2).lower()]}", "money as $40 billion (§3)")
    for m in re.finditer(r"(\d[\d.,]*) ?(percent|per cent)\b", text):
        add("percent", m.group(0), m.group(1) + "%", "% not percent (§3)")
    for m in re.finditer(r"\b(%s) (\d{1,2})\b(?![\d:])" % "|".join(_AP_MONTH), text):
        add("date", m.group(0), f"{_AP_MONTH[m.group(1)]} {m.group(2)}", "AP dates: abbreviate the month with a day (§3)")
    for m in re.finditer(r"\b(Jan|Feb|Aug|Sept|Sep|Oct|Nov|Dec)(\.?) (\d{1,2})\b(?!\d)", text):
        right = f"{_ABBR_OK[m.group(1)]} {m.group(3)}"
        if m.group(0) != right:
            add("date", m.group(0), right, "AP month abbreviation (§3)")
    for m in re.finditer(r"\b(Mar|Apr|Jun|Jul)\.? (\d{1,2})\b(?!\d)", text):
        add("date", m.group(0), f"{_ABBR_FULL[m.group(1)]} {m.group(2)}", "never abbreviate March–July (§3)")
    for m in re.finditer(r"(\d[\d.,]*[%x]?)–(\d[\d.,]*[%x]?)", text):
        add("dash", m.group(0), m.group(0).replace("–", "-"), "ranges take a hyphen, not an en dash (§3)")
    for m in re.finditer(r"\b[A-Za-z]+\b", text):
        w = m.group(0)
        if w.lower() in _BRIT:
            add("spelling", w, _match_case(w, _BRIT[w.lower()]), "American spelling (§3)" +
                ("" if summary else "; in a kicker or headline it may be the joke (a title's spelling), so confirm"),
                "error" if summary else "check")
    for m in re.finditer(r"\b(\w+) \1\b", text, re.I):
        if m.group(1).lower() not in {"that", "had", "is"}:
            add("typo", m.group(0), m.group(1), "repeated word")
    for m in re.finditer(r"(\S+) {2,}(\S+)", text):
        add("typo", m.group(0), f"{m.group(1)} {m.group(2)}", "double space")
    if not summary:
        return out
    if "—" in text or " -- " in text:
        add("em_dash", "—" if "—" in text else "--", None,
            "no em dashes in summaries; reword with a comma or semicolon (§3)", "warn")
    for m in re.finditer(r",[^,;]{1,40}, (and|or) ", text):
        seg = m.group(0)
        tail = seg[:-len(m.group(1)) - 3].rsplit(" ", 1)[-1]
        add("serial_comma", f"{tail}, {m.group(1)}", f"{tail} {m.group(1)}",
            "possible serial comma (§3: none); confirm it ends a list", "check")
    for m in re.finditer(r"(?<![\w$.,/-])([1-9])(?![\w%.,/:'-]) (\S+)", text):
        prev = text[:m.start()].rstrip().rsplit(" ", 1)[-1] if m.start() else ""
        nxt = m.group(2).strip(",.;:")
        if nxt in _UNITS or (prev[:1].isupper() and m.start() > 0) or prev.lower() in {"no.", "series", "phase", "version", "v"}:
            continue
        add("number", f"{m.group(1)} {nxt}", None, "spell out one through nine (§3); confirm it is a count", "check")
    return out


def _summary_checks(it: dict) -> list[dict]:
    n, s, k = it["n"], it["summary"], it["kicker"]
    out = _mechanics(s, n, "summary", summary=True)
    if k:
        out += _mechanics(k, n, "kicker", summary=False)
        if _words(k) > MAX_KICKER_WORDS:
            out.append(_f("kicker_length", f"kicker is {_words(k)} words (1–7; up to 10 for ventriloquism/deadpan)",
                          item=n, where="kicker", old=k, severity="warn"))
    else:
        m = re.match(r"^([^:]{1,60}?)( - | – | — |; |\. )(?=[A-Z])", s)
        if m and _words(m.group(1)) <= 7:
            out.append(_f("kicker_delimiter", "kicker delimiter must be ': ' (§2)", item=n, where="kicker",
                          old=m.group(1) + m.group(2).rstrip(), new=m.group(1) + ":",
                          severity="warn" if m.group(2) == ". " else "error"))
    w = _words(s)
    if w > MAX_SUMMARY_WORDS:
        out.append(_f("summary_length", f"summary is {w} words (15–25, hard cap 30)", item=n, where="summary",
                      severity="warn"))
    st = s.rstrip()
    if st.endswith(".") and not st.endswith("...") and not re.search(r"\b(?:[A-Z]\.){2,}$|\b(?:Inc|Co|Corp|Jr|Sr|Ltd)\.$", st):
        old = " ".join(st.split()[-2:])
        out.append(_f("terminal_period", "no terminal period (§2)", item=n, where="summary", old=old, new=old[:-1]))
    words = [x for x in re.findall(r"[A-Za-z][\w'’-]*", s)][1:]
    if len(words) >= 6 and sum(x[0].isupper() for x in words) / len(words) >= 0.6:
        out.append(_f("title_case", "summary looks like the source's Title Case headline; rewrite as a summary (§2)",
                      item=n, where="summary", severity="warn"))
    return out


def _sq(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def site_sql(host: Optional[str], name: str, db_path: Optional[str] = DEFAULT_DB) -> Optional[str]:
    """SQL that makes `sites` name this host `name` (the source label future editions get), or None
    when it already does. Updates every matching row (www. and bare); inserts the bare domain if none.
    A Substack is its own publication: only its own row counts, never the shared substack.com one."""
    import sqlite3
    from lib.sources import _candidate_domains
    if not host:
        return None
    cands = _candidate_domains(host.lower())
    if host.lower().endswith(".substack.com"):
        cands = [c for c in cands if c != "substack.com"]
    rows: list[tuple[str, Optional[str]]] = []
    if db_path and Path(db_path).exists():
        try:
            with sqlite3.connect(db_path) as c:
                rows = c.execute(f"SELECT domain, name FROM sites WHERE domain IN ({','.join('?' * len(cands))})",
                                 cands).fetchall()
        except sqlite3.Error:
            rows = []
    named = {d: n for d, n in rows if n}
    current = next((named[c] for c in cands if c in named), None)
    if current == name:
        return None
    if rows:
        doms = sorted((d for d, _ in rows), key=cands.index)
        return f"UPDATE sites SET name = {_sq(name)} WHERE domain IN ({', '.join(map(_sq, doms))});"
    bare = cands[1] if len(cands) > 1 and cands[0].startswith("www.") else cands[0]
    return f"INSERT INTO sites (domain, name) VALUES ({_sq(bare)}, {_sq(name)});"


def _label_checks(it: dict, table: dict[str, str], db_path: Optional[str] = DEFAULT_DB) -> list[dict]:
    n, out = it["n"], []
    if it["lead"].strip():
        out.append(_f("extraneous", f"text before the link: {it['lead'].strip()[:60]!r}", item=n,
                      where="item", old=it["lead"].strip()))
    if len(it["hrefs"]) > 1:
        out.append(_f("link_split", f"link text carries {len(it['hrefs'])} different links; one per item",
                      item=n, where="link", severity="error"))
    if it["source"] is None:
        out.append(_f("label_format", f"no ' - _Source_' after the link (tail: {it['tail'][:40]!r})",
                      item=n, where="label"))
        return out
    if it["label_linked"]:
        out.append(_f("label_format", "source label is linked; it should be plain italic text", item=n, where="label"))
    elif not it["label_italic"]:
        out.append(_f("label_format", "source label is not italic; select it and press Cmd-I in beehiiv",
                      item=n, where="label", old=it["source"]))
    if it["raw_source"] != it["source"]:
        out.append(_f("label_format", "stray space inside the source label", item=n, where="label",
                      old=it["raw_source"], new=it["source"]))
    if it["source"] in table:
        f = _f("label_table", "source label per the §2 table", item=n, where="label",
               old=it["source"], new=table[it["source"]])
        f["sql"] = site_sql(it["host"], table[it["source"]], db_path)
        out.append(f)
    out += _mechanics(it["source"], n, "label", summary=False)
    return out


def _post_checks(post: dict, today: date) -> list[dict]:
    out = []
    title, subject = (post.get("title") or "").strip(), (post.get("subject") or "").strip()
    m = TITLE_RE.match(title)
    if not m:
        out.append(_f("title", f"title {title!r} is not 'AI Reading for <Weekday> <Month> <D>'", where="post.title"))
    else:
        wd, mon, day = m.group(1), MONTHS.index(m.group(2)) + 1, int(m.group(3))
        cands = []
        for y in (today.year - 1, today.year, today.year + 1):
            try:
                cands.append(date(y, mon, day))
            except ValueError:
                pass
        if cands:
            d = min(cands, key=lambda c: abs((c - today).days))
            if WEEKDAYS[d.weekday()] != wd:
                out.append(_f("title", f"{m.group(2)} {day}, {d.year} is a {WEEKDAYS[d.weekday()]}, not a {wd}",
                              where="post.title"))
    if subject != title:
        out.append(_f("subject", f"email subject {subject!r} differs from the title; set it in beehiiv Settings",
                      where="post.subject"))
    sub = (post.get("subtitle") or "").strip()
    prev = (post.get("preview") or "").strip()
    if not sub:
        out.append(_f("subtitle", "no subtitle (preheader); set it in beehiiv Settings", where="post.subtitle"))
    else:
        if re.search(r"\byou are\b|\bnewsletter\b|\bprompt\b|\binstructions?\b", sub, re.I):
            out.append(_f("subtitle", f"subtitle looks like prompt text: {sub[:60]!r} (§6.1)", where="post.subtitle"))
        lo, hi = SUBTITLE_WORDS
        if not lo <= _words(sub) <= hi:
            out.append(_f("subtitle", f"subtitle is {_words(sub)} words ({lo}–{hi})", where="post.subtitle",
                          severity="warn"))
        out += [dict(f, where="post.subtitle") for f in _mechanics(sub, None, "subtitle", summary=False)]
    if sub and prev != sub:
        out.append(_f("preview", f"email preview text {prev[:50]!r} differs from the subtitle",
                      where="post.preview", severity="warn"))
    return out


# ---------------------------------------------------------------- cross-item names

_MODEL_RES = (
    re.compile(r"\b([A-Z][A-Za-z]+)[- ](\d+(?:\.\d+)+|\d+)(?: ([A-Z][a-z]+))?\b"),   # GPT-6.3 Astra, Gemini 4 Neon
    re.compile(r"\b([A-Z][A-Za-z]+) ([A-Z][a-z]+) (\d+(?:\.\d+)*)\b"),                 # Claude Fable 5.2
)


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _name_variants(items: list[dict]) -> list[dict]:
    """Inconsistencies across summaries that aren't obvious errors: the same model family at
    different versions (GPT-6.2 vs GPT-6.3 Astra), and a name spelled once one way and more
    often another (Helios vs Helium). Flag only: both forms may be right."""
    out: list[dict] = []
    # model versions: key = family words without the version
    fam: dict[tuple, dict[str, list[int]]] = {}
    for it in items:
        s = it["summary"]
        for m in _MODEL_RES[0].finditer(s):
            name, ver, suf = m.group(1), m.group(2), m.group(3) or ""
            if "." not in ver and not suf:
                continue  # "Windows 11", "Nasdaq 100": too generic without a dotted version or a model name
            fam.setdefault((name, suf), {}).setdefault(m.group(0), []).append(it["n"])
        for m in _MODEL_RES[1].finditer(s):
            fam.setdefault((m.group(1), m.group(2)), {}).setdefault(m.group(0), []).append(it["n"])
    for forms in fam.values():
        if len(forms) < 2:
            continue
        ranked = sorted(forms.items(), key=lambda kv: (-len(set(kv[1])), min(kv[1])))
        main, main_items = ranked[0]
        for form, its in ranked[1:]:
            for n in sorted(set(its)):
                rest = sorted(set(main_items) - {n})
                if not rest:  # one summary comparing two versions
                    continue
                others = ", ".join(f"#{k}" for k in rest)
                verb = "says" if len(rest) == 1 else "say"
                out.append(_f("name_variant", f"#{n} says {form}; {others} {verb} {main}. Both may be right "
                              "(different versions); check the source", item=n, where="summary", old=form,
                              severity="warn", suggest=main))
    # spelling outliers among proper nouns
    seen: dict[str, set[int]] = {}
    for it in items:
        for w in re.findall(r"\b[A-Z][a-zA-Z]{4,}\b", re.sub(r"['’]s\b", "", it["summary"])):
            seen.setdefault(w, set()).add(it["n"])
    for a, a_items in seen.items():
        for b, b_items in seen.items():
            if a == b or len(b_items) < 2 or len(a_items) >= len(b_items) or a[:3] != b[:3]:
                continue
            if abs(len(a) - len(b)) > 2 or a.rstrip("s") == b.rstrip("s") or a + "es" == b or b + "es" == a:
                continue
            if _lev(a, b) <= 2:
                for n in sorted(a_items):
                    out.append(_f("name_variant", f"#{n} spells it {a}; " + ", ".join(f"#{k}" for k in sorted(b_items))
                                  + f" spell it {b}. Fix if the others settle it, otherwise check the source",
                                  item=n, where="summary", old=a, severity="warn", suggest=b))
    return out


# ---------------------------------------------------------------- lint

def lint(dump: dict, today: Optional[date] = None, db_path: Optional[str] = DEFAULT_DB) -> dict:
    p = parse(dump)
    items, sections = p["items"], p["sections"]
    fetched = dump.get("fetched_at")
    if today is None:
        try:
            today = datetime.fromisoformat(fetched.replace("Z", "+00:00")).date() if fetched else date.today()
        except ValueError:
            today = date.today()
    table = label_table()
    F: list[dict] = []

    if len(items) > MAX_ITEMS:
        F.append(_f("item_count", f"{len(items)} items, over the {MAX_ITEMS} limit: cut {len(items) - MAX_ITEMS}",
                    where="issue"))

    heads_seen: dict[str, int] = {}
    for si, s in enumerate(sections):
        label = f"S{s['n']}"
        first_item = s["items"][0] if s["items"] else None
        if not s["headline"]:
            F.append(_f("missing_section_title",
                        "section has no headline" + (f" (starts at #{first_item})" if first_item else ""),
                        item=first_item, where=label))
        else:
            h, w = s["headline"], _words(s["headline"])
            lo, hi = HEADLINE_WORDS
            if not lo <= w <= hi:
                F.append(_f("headline_length", f"headline is {w} words ({lo}–{hi})", where=label, old=h,
                            severity="warn"))
            if re.search(r"[.!:;,]$", h) and not h.endswith("..."):  # a question keeps its ? (§1)
                F.append(_f("headline_punctuation", "no terminal punctuation on section headlines (§1)",
                            where=label, old=h, new=h[:-1]))
            ws = h.split()
            if len(ws) >= 3 and all(x[:1].isupper() or not x[:1].isalpha() for x in ws):
                F.append(_f("headline_case", "every word capitalized; use sentence case unless a title's own "
                            "capitalization is the joke (§1)", where=label, old=h, severity="check"))
            key = h.lower().strip()
            if key in heads_seen:
                F.append(_f("headline_repeat", f"repeats the S{heads_seen[key]} headline", where=label, old=h))
            heads_seen.setdefault(key, s["n"])
            F += [dict(f, where=label) for f in _mechanics(h, None, label, summary=False)]
            if si > 0 and not s["break_before"]:
                F.append(_f("content_break", "no content break before this section", where=label, severity="warn"))
        if not s["images"] and s["items"]:
            F.append(_f("missing_image", f"no image in {label}" + (f" ({s['headline']!r})" if s["headline"] else ""),
                        item=first_item, where=label, severity="warn"))
        elif len(s["images"]) > 1:
            pos = ", ".join(f"before #{im['before_item']}" if im["before_item"] in s["items"] else "at the end"
                            for im in s["images"][1:])
            F.append(_f("extra_images", f"{len(s['images'])} images in {label}; keep one under the headline, "
                        f"delete the others ({pos})", item=first_item, where=label))
        if s["images"] and not s["images"][0]["first"]:
            F.append(_f("image_position", "the section image isn't directly under the headline",
                        item=first_item, where=label, severity="warn"))

    lists = [st for st in p["stray"] if st["kind"] == "list"]
    if len(lists) > 5:  # a raw import: group the editor notes instead of one flag per list
        labels: dict[str, int] = {}
        for st in lists:
            for part in st["text"].split(" | "):
                m = re.match(r"^([A-Z][\w ]{0,20}):", part)
                if m:
                    labels[m.group(1)] = labels.get(m.group(1), 0) + 1
        top = ", ".join(f"{k} ×{v}" for k, v in sorted(labels.items(), key=lambda kv: -kv[1])[:8])
        F.append(_f("extraneous", f"{len(lists)} editor-note lists left in the body ({top}); delete them in beehiiv",
                    where="issue", old=f"{len(lists)} note lists"))
    for st in p["stray"]:
        where = f"S{st['section']}" + (f" after #{st['after_item']}" if st["after_item"] else "")
        if st["kind"] == "list" and len(lists) > 5:
            continue
        if st["kind"] == "list":
            F.append(_f("extraneous", f"editor-note list left in the body: {st['text'][:80]!r}",
                        item=st["after_item"], where=where, old=st["text"][:80]))
        elif st["kind"] == "text":
            F.append(_f("extraneous", f"stray text: {st['text'][:80]!r}", item=st["after_item"], where=where,
                        old=st["text"][:80]))
        elif st["kind"] == "double_break":
            F.append(_f("extraneous", "two content breaks in a row", item=st["after_item"], where=where,
                        severity="warn"))

    if p["footer_at"] is None:
        F.append(_f("footer", f"footer missing: {FOOTER!r}", where="footer"))
    elif not p["footer_last"]:
        F.append(_f("footer", "footer is not the last block", where="footer", severity="warn"))
    if p["footer_at"] is not None and not p["footer_break"]:
        F.append(_f("content_break", "no content break above the footer", where="footer", severity="warn"))

    seen_links: dict[str, int] = {}
    for it in items:
        F += _summary_checks(it)
        F += _label_checks(it, table, db_path)
        if it["aside"]:
            F += [dict(f, where="aside", severity="warn") for f in _mechanics(it["aside"], it["n"], "aside", summary=False)
                  if f["kind"] in {"typo"}]
        for href in it["hrefs"]:
            keys = _tracking_keys(href)
            if keys:
                F.append(_f("tracking_params", f"link carries tracking params {', '.join(keys)}; remove them in "
                            "beehiiv's link editor (/fix edits text, not URLs). Keep gift/accessToken params.",
                            item=it["n"], where="link", suggest=strip_tracking_params(href)))
        if it["href"]:
            k = _norm_link(it["href"])
            if k in seen_links:
                F.append(_f("duplicate_link", f"same link as #{seen_links[k]}", item=it["n"], where="link",
                            severity="warn"))
            seen_links.setdefault(k, it["n"])

    F += _name_variants(items)
    F += _post_checks(dump.get("post") or {}, today)
    sev = {"error": 0, "warn": 1, "check": 2}
    F.sort(key=lambda f: (f["item"] is None and f["where"] != "issue", f["item"] or 0, sev[f["severity"]]))
    counts = {"items": len(items), "sections": len([s for s in sections if s["headline"] or s["items"]]),
              "images": sum(len(s["images"]) for s in sections),
              "asides": sum(1 for it in items if it["aside"]), "findings": len(F),
              "section_sizes": [len(s["items"]) for s in sections if s["headline"] or s["items"]],
              "fixable": sum(1 for f in F if f["new"] is not None and f["severity"] != "check")}
    return {"counts": counts, "post": dump.get("post") or {}, "sections": [
        {k: s[k] for k in ("n", "headline", "items")} | {"images": len(s["images"])} for s in sections],
        "items": [{k: it[k] for k in ("n", "section", "kicker", "summary", "source", "host", "aside", "block")}
                  | {"find": _find_text(it)} for it in items], "findings": F}


def _find_text(it: dict) -> str:
    """The item's first three words, for finding it in beehiiv (Cmd-F)."""
    text = f"{it['kicker']}: {it['summary']}" if it["kicker"] else (it["summary"] or "")
    return " ".join(text.split()[:3])


def render_view(res: dict) -> str:
    """Compact numbered view of the draft for the model's read-through."""
    post = res["post"]
    lines = [f"POST title: {post.get('title')!r} | subject: {post.get('subject')!r}",
             f"     subtitle: {post.get('subtitle')!r} | preview: {post.get('preview')!r}",
             f"COUNTS {res['counts']}", ""]
    by_sec: dict[int, list[dict]] = {}
    for it in res["items"]:
        by_sec.setdefault(it["section"], []).append(it)
    for s in res["sections"]:
        lines.append(f"## S{s['n']} {s['headline'] or '(NO HEADLINE)'}  [images: {s['images']}]")
        for it in by_sec.get(s["n"], []):
            k = f"{it['kicker']} :: " if it["kicker"] else "(no kicker) :: "
            lines.append(f"#{it['n']} {k}{it['summary']} ({_words(it['summary'])}w) - {it['source']}  <{it['host']}>")
            if it["aside"]:
                lines.append(f"   aside: {it['aside']}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- fix lines

_FIX_RE = re.compile(r'^\s*(?:if wrong:\s*)?#?(S\d+|\d+)\b[^"]*?"(.*)"\s*(?:→|->|=>)\s*"(.*?)"(?:\s*\(.*\))?\s*$')


def parse_fix_lines(text: str) -> list[tuple]:
    """`N: "old" → "new" (why)` (an item) or `S7: …` (section 7's headline) → (ref, old, new)."""
    out = []
    for line in text.splitlines():
        m = _FIX_RE.match(line)
        if m:
            ref = m.group(1)
            out.append((int(ref) if ref.isdigit() else ref, m.group(2), m.group(3)))
    return out


_OK_RE = re.compile(r"^\s*#?(\d+):\s*ok\s*(?:\(.*\))?\s*$", re.I)


def check_sentences(text: str, item_ns: list[int]) -> list[str]:
    """Problems with a sentence-pass file, [] when it is complete: every item needs `N: ok`
    (optionally with a note in parentheses) or one or more `N: "old" → "new" (why)` lines."""
    errs, oks, fixed = [], set(), set()
    for line in text.splitlines():
        if not line.strip():
            continue
        m, fx = _OK_RE.match(line), parse_fix_lines(line)
        if m:
            oks.add(int(m.group(1)))
        elif fx:
            fixed.add(fx[0][0])
        else:
            errs.append(f"not `N: ok` or a fix line: {line.strip()[:80]}")
    errs += [f"#{n}: no such item" for n in sorted((oks | fixed) - set(item_ns), key=str)]
    errs += [f"#{n}: marked ok and given a fix" for n in sorted(oks & fixed)]
    missing = [n for n in item_ns if n not in oks | fixed]
    if missing:
        errs.append("missing: " + ", ".join(map(str, missing)))
    return errs


def _flat(b: dict) -> tuple[str, list]:
    t, marks = "", []
    for r in b.get("runs") or []:
        key = (r.get("href"), bool(r.get("italic")), bool(r.get("bold")))
        t += r["text"]
        marks += [key] * len(r["text"])
    if not b.get("runs") and b.get("text"):
        t, marks = b["text"], [None] * len(b["text"])
    return t, marks


def verify_fixes(dump: dict, fixes: list[tuple[int, str, str]]) -> list[dict]:
    """Can newsagent:fix apply each fix? old must occur once in the draft, inside one mark run."""
    blocks = dump.get("blocks") or []
    p = parse(dump)
    ref_blocks: dict = {it["n"]: [it["block"]] + it["aside_blocks"] for it in p["items"]}
    ref_blocks.update({f"S{s['n']}": [s["block"]] for s in p["sections"] if s["block"] is not None})
    flat = [_flat(b) if b.get("type") in TEXT_TYPES else
            (" | ".join(b.get("items") or []), None) for b in blocks]
    rows = []
    for n, old, new in fixes:
        hits = []
        for bi, (t, marks) in enumerate(flat):
            k = t.find(old) if old else -1
            while k >= 0:
                uni = marks is None or len(set(marks[k:k + len(old)])) <= 1
                hits.append((bi, uni))
                k = t.find(old, k + 1)
        in_item = [h for h in hits if h[0] in ref_blocks.get(n, [])]
        row = {"item": n, "old": old, "new": new, "n": len(hits), "n_in_item": len(in_item),
               "uniform": all(u for _, u in (in_item or hits)) if hits else None}
        if not hits:
            row["already"] = any(new and new in t for t, _ in flat)
        row["ok"] = len(hits) == 1 and bool(row["uniform"])
        rows.append(row)
    return rows
