---
name: send
description: Render the session's newsletter as styled HTML, write to out/YYYY-MM-DD-HHMMSS.html, update out/latest.html symlink, insert a row in the newsletters table, record the session's articles (unstamped) in the published_articles store if select did not, and email via Gmail (GMAIL_USER/GMAIL_PASSWORD).
---

# newsagent:send

Last step of `/newsagent:pipeline full`. The daily run ends at `select` and never gets here, so
`out/latest.html` is only as fresh as the last `full` run. Also invoked automatically at the end of
`newsagent:rewrite` so every successful rewrite delivers the newsletter.

`send` never stamps `published_at`: the operator's `out/latest.html` is just their
own copy, and the daily edition (`newsagent:edition` -> beehiiv) is the publication.
"Published" = `selected=1 AND published_at IS NOT NULL`, stamped only by
`newsagent:edition` at render; that is what `newsagent:crossdedupe` reads. If the
session has no `published_articles` rows (its `select` ran before they existed),
`send` records them itself, unstamped. Best-effort — a failure logs a warning and
never blocks the send.

## How to invoke

```bash
python -m lib.steps.send --db newsletter_agent.db --session SID
```

## Flags

| Flag | Default | Meaning |
|---|---|---|
| `--to ADDR` | `GMAIL_USER` | Email recipient |
| `--no-email` | off | Write the HTML but skip the Gmail send |
| `--force-email` | off | Send email even if a newsletter has already been delivered for this session (overrides the idempotency guard) |

`GMAIL_USER` and `GMAIL_PASSWORD` (Gmail app password) must be set in the
environment (typically via `.env`). If either is missing, the email step is
skipped with a stderr warning and the rest of the step still succeeds.

## Output

- `out/<stamp>.html` — styled newsletter (`<stamp>` = `YYYY-MM-DD-HHMMSS`, the session start time)
- `out/latest.html` — symlink (or copy on platforms without symlinks)
- Row in `newsletters` table with title + html
- Email to `--to` / `GMAIL_USER` (unless `--no-email`)

## Behavior

Uses `state.final_newsletter` if set. Otherwise renders a "dummy" placeholder useful for testing the full pipeline before LLM steps are in place.

**Idempotency:** the email send is skipped automatically if a `newsletters` row
already exists for this session. This prevents double-delivery when `rewrite`
has already triggered the send and the pipeline orchestrator then runs `send`
as step 12. Pass `--force-email` to override.
