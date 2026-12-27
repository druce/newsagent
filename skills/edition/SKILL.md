---
name: edition
description: Draft today's newsletter issue in house style from every rated story since noon yesterday that no earlier edition ran. Builds a synthetic edition session from them and runs the pipeline's own steps on it — cluster (UMAP + HDBSCAN + cluster naming), select (repechage, consolidate, reassign, global MMR pre-picks 50), then round 1: a local page where the editor picks the stories from their one-line and bullet summaries, before anything is written — then one Opus agent per section runs a write → critique → improve loop (kicker + one-sentence headline + source label + N alternative kickers, default 3, plus a section title and alts), and one Opus agent runs the whole-issue edit loop (issue order, copy edit against docs/style/, kicker de-duplication, subtitle, trimming to 50), then round 2: a second page where the editor makes the final pick from the finished one-line items, swaps or types kickers and edits titles. Style fixes are then applied automatically, a candidate og:image is fetched for every story, the final list is stamped as published, and out/editions/<stamp>/issue.md is imported into a beehiiv draft via newsagent:finalize edition, where the editor edits it. The scheduled 07:00 pipeline run continues into it by itself (`/newsagent:pipeline edition`). Use after the pipeline, when the user wants "the edition", "today's draft", or a house-style draft. No separate curation is needed first.
---

# newsagent:edition

Turns the day's rated stories into an issue draft, with the editor picking stories in round 1 and finished items in round 2, using the pipeline's own
`cluster` and `select` steps on a synthetic `edition-<stamp>` session. The docs that
define the style live in `docs/style/`:
- `style-guide.md`: voice, stance, joke targets, the be-funny rule
- `gold-headlines.md`: kicker and subtitle calibration, the repeat list
- `house-style.md`: issue anatomy, item format, mechanics, selection, the pre-send checklist

Edit those docs to change the output; the edition prompts are
`lib/prompts/write_edition_draft_section.py`, `critique_edition_section.py`,
`improve_edition_section.py`, `edit_edition.py`, `critique_edition_issue.py` and
`improve_edition_issue.py`.

**Arguments:** `--kickers N` sets the number of alternative kickers under each item and
alternative titles under each section (default 3). `--since SID` overrides the window.
Pass both through to `--prepare`.

## Driver rules

- Use only the `.venv/bin/python -m lib.steps.*` commands below, the Read tool, and the
  Agent tool. No other shell commands (`ls`, `cat`, `sleep`, inline python).
- Take batch paths from each prepare command's stdout. Batches are zero-indexed
  (`batch-000` is the first); never count from 1, never `ls` the directory, never pipe
  prepare's output through `head`/`tail`.
- Dispatch ALL agents of a round in ONE message (one Agent call per batch). Never say
  "dispatching" without the Agent calls in that same message. Wait for every agent of
  the round to return before the next command.
- Every agent: `subagent_type: "general-purpose"`, `model: "opus"` (except select's
  reassign round: `model: "haiku"`), with the prompt template below. Agents use only Read,
  Write and `tools/check_batch.py`.
- Never run any step in-process with `--engine`, and never run `select` or `cluster`
  without one of the prepare/apply flags shown (that is classic mode, which calls an
  engine in-process). Don't use ScheduleWakeup; rely on the agent completion
  notifications.
- Every `select` call carries `--no-record`, which keeps select from rewriting the
  `published_articles` rows (session, cat, selected); select also forces it for any
  `edition-` session. Don't pass `--k`: for editions it comes from `curation.preselect` in
  `config.yaml`.
- Ignore the `Then run:`, `Next:` and `Dispatch …` hints that `cluster` and `select`
  print (they omit `--no-record` and name other models). Use this skill's
  commands and models.

## Agent prompt template

Substitute SID, STEP and NNN. STEP is the batch directory's prefix (`cluster`,
`select-repechage`, `select-consolidate`, `select-reassign`, `edition-draft`,
`edition-issue`), and EXT is `md` for the two edition steps and `json` for cluster and
select (their `.json` batch holds `system_prompt`, `user_prompt` and `output_schema`).

```
Read runs/<SID>/<STEP>-batches/batch-NNN.<EXT>. It is a complete prompt:
the SYSTEM part (or system_prompt) is your role and the USER part (or user_prompt)
is your task. Read the whole file; if Read says it is too large, read it in
consecutive chunks with offset/limit until you have seen every line. Do the task by
reasoning in your own context.

If the batch header describes a write → critique → improve loop: run it in your own
context, up to max_edits improvements, stop at accept or score ≥ accept_threshold,
and record iterations/scores/feedbacks/accepted in the result.

Write ONLY the JSON object the prompt asks for to
runs/<SID>/<STEP>-results/batch-NNN.json using the Write tool.

Then run:
  .venv/bin/python tools/check_batch.py runs/<SID>/<STEP>-results/batch-NNN.json
If it prints FAIL, fix exactly what it lists and Write again. When it prints OK,
reply with the path.

Use ONLY Read (the one batch file), Write (the one result file) and that
check_batch command. No other files, no other shell commands, no subprocesses
or HTTP calls.
```

If an agent dies on a safety cutoff (a `[cyber]` flag, or a biosecurity cutoff),
re-dispatch that batch on Opus with "policy-level wording only, no technical detail"
added to the prompt.

## Step 0: sync published_at with what was actually sent (only if it's still due)

```bash
.venv/bin/python -m lib.steps.edition --sync-status
```

`SYNCED: …` → go straight to Step 1; no Chrome needed. That is the usual case, because
`/newsagent:sync-sent` already ran after the last issue was sent. `NOT SYNCED: …` → do the
sync below.

`published_at` is stamped when an edition is finished (Step 7), but the editor cuts stories in beehiiv
and adds others before sending. Reconcile it with the issues beehiiv actually sent, so
`--prepare` (which skips stories an earlier edition ran) and the next pipeline's
`crossdedupe` see the truth. Read-only in beehiiv; needs the Chrome extension.

Follow `skills/sync-sent/SKILL.md` steps 1–3 with the `edition` argument (dump with
`ck.startSent(7)`, no `--today`), then come back here. **This sync never posts anything:** do
not run its step 4. It runs:

```bash
.venv/bin/python -m lib.steps.edition --sync-sent --yes --sent-dump <file>
```

For each sent issue it prints the matched edition and how many rows it cleared (stamped,
cut before sending), stamped (sent, not stamped) and added (in the issue, not in
`published_articles`: stories added in beehiiv, inserted as hand-added `manual=1` rows),
and sets each sent story's `final_headline`/`final_order` (used by `bsky_share_v3`).
Re-running is a no-op. Report the counts in one line and continue.

If the sync fails for any reason (no Chrome, not logged in to beehiiv, a dump or download that
fails, an error from `--sync-sent`), tell the user the sync was skipped (stamps
may count stories that were cut before sending) and continue with step 1. Don't wait for
an answer: the scheduled 07:00 run has nobody watching.

## Step 1: build the edition session

```bash
.venv/bin/python -m lib.steps.edition --prepare [--kickers N] [--since SID]
```

Prints `Session: <SID>  (<n> stories since <since>, <p> added by hand, <t> with article
text)`. The pool is every rated story in the window, whatever the curate page says, minus
stories an earlier edition ran; expect roughly 150–300. It embeds every story (title + article body) the way `dedupe` does, so this
takes several seconds. MMR never cuts stories added by hand. If it reports no rated
articles, stop and tell the user to run the pipeline first.

## Step 2: cluster (per `skills/cluster/SKILL.md`)

```bash
.venv/bin/python -m lib.steps.cluster --session SID --prepare-batches
```

Dispatch ONE agent (`description: "Edition cluster names"`) on
`cluster-batches/batch-000.json` → `cluster-results/batch-000.json`. If prepare prints
`no non-noise clusters`, skip the dispatch and the apply. Then:

```bash
.venv/bin/python -m lib.steps.cluster --session SID --apply-results runs/SID/cluster-results
```

If apply reports `missing names` or `schema mismatch`, re-dispatch the agent and apply
again.

## Step 3: select, three passes then apply (per `skills/select/SKILL.md`)

Pass 1, repechage (mines HDBSCAN noise for new themes):

```bash
.venv/bin/python -m lib.steps.select --session SID --no-record --prepare-repechage
```

One agent per printed batch, all in ONE message (`description: "Edition repechage NNN"`),
`select-repechage-batches/batch-NNN.json` → `select-repechage-results/batch-NNN.json`.
If it prints `No noise headlines; skipping repechage.` (zero batches), dispatch nothing and
go straight to Pass 2.

Pass 2, consolidate:

```bash
.venv/bin/python -m lib.steps.select --session SID --no-record --prepare-consolidate
```

ONE agent (`description: "Edition consolidate"`), `select-consolidate-batches/batch-000.json`
→ `select-consolidate-results/batch-000.json`.

If it prints `Phase B: no clusters to consolidate` (no batch is written), there were no
HDBSCAN clusters and no repechage proposals, so no stories could be grouped. Stop here and
report that to the user; do not continue to Pass 3.

Pass 3, reassign:

```bash
.venv/bin/python -m lib.steps.select --session SID --no-record --prepare-reassign
```

One agent per printed batch, all in ONE message (`description: "Edition reassign NNN"`),
`select-reassign-batches/batch-NNN.json` → `select-reassign-results/batch-NNN.json`. This
pass uses `model: "haiku"`, as in the regular pipeline; every other round is Opus.

Apply (global MMR, hand-added stories first; writes `runs/SID/mmr-cut.json`):

```bash
.venv/bin/python -m lib.steps.select --session SID --no-record --apply-results runs/SID
```

It must print `Skipped published_articles (--no-record).` If a pass's prepare or the
apply reports a failing batch, re-dispatch only that batch and re-run the same command.

## Step 3b: round 1, the editor picks the stories

```bash
.venv/bin/python -m lib.steps.edition --round1 SID
```

Run it with `run_in_background: true`. It prints `Round 1: http://127.0.0.1:8768/`, opens
that page, and blocks until the editor presses Done. The page lists every story in the pool
by section with its one-line and bullet summaries. MMR's picks and hand-added stories are
pre-checked. The editor can filter (all, selected, unselected, include low-rated), edit a
story's line, URL or source, and add a story to a section. No kickers exist yet: they are
written in Step 4, for the selected stories only.

1. Tell the user the URL and to pick stories and press Done. End the turn. Don't
   ScheduleWakeup; the task-completion notification resumes the run.
2. On the notification, Read the task output. It must contain `Round 1 applied:`.
   Relay that line (and the per-section counts), then go to Step 4.
3. If the user says in chat to skip round 1, stop the background task (TaskStop),
   say MMR's list stands, and go to Step 4.
4. If it exits with `drafting already started`, tell the user and stop: the story list
   can only change by re-running from Step 3.
5. The page process runs until Done; closing the tab doesn't end it. If the user wants
   the page again, it is still at the same URL.
6. If it exits with `port 8768 is in use`, an earlier page is still running. If this session
   started it, stop that background task (TaskStop) and re-run the command. If not (yesterday's
   page, left open in another session), leave it alone, re-run with `--port 8778`, and tell the
   user which URL is today's.

Every click is saved to `runs/SID/round1.json`, so re-running the command before drafting
starts continues from the same choices. Re-running Step 3's apply clears them.

## Step 4: draft every section

```bash
.venv/bin/python -m lib.steps.edition --prepare-drafts SID
```

Prints one line per section: the `batch-NNN.json` path, its prompt `.md` and size, the
item count and the cat. (If it says select is not complete, finish Step 3.) Dispatch one
agent per batch, all in ONE message (`description: "Edition section NNN"`),
`edition-draft-batches/batch-NNN.md` → `edition-draft-results/batch-NNN.json`. Each agent
runs the write → critique → improve loop described in its batch header. Then:

```bash
.venv/bin/python -m lib.steps.edition --apply-drafts SID
```

Prints `Applied N sections (M items), D possible duplicate pair(s).`, any
`duplicate?` pairs, and the issue batch path. If it lists batches that are not ready
(exit 1), re-dispatch only those agents and apply again. Duplicates are only flagged
here; Step 5's agent may bench one of a pair, and round 2 flags a pair while both are kept.

## Step 5: the whole-issue edit

Dispatch ONE agent (`description: "Edition issue edit"`) on
`edition-issue-batches/batch-000.md` → `edition-issue-results/batch-000.json`. It runs the
whole-issue edit → critique → improve loop. Over `curation.max_items` stories (50 in
`config.yaml`), it also moves the weakest to `benched`, each with a reason, so exactly 50 stay;
hand-added stories are never benched, and `check_batch.py` enforces both. The prompt is large, so the chunked-Read line
matters.

## Step 6: round 2, the editor's final pick

```bash
.venv/bin/python -m lib.steps.edition --round2 SID
```

Run it with `run_in_background: true`. It checks the Step 5 result, applies the automatic style
fixes, prints `Round 2: http://127.0.0.1:8769/`, opens that page and blocks until the editor
presses Done. Each row is one finished item: kicker (alternates one click away, or type a new
one), headline, source, link ("edit link" opens it), a section menu and up/down buttons. Section titles and the subtitle work
the same way. Stories the issue edit benched are there unchecked, with the reason; stories passed
over in round 1 are under "not selected in round 1", with an empty kicker to type. An edited link
is written to `published_articles` by Step 7; change links here rather than in beehiiv, so
`/newsagent:sync-sent` recognizes the story. A link another story already has is refused.

1. Tell the user the URL and to make the final pick and press Done. End the turn. Don't
   ScheduleWakeup; the task-completion notification resumes the run.
2. On the notification, Read the task output. It must contain `Round 2 saved:`. Relay that line,
   then go to Step 7.
3. If it exits with `issue result failed validation` or `no issue result`, re-dispatch the Step 5
   agent and run this again.
4. If the user says in chat to skip round 2, stop the background task (TaskStop) and run Step 7
   with `--as-edited`, which uses the issue as the agents left it.
5. If it exits with `port 8769 is in use`, an earlier page is still running. If this session
   started it, stop that background task (TaskStop) and re-run the command. If not, leave it
   alone, re-run with `--port 8779`, and tell the user which URL is today's.

Every change is saved to `runs/SID/round2.json`, so closing the tab or re-running the command
loses nothing. After Done, re-running it reopens the same choices; press Done again, then Step 7.

## Step 7: finish

```bash
.venv/bin/python -m lib.steps.edition --finish SID
```

Applies the automatic style fixes (straight quotes, AI/US/UK/UN, money, percent, AP dates, range
hyphens, spelling in headlines, end periods, source labels, tracking params), fetches a candidate
image for every selected story (og:image, CardyB fallback, 600px wide, cached in
`download/edition-images/`; about 30 seconds, `--no-images` skips it), then writes
`out/editions/<stamp>/` and points `out/latest-edition.md` at its `issue.md`:

| File | Contents |
|---|---|
| `issue.md` | exactly what goes to beehiiv |
| `round1.json` | every story in the pool: rating, MMR pick, picked in round 1 |
| `issue-edit.json` | the issue as the agents left it, with benched stories and reasons |
| `issue-final.json` | the issue after round 2 |
| `fixes.json` | every automatic fix, and the unresolved flags |
| `sent.json` | the issue as beehiiv sent it (added later, by `/newsagent:sync-sent`) |

It stamps `published_at` on exactly that list (the edition is the publication) and releases any
story this window's earlier run stamped but this one doesn't carry. The only editor notes in
`issue.md` are `- Check: …` bullets under stories with an unresolved flag: a duplicate where both
stories were kept, a headline-only summary, or a style problem that needs a decision. They reach
beehiiv as bulleted lists; the editor deletes them there before sending.

If it says `round 2 isn't done for this issue edit`, go back to Step 6.

Report to the user:
- the path, the section and story counts, and the subtitle
- the `Images:` line and stories without one
- the `Published:` and `Automatic fixes:` lines
- every `check:`, `check title:`, `check subtitle:`, `note:` and `warning:` line

## Step 8: make the beehiiv draft (automatic)

Right after Step 7, without asking, invoke `newsagent:finalize` with args `edition` and
follow it end to end: Chrome pre-flight, then newsagent:beehiiv's edition-markdown source
against `out/latest-edition.md`. It creates a **draft only** and never publishes. Editing
now happens in beehiiv, so import the md exactly as rendered.

If pre-flight fails, report the Step 7 results plus the failed check and its fix, and stop:
the md is complete, and `/newsagent:finalize edition` imports it later. (If this session was
started without `--chrome`, the user can type `/chrome` to turn it on.) Add to the report:
- the beehiiv `draft_url`, title and `email_subject_line` readback
- the subtitle/preview readback
- the persisted `editorCounts()` against the converter's counts

## Maintenance

`--sync-sent [--sent-dump PATH] [--yes]` is step 0 on its own (dry run unless `--yes`;
default dump: the newest `~/Downloads/beehiiv-sent-*.json`). An issue is matched to the
edition stamp, within 3 days before it was sent, that shares the most links with it (at
least half). A story an earlier edition ran keeps that older stamp. An issue that matches no
edition clears nothing, and its new stamps use the send time.
