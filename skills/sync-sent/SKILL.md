---
name: sync-sent
description: End-of-run step after sending today's beehiiv issue. Dumps the issues beehiiv actually sent (via the Claude Chrome extension), syncs published_articles with them (published_at, plus each story's final headline "Kicker: headline" and its position in the issue), and previews what lib.steps.bsky_share_v3 will post to Bluesky and X (via Buffer), flagging over-length headlines. Use when the user says they sent the issue, "after sending", "sync sent", "post the issue to bluesky/X/twitter", or "end of run". Also the dump procedure that newsagent:edition step 0 uses. Read-only in beehiiv; never posts.
compatibility: Requires the Claude Chrome extension AND a logged-in app.beehiiv.com session. No headless fallback — if Chrome is unavailable this skill reports failure and stops.
---

# newsagent:sync-sent

```
Chrome pre-flight → dump sent issues → edition --sync-sent --yes → bsky_share_v3 --dry-run → report
```

Run it once the issue has actually gone out (not merely scheduled). It writes only
`published_articles` (through `--sync-sent`) and posts nothing; the user starts the poster.

**Arguments:** none. `edition` (used by `newsagent:edition` step 0) = dump the last 7 days
with `ck.startSent(7)`, skip the "sent in the last 36h" check in step 2 and skip steps 4–5.

## 1. Chrome pre-flight

Same three checks as `newsagent:finalize` Phase 0 (load the `mcp__claude-in-chrome__*` tools
with one ToolSearch; `tabs_context_mcp{createIfEmpty:true}`; navigate to
`https://app.beehiiv.com/` and confirm `getAuth()` from
`skills/beehiiv/scripts/beehiiv_browser.js` returns a token and pub — return booleans only).
Any failure → tell the user which check failed and stop.

## 2. Dump the sent issues

1. `navigate` the tab to `https://app.beehiiv.com/posts`.
2. In `javascript_tool`, paste `skills/beehiiv/scripts/beehiiv_browser.js`, then
   `skills/check/scripts/dump_draft.js`, then call `ck.startSent(2)` → `'started'`.
3. `JSON.stringify(ck.sentStatus())` until `done: true` (wait 2s between tries). An `error`
   means the tab isn't logged in: ask the user to log in to beehiiv, then retry.
4. If no listed post has a `sent_at` within the last 36 hours → stop: "today's issue isn't
   sent yet (still scheduled?) — re-run /newsagent:sync-sent after it goes out."
5. `JSON.stringify(ck.download())` → `{file}` (`~/Downloads/beehiiv-sent-<stamp>.json`).

## 3. Sync

```bash
.venv/bin/python -m lib.steps.edition --sync-sent --yes --sent-dump <file>
```

Always pass the file from step 2.5 (never rely on the newest-file lookup). Per sent issue it
prints the matched edition and how many rows it cleared (rendered, cut before sending),
stamped (sent, not stamped), added (stories added in beehiiv → `manual=1` rows, each listed)
and how many `final_headline`/`final_order` values it set. Re-running is a no-op.

## 4. Preview

```bash
.venv/bin/python -m lib.steps.bsky_share_v3 --dry-run
```

One line per story in posting order: issue position, pending channels (`[bsky,x]`), the
headline, and `LONG bsky (n chars, truncated)` / `LONG X (…)` flags (Bluesky 300, X 256 +
URL). `X disabled` means `BUFFER_API_KEY` / `BUFFER_CHANNEL_ID` aren't set.

## 5. Report (≤ 5 lines)

Issue title + sent time; cleared / stamped / added / headlines counts; any added URLs;
stories to post; every LONG line verbatim. End with:

> To post (one story every 5 min to Bluesky + X, ~4h for 50): `.venv/bin/python -m lib.steps.bsky_share_v3`

Do **not** start the poster (it runs for hours; the user runs it in a terminal), and never
use ScheduleWakeup. To shorten a LONG headline first:
`UPDATE published_articles SET final_headline='…' WHERE url='…';`
