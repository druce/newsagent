---
name: sync-sent
description: The one command to run after sending today's beehiiv issue. Confirms via the Claude Chrome extension that today's issue went out (stops if not), syncs published_articles with what beehiiv sent (published_at, plus each story's final headline "Kicker: headline" and its position), saves the issue as sent, then starts posting its stories to Bluesky and X (via Buffer) in the background, one every 5 minutes, WITHOUT asking again. Running it is the go-ahead to post. `--no-share` syncs only. The `edition` argument, used by newsagent:edition step 0, only dumps and syncs, and never posts. Use when the user says they sent the issue, "after sending", "sync sent", "post the issue to bluesky/X/twitter", or "end of run"; if they only want the sync, use `--no-share`. Read-only in beehiiv.
compatibility: Requires the Claude Chrome extension AND a logged-in app.beehiiv.com session. No headless fallback — if Chrome is unavailable this skill reports failure and stops.
---

# newsagent:sync-sent

```
Chrome pre-flight → dump sent issues → edition --sync-sent --today --yes → bsky_share_v3 --detach → report
```

Run it once the issue has actually gone out (not merely scheduled).

| Argument | What it does |
|---|---|
| none | Everything below. **Running the command is the user's go-ahead to post: don't ask for a second confirmation.** |
| `--no-share` | Steps 1–3 and the report. Never run step 4. This puts posting off, it doesn't cancel it: the stories go out with the next posting run within 36 hours, or right away if a poster is already running (step 3 prints a `note:`). Say so in the report. |
| `edition` | For `newsagent:edition` step 0 only: steps 1–3 with the changes marked *edition*, then return to that skill. **Never run step 4: this mode must not post anything.** |

*edition:* on **any** failure in steps 1–3, don't ask the user and don't stop the run: go back to
the edition skill, which reports it and carries on at its Step 1. Nobody may be watching.

Post only when this skill was run for that purpose, with no argument. If any step before 4
fails or stops, step 4 doesn't run.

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
   *edition:* `ck.startSent(7)`.
3. `JSON.stringify(ck.sentStatus())` until `done: true` (wait 2s between tries). An `error`
   means the tab isn't logged in: ask the user to log in to beehiiv, then retry.
4. `JSON.stringify(ck.download())` → `{file}` (`~/Downloads/beehiiv-sent-<stamp>.json`).

## 3. Confirm it went out, and sync

```bash
.venv/bin/python -m lib.steps.edition --sync-sent --today --yes --sent-dump <file>
```

*edition:* leave out `--today`.

Always pass the file from step 2.4 (never rely on the newest-file lookup).

`--today` checks the dump first: an issue was sent today (or in the last 12 hours), and it is the
newest edition; another post sent today doesn't count. If not, it exits 1 with the reason and writes nothing → relay the reason
(scheduled but not out yet, usually) and **stop; don't post**. Never drop `--today` to get past
it. If the user says the issue they sent isn't the one `/newsagent:edition` made, offer
`--no-share` without `--today`; they can post afterwards with the step 4 command.

Per sent issue it prints the matched edition and how many rows it cleared (finished, cut before
sending), stamped (sent, not stamped), added (stories added in beehiiv → `manual=1` rows, each
listed) and how many `final_headline`/`final_order` values it set. It also saves the issue as
sent to its folder, `out/editions/<stamp>/sent.json`. Re-running is a no-op.

## 4. Start posting (no argument only)

```bash
.venv/bin/python -m lib.steps.bsky_share_v3 --detach
```

It lists every story it will post, in order, then starts the poster in the background and returns
in a few seconds. The poster is its own process: closing this session or the terminal doesn't
stop it. The list also carries stories an earlier run left unposted, if their issue is under
36 hours old; those are marked `(earlier issue, <date>)` and go first.

- `Poster started (pid N).` → go to the report.
- `A poster is already running (pid N)` → fine, not an error: that one picks up the newly synced
  stories itself. Don't start another. If it adds that it posts to Bluesky only, tell the user to
  rerun the command once it's done.
- `Nothing to post.` → everything already went out.
- `Nothing to post: the newest synced issue was finished …` → **not posted**: it was finished too
  long before it was sent. Relay the line and give the user the command with a larger `--hours`
  (it also takes in older leftovers, so suggest `--dry-run` first).
- An error (exit 1) → relay it. Nothing is being posted. Don't retry more than once.
- `LONG bsky` / `LONG X` lines are information: the poster shortens those headlines (Bluesky 300
  characters, X 256 + URL). Don't stop for them.
- `X disabled` means `BUFFER_API_KEY` / `BUFFER_CHANNEL_ID` aren't set; Bluesky still gets posted.

Don't run it with `run_in_background`, don't wait for the posting to finish, and never use
ScheduleWakeup.

## 5. Report (short)

- Issue title and sent time; cleared / stamped / added / headlines counts; any added URLs
- The list of stories being posted, as printed (or "sync only, nothing posted" with `--no-share`)
- How many stories, and how long that takes at one every 5 minutes (about 4 hours for 50)
- The log path (its last lines say if any stories are still waiting for X), and how to stop it: `kill N`. The story being posted finishes first. The step 4
  command starts it again where it left off, up to 36 hours after the issue was finished.
