"""Make `published_articles.published_at` mean "went out in a sent beehiiv issue".

`newsagent:edition` stamps `published_at` when it renders the issue, but the editor then
cuts stories in beehiiv and sometimes adds new ones. `sync_sent` reconciles each recently
sent issue (dumped from beehiiv by skills/check/scripts/dump_draft.js `ck.startSent()`) with
the rows its edition stamped:

- matched edition: the published_at stamp, within 3 days before the send, sharing the most
  links with the issue (at least half of them). No match → no clearing; new stamps use the
  send time (local, like every other stamp).
- stamped by that edition but not in the issue → published_at cleared;
- in the issue, unstamped (or stamped later) → stamped with the edition's stamp, and
  `selected=1`; a row an EARLIER edition stamped keeps its older stamp;
- in the issue but not in the table (a story added in beehiiv) → inserted as a `manual=1`
  row (link text as title/short_summary, label as site_name, the edition's main session)
  and embedded so crossdedupe can see it;
- every story in the issue → `final_headline` (its link text as sent, "Kicker: headline")
  and `final_order` (1-based position among the issue's story links), which
  `lib.steps.bsky_share_v3` posts. A story in two issues gets the later one's.

With `out_dir`, a write also saves the issue as sent to its folder, out/editions/<stamp>/sent.json
(issues from before 2026-12-27 have no folder). `not_sent_reason` and `sync_status` answer
"did today's issue go out?" and "was the last issue synced?".

URLs are compared tracking-stripped and href-encoded (the edition md's link form).
Dry run unless `write=True`; re-running is a no-op.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from lib.check import parse
from lib.edition import _href, embed_missing_published, issue_folder
from lib.utilities import strip_tracking_params

MATCH_DAYS = 3
SHARE_HOURS = 36   # bsky_share_v3's default window: an older issue has nothing left to post
SENT_FILE = "sent.json"
_NOT_STORIES = ("bsky.app/profile/",)


def url_key(url: str) -> str:
    return _href(strip_tracking_params(url))


def _local(iso_utc: str) -> str:
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    return dt.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def sent_items(post: dict) -> list[dict]:
    """One dict per story link in a sent post: key, url, title (link text minus kicker),
    kicker, headline (full link text), order (1-based), source, section (number)
    and section_title."""
    out, seen = [], set()
    parsed = parse({"blocks": post.get("blocks") or [], "post": {}})
    titles = {s["n"]: s["headline"] or "" for s in parsed["sections"]}
    for it in parsed["items"]:
        url = (it.get("hrefs") or [None])[0]
        if not url or any(s in url for s in _NOT_STORIES):
            continue
        k = url_key(url)
        if k in seen:
            continue
        seen.add(k)
        out.append({"key": k, "url": strip_tracking_params(url),
                    "title": (it.get("summary") or "").strip(),
                    "headline": (it.get("link_text") or "").strip(), "order": len(out) + 1,
                    "kicker": it.get("kicker") or "", "source": it.get("source"),
                    "section": it["section"], "section_title": titles.get(it["section"], "")})
    return out


def _rows(conn: sqlite3.Connection) -> dict[str, dict]:
    cols = ("id", "url", "published_at", "selected", "session_id", "final_headline", "final_order")
    return {url_key(r[1]): dict(zip(cols, r)) for r in
            conn.execute(f"SELECT {', '.join(cols)} FROM published_articles")}


def _match_edition(rows: dict[str, dict], keys: set[str], sent_local: str) -> Optional[str]:
    lo = (datetime.fromisoformat(sent_local) - timedelta(days=MATCH_DAYS)).isoformat(timespec="seconds")
    overlap = Counter(r["published_at"] for k, r in rows.items()
                      if k in keys and r["published_at"] and lo <= r["published_at"] <= sent_local)
    if not overlap:
        return None
    stamp, n = overlap.most_common(1)[0]
    return stamp if 2 * n >= len(keys) else None


def _plan(rows: dict[str, dict], post: dict) -> dict:
    items = sent_items(post)
    keys = {i["key"] for i in items}
    sent_local = _local(post["sent_at"])
    ed = _match_edition(rows, keys, sent_local)
    stamp = ed or sent_local
    clear = [r["id"] for k, r in rows.items() if ed and r["published_at"] == ed and k not in keys]
    restamp, insert = [], []
    for i in items:
        r = rows.get(i["key"])
        if r is None:
            insert.append(i)
        elif not r["published_at"] or r["published_at"] > stamp or not r["selected"]:
            keep_old = r["published_at"] and r["published_at"] <= stamp
            restamp.append((r["id"], r["published_at"] if keep_old else stamp))
    sessions = Counter(r["session_id"] for r in rows.values() if ed and r["published_at"] == ed)
    session = sessions.most_common(1)[0][0] if sessions else sent_local[:10] + "-sent"
    final = [(i["key"], i["headline"], i["order"]) for i in items if i["headline"]]
    changed = sum(1 for k, h, o in final
                  if k not in rows or (rows[k]["final_headline"], rows[k]["final_order"]) != (h, o))
    return {"post_id8": post.get("post_id8"), "title": post.get("title"), "sent_at": sent_local,
            "edition": ed, "stamp": stamp, "session": session, "links": len(items),
            "clear": clear, "restamp": restamp, "insert": insert,
            "final": final, "headlines": changed}


def _newest_stamp(rows: dict[str, dict]) -> Optional[str]:
    return max((r["published_at"] for r in rows.values() if r["published_at"] and r["selected"]),
               default=None)


def _read_rows(db_path: str) -> dict[str, dict]:
    conn = sqlite3.connect(db_path)
    try:
        return _rows(conn)
    finally:
        conn.close()


def not_sent_reason(db_path: str, dump: dict, now: datetime) -> Optional[str]:
    """Why today's issue doesn't look sent, or None when it was.

    The newest edition must be among the posts sent today (or in the last 12 hours, for a late
    night): neither yesterday's issue nor some other post sent today will do. If that edition
    is too old to have anything left to share, any post sent today counts as the issue."""
    posts = [(p, _local(p["sent_at"])) for p in dump.get("posts") or []]
    late = (now - timedelta(hours=12)).isoformat(timespec="seconds")
    recent = [(p, sent) for p, sent in posts if sent[:10] == now.date().isoformat() or sent >= late]
    if not recent:
        last = max((s for _, s in posts), default=None)
        return "no issue sent today" + (f" (the last one went out {last})" if last else "")
    rows = _read_rows(db_path)
    stamp = _newest_stamp(rows)
    if stamp is None or stamp < (now - timedelta(hours=SHARE_HOURS)).isoformat(timespec="seconds"):
        return None
    for post, sent in recent:
        # an issue with no matching edition was stamped with its own send time
        if stamp == sent or _match_edition(rows, {i["key"] for i in sent_items(post)}, sent) == stamp:
            return None
    return f"the newest edition (finished {stamp}) isn't among the posts sent today"


def sync_status(db_path: str, out_dir: Path) -> dict:
    """{stamp, synced} of the last issue: whether a sync has recorded what beehiiv sent. Its
    folder says so (sent.json); an issue from before the folders, by its final headlines."""
    rows = _read_rows(db_path)
    stamp = _newest_stamp(rows)
    if stamp is None:
        return {"stamp": None, "synced": True}
    folder = issue_folder(out_dir, stamp)
    if folder.is_dir():
        return {"stamp": stamp, "synced": (folder / SENT_FILE).exists()}
    mine = [r for r in rows.values() if r["published_at"] == stamp]
    return {"stamp": stamp, "synced": 2 * sum(bool(r["final_headline"]) for r in mine) >= len(mine)}


def write_sent_record(out_dir: Path, stamp: str, post: dict) -> Optional[Path]:
    """Save the issue as beehiiv sent it to its folder; None when it has no folder."""
    folder = issue_folder(out_dir, stamp)
    if not folder.is_dir():
        return None
    sections: dict[int, dict] = {}
    for i in sent_items(post):
        sec = sections.setdefault(i["section"], {"title": i["section_title"], "items": []})
        sec["items"].append({"order": i["order"], "kicker": i["kicker"], "summary": i["title"],
                             "source": i["source"], "url": i["url"]})
    path = folder / SENT_FILE
    path.write_text(json.dumps({
        "post_id8": post.get("post_id8"), "title": post.get("title"), "sent_at": _local(post["sent_at"]),
        "sections": list(sections.values()), "blocks": post.get("blocks") or []}, ensure_ascii=False, indent=1))
    return path


def sync_sent(db_path: str, dump: dict, write: bool = False, out_dir: Optional[Path] = None) -> dict:
    """Reconcile published_at with every sent post in `dump` (oldest first)."""
    posts = sorted(dump.get("posts") or [], key=lambda p: p["sent_at"])
    out = []
    conn = sqlite3.connect(db_path)
    try:
        for post in posts:
            rows = _rows(conn)
            plan = _plan(rows, post)
            if write:
                with conn:
                    for rid in plan["clear"]:
                        conn.execute("UPDATE published_articles SET published_at=NULL WHERE id=?", (rid,))
                    for rid, ts in plan["restamp"]:
                        conn.execute("UPDATE published_articles SET published_at=?, selected=1 WHERE id=?",
                                     (ts, rid))
                    new_ids = []
                    for i in plan["insert"]:
                        cur = conn.execute(
                            "INSERT INTO published_articles (session_id, url, title, short_summary, "
                            "summary, site_name, cat, rating, selected, manual, published_at) "
                            "VALUES (?, ?, ?, ?, '', ?, 'Other', NULL, 1, 1, ?)",
                            (plan["session"], i["url"], i["title"], i["title"], i["source"] or "",
                             plan["stamp"]))
                        new_ids.append(cur.lastrowid)
                    embed_missing_published(conn, new_ids + [rid for rid, _ in plan["restamp"]])
                    ids = {k: r["id"] for k, r in rows.items()}
                    ids.update({i["key"]: nid for i, nid in zip(plan["insert"], new_ids)})
                    plan["headlines"] = sum(
                        conn.execute(
                            "UPDATE published_articles SET final_headline=?, final_order=? "
                            "WHERE id=? AND (final_headline IS NOT ? OR final_order IS NOT ?)",
                            (h, o, ids[k], h, o)).rowcount
                        for k, h, o in plan["final"])
            record = (write_sent_record(out_dir, plan["edition"], post)
                      if write and out_dir and plan["edition"] else None)
            out.append({k: plan[k] for k in ("post_id8", "title", "sent_at", "edition", "stamp", "links")}
                       | {"cleared": len(plan["clear"]), "stamped": len(plan["restamp"]),
                          "headlines": plan["headlines"], "record": record,
                          "inserted": len(plan["insert"]),
                          "inserted_urls": [i["url"] for i in plan["insert"]]})
    finally:
        conn.close()
    return {"write": write, "posts": out}
