---
name: pipeline
description: Top-level newsletter orchestrator. Drives the pipeline from start through select (11 steps, from scraping to rated, clustered and pre-picked stories) from a parent Claude Code session, dispatching Agents for the LLM steps (filter, summarize, crossdedupe, coverage, cluster, select). With the argument `edition` it then continues into newsagent:edition, up to its round 1 page (the scheduled 07:00 run does this). With the argument `full` it goes on through draft, rewrite and send, which write the all-machine newsletter and email it. Writes a session summary to runs/<SID>/summary.md.
---

# newsagent:pipeline

This SKILL drives the newsletter pipeline from a parent Claude Code
session. For no-LLM steps it invokes the step's Python CLI. For most LLM
steps it follows the `--prepare-batches → parallel Agents → --apply-results`
pattern, dispatching all batches as parallel Agents in a single message.
Two steps deviate: `select` is three sequential dispatch rounds, and
`rewrite` is an orchestrator-driven critic loop (see the driver loop below).

For non-interactive use (cron, CI, or any context outside Claude Code), use
the Python orchestrator `lib.steps.pipeline` directly with an `--engine` override.
See "Non-interactive fallback" below.

## Step plan

The pipeline runs these 11 steps in order, then stops:

```
start → gather → filter → download → dedupe → summarize → crossdedupe →
coverage → rate → cluster → select
```

A run that ended at `select` is **finished**: `progress`, the run summary, `--resume` and
the GUI all count it as complete. Its stories are in `published_articles`, where
`/newsagent:edition` picks them up. **Never go on to `draft` on your own.**

With the argument `full` (also accepted as `--full`), three more steps follow:

```
draft → rewrite → send
```

They write the all-machine newsletter to `out/<stamp>.html` + `out/latest.html` and email
it (`GMAIL_USER`/`GMAIL_PASSWORD`). The short digest that `rate` writes and emails is
separate and happens on every run.

## Per-step model & batch table

| Step | Mode | Model | Batches |
|---|---|---|---|
| start | Python CLI | — | — |
| gather | Python CLI | — | — |
| filter | prepare/dispatch/apply | haiku | 25 headlines per batch |
| download | Python CLI + sitename tail (prepare/dispatch/apply) | haiku (sitename batches; often 0 batches) | 25 domains per batch |
| dedupe | Python CLI | — | — |
| summarize | prepare/dispatch/apply | opus | 10 articles per batch |
| crossdedupe | prepare/dispatch/apply | opus | 25 pairs per batch (often 0 batches — no candidates) |
| coverage | prepare/dispatch/apply | opus | 25 pairs per batch (often 0 batches — no candidates) |
| rate | Python CLI (in-process: rate_* predicates default `openai-decisions:gpt-6-luna`, battles `google:gemini-3.5-flash-lite`, 10 per call) | — | — |
| cluster | prepare/dispatch/apply | opus | 1 batch (all clusters) |
| select | **3 sequential rounds** then apply | opus (repechage, consolidate); haiku (reassign) | 50 noise per repechage batch; 1 consolidate batch; 25 headlines per reassign batch |
| draft (`full` only) | prepare/dispatch/apply | opus | 1 batch per section |
| rewrite (`full` only) | prepare/**critic loop**/finalize | opus | separate critique → improve → title dispatches; mechanical `--finalize` (no assemble Agent) |
| send (`full` only) | Python CLI | — | — |

The Model column is the **default** for each step (it matches the per-step
SKILL.md and the model named in the `--prepare-*` stdout). The caller may
override the model per dispatch (e.g. sonnet for summarize or draft)
when explicitly asked to; absent an instruction, use the default.

## Command discipline (stay prompt-free)

The driver session runs under a permission allowlist (`.claude/settings.json`).
Only these run without an approval prompt, so use ONLY these:

- `.venv/bin/python -m lib.steps.* …` — every step CLI (prepare / apply / run).
  Always the `.venv/bin/python` form, never bare `python` (bare `python` is not
  allowlisted and will prompt).
- `.venv/bin/python tools/check_batch.py …`
- the **Read** and **Write** tools on `runs/**`, and **Read** on `download/**`.

To keep the whole run prompt-free:

- **Drive every step with its `.venv/bin/python -m lib.steps.<step> …` CLI.**
  Never substitute ad-hoc shell for what a step CLI already does.
- **Inspect files with the Read tool, never bash** — no `cat runs/…`, `tail`,
  `head`, `ls`, `wc`, or `echo`. Reading a step log or a batch/result JSON is a
  Read-tool call on the `runs/**` (or `download/**`) path.
- **Never run `sleep` and never poll.** The harness blocks chained sleeps. For
  a long no-LLM step (e.g. `download`), launch it with `run_in_background: true`
  and wait for the completion notification — do not babysit it with `tail`.
- **Never call `ScheduleWakeup` (or otherwise schedule a `/loop` wakeup) to wait
  for a backgrounded step.** A background step launched with `run_in_background:
  true` re-invokes the driver automatically via its task-completion notification —
  that is the only wait mechanism. Passing the slash command as a wakeup `prompt`
  makes the command re-fire itself later as a phantom second run (this silently
  re-ran the whole pipeline on 2026-06-14). If you ever do schedule a wakeup, you
  own cancelling it.
- **Enumerate batch files from the `--prepare-batches` stdout**, which prints
  the full path of every batch file it wrote. Do NOT `ls` the directory and do
  NOT pipe prepare's output through `head`/`tail` (truncating it reintroduces
  the zero-index off-by-one footgun). Dispatch exactly one Agent per path
  printed.

## Driver loop (what parent Claude does)

For each step in the plan:

1. **No-LLM steps** (start, gather, download, dedupe, rate, send):
   Run the Python CLI:
   ```bash
   .venv/bin/python -m lib.steps.<step> --session SID [step-specific args]
   ```
   Abort the orchestrator on non-zero exit. For long steps (`download`),
   launch with `run_in_background: true` and wait for the completion
   notification rather than polling.

   When `download` finishes, check its output for `Prepared N sitename
   batch(es)`. If present, dispatch one Haiku Agent per printed batch path
   (prompt skeleton in `skills/download/SKILL.md`), wait, then run:
   ```bash
   .venv/bin/python -m lib.steps.download --session SID --apply-sitenames runs/SID/sitename-results
   ```
   Zero batches printed (all domains already known) is the common case —
   proceed straight to `dedupe`.

2. **LLM-using fan-out steps** (filter, summarize, crossdedupe, coverage, cluster, draft):
   ```bash
   .venv/bin/python -m lib.steps.<step> --session SID --prepare-batches [step-specific args]
   ```
   Then dispatch ALL `runs/SID/<step>-batches/batch-*.json` files as Agents
   in a SINGLE parent message (one Agent tool call per batch file). Use the
   model from the table above for that step. Each Agent's prompt instructs
   it to read the batch file, run the step's logic in its own context, and
   write the result to `runs/SID/<step>-results/batch-NNN.json`.

   `crossdedupe` frequently prepares **zero** batches (no story clears the
   cross-day shortlist). That is the normal case — dispatch nothing and run
   `--apply-results` straight away; it completes the step as a no-op.
   `coverage` behaves the same way — most stories are singletons, so zero
   batches is the common case there too.

   **Enumerate batch files from the `--prepare-batches` stdout, which prints
   the full path of every batch file it wrote — do NOT assume the index
   range and do NOT `ls` the directory.** Batch files are ZERO-INDEXED
   (`batch-000.json` is the first one), and the count varies per step and per
   run. Counting from 1, or guessing N from the prepare output's "Prepared N
   batches" line, is a known footgun — it produced a silent off-by-one
   (skipping batch-000 and dispatching a non-existent batch-NNN) in past
   runs. Never pipe prepare's stdout through `head`/`tail` (that truncates
   the list); read the full path list it prints and dispatch one Agent per
   path.

   Wait for all Agents to return. Then:
   ```bash
   .venv/bin/python -m lib.steps.<step> --session SID --apply-results runs/SID/<step>-results
   ```

   If apply reports problems on stderr (`missing ...`, `schema mismatch`),
   identify the failing batch numbers, re-dispatch only those Agents
   (overwriting their result files), and re-run apply.

3. **`select` is THREE sequential dispatch rounds, NOT one fan-out** (each
   round's prepare reads the previous round's results — see
   `skills/select/SKILL.md`):
   ```bash
   .venv/bin/python -m lib.steps.select --session SID --prepare-repechage
   # dispatch one Opus Agent per select-repechage-batches/batch-NNN.json
   .venv/bin/python -m lib.steps.select --session SID --prepare-consolidate
   # dispatch ONE Opus Agent for select-consolidate-batches/batch-000.json
   .venv/bin/python -m lib.steps.select --session SID --prepare-reassign
   # dispatch one Haiku Agent per select-reassign-batches/batch-NNN.json
   .venv/bin/python -m lib.steps.select --session SID --apply-results runs/SID
   ```
   Within a round, dispatch all of that round's batches in a single parent
   message; do not start the next round's prepare until the current round's
   Agents have returned. The final apply takes `runs/SID` (not a single
   results subdir) so it can find all three result subdirs; it then runs the
   in-process global MMR top-K and builds the sections.

4. **`rewrite` (`full` only) is a sequential critic loop, NOT a fan-out.** After
   `--prepare-batches`, do NOT dispatch all batches at once. Instead parent
   Claude drives the loop from `skills/rewrite/SKILL.md`: dispatch a CRITIQUE
   Agent → read its score/accept → if score < 8.0 dispatch an IMPROVE Agent →
   re-critique → … (≤ `--max-edits`), then a TITLE Agent. Each pass is a
   separate dispatch with fresh context (genuine critic/improver separation);
   drafts and critiques thread through `runs/SID/rewrite-work/`. There is no
   assemble Agent — finish with one mechanical CLI call,
   `rewrite --finalize …`, which packages the work files and applies. Narrate
   each dispatch and what came back.

After the last step of the plan (`select`, or `send` with `full`), write `runs/SID/summary.md` (unless
`--no-summary` was passed) with the allowlisted CLI:

```bash
.venv/bin/python -m lib.run_summary --session SID
```

### `edition`: continue into the issue

With the argument `edition` (also `--edition`), once the summary is written and only if every
step succeeded, invoke the `newsagent:edition` skill with no arguments, in this same session, and
follow it from its Step 0. Don't ask first. It prepares the issue, opens the round 1 page and
ends the turn there, waiting for the editor.

- If the pipeline stopped on an error, don't start the edition: report the failed step, the fix,
  and that `/newsagent:pipeline --resume SID edition` picks it up from there.
- With `--resume SID edition` on a run that already finished at `select`, go straight to the edition.
- `edition` and `full` can't be combined: say so and stop before running anything.
- The scheduled 07:00 run passes `edition`; the 18:00 run passes nothing, and its stories
  appear in the next morning's round 1 (`pipeline.applescript` decides by the clock).
- The edition needs Claude in Chrome only for a late sync and for the beehiiv import, so
  don't check for Chrome here. The edition skill says what to do without it.

## Per-step Agent prompt skeletons

See the individual SKILL.md files for the exact instructions each Agent
should receive:
- `skills/filter/SKILL.md`
- `skills/summarize/SKILL.md`
- `skills/crossdedupe/SKILL.md`
- `skills/coverage/SKILL.md`
- `skills/cluster/SKILL.md`
- `skills/select/SKILL.md`
- `skills/draft/SKILL.md`
- `skills/rewrite/SKILL.md`

For every Agent dispatch:
- `subagent_type: "general-purpose"`
- `model:` from the table above
- `description:` brief, e.g. `"Classify headline batch 003"`
- `prompt:` skeleton from the step's SKILL.md, with the actual batch file
  path filled in

Dispatch ALL batches for a step in one parent message (multiple Agent tool
calls in the same message) so they run in parallel. For `select` that means
all batches of the **current round**; for `rewrite` each critic-loop pass is
a single sequential dispatch.

## Flags

| Flag | Default | Notes |
|---|---|---|
| `--db PATH` | `newsletter_agent.db` | SQLite DB path |
| `--sources PATH` | `sources.yaml` | YAML source list (used by start step) |
| `--session SID` | autogenerated `YYYY-MM-DD-HH-MM-SS` | Session id to use or create. **Never a bare date** — see "Session id" below |
| `--new` | off | Force a new session id |
| `--resume SID` | — | Resume an existing session from its first incomplete step |
| `edition` | off | After `select` and the summary, continue into `/newsagent:edition` (stops at its round 1 page) |
| `full` | off | Go on past `select`: draft, rewrite and send, ending with the newsletter email |
| `--from STEP` | — | Start from STEP and run to the end (`select`; `send` with `full`, or when STEP is draft, rewrite or send) |
| `--only STEP` | — | Run exactly one step |
| `--max-edits N` | 2 | Critic-optimizer iterations for draft and rewrite |
| `--parallelism N` | 4 | Section drafters for classic-mode draft only |
| `--no-email` | off | With `full`: skip the newsletter email from rewrite/send (on by default; requires `GMAIL_USER`/`GMAIL_PASSWORD`). `rate`'s digest email is separate |
| `--no-summary` | off | Skip writing runs/<SID>/summary.md |
| `--cached-pages` | off | Gather reads html sources from `runs/<SID>/pages/` (rss/rest still live). Use to resume a halted gather after dropping a manual landing page. |

`--engine` from `lib.steps.pipeline` is NOT supported in the interactive flow —
each step has a default model (table above), overridable per dispatch on
explicit request. For full-pipeline engine override use the non-interactive
fallback below.

## Session id (read before running `start`)

**A new run always gets a fresh, timestamped session id; reuse an old id ONLY
when the user explicitly asks to resume one.**

- **New run (the default):** do NOT invent a session id and do NOT pass
  `--session` to `start`. Run `start` with no `--session` and let it
  autogenerate a `YYYY-MM-DD-HH-MM-SS` id (unique to the second); capture the
  `Session created: <SID>` line from its stdout and thread that exact SID
  through every later step. **Never use a bare calendar date** (e.g.
  `2026-06-29`) as the SID — same-day runs collide, and the later run silently
  reuses the earlier run's cached articles/summaries, reproducing the same
  newsletter. `start` now refuses to create a new bare-date session.
- **Resume / reuse:** only when the user explicitly provides a previous SID
  (e.g. "resume 2026-06-29-07-39-12", `--resume`, `--from STEP`, `--only STEP`).
  Use that exact SID; do not autogenerate.

## Step plan resolution

1. `--only STEP` → run exactly that one step.
2. `--from STEP` → run STEP and the steps after it, through `select`. With `full`, or when
   STEP is itself draft, rewrite or send, run through `send`.
3. `--resume SID` → run `.venv/bin/python -m lib.steps.progress --session SID` and start from
   its `Next:` step, through `select`. If it says `(finished at select)`, there is nothing to
   resume: say so and stop. Only `--resume SID full` goes on from there, at `draft`. If `Next:`
   is draft, rewrite or send, that part was started on purpose: finish it, through `send`.
4. Default → start through `select`; with `full`, start through `send`.

## Resuming / recovery

If a step fails mid-run, the orchestrator aborts. To recover:

```bash
.venv/bin/python -m lib.steps.progress --session SID
.venv/bin/python -m lib.steps.reset SID --errors --yes
# Then re-invoke /newsagent:pipeline --resume SID
```

Repeat the original argument when resuming a `full` or `edition` run (`--resume SID full`):
without it the run ends at `select`. After a failed draft, rewrite or send is cleared, the
session reads as finished at `select`; `--resume SID full` picks it up at the cleared step.

### Gather halt (0-URL source)

If `gather` reports `gather halted: N source(s) returned 0 URLs`, the run
stopped because a source extracted nothing (e.g. WSJ blocked). To recover:

1. For each html source named, download its landing page to the
   `runs/<SID>/pages/<source>.html` path printed in the halt message (e.g. via
   the headed browser `scripts/playwright_login.py` or Bright Data).
2. Resume in cached-pages mode (html from disk, rss/rest live):
   ```bash
   .venv/bin/python -m lib.steps.pipeline --resume SID --cached-pages
   ```
   Gather re-reads the cached html (including your manual file), finds the
   source non-empty, completes, and the pipeline continues.

For a halted rss/rest source there is no manual-file path — just resume
(`--resume SID`) once the feed/API is reachable again.

## Output

- `runs/<SID>/<step>-batches/` — prepared batch JSONs (per LLM step)
- `runs/<SID>/<step>-results/` — Agent result JSONs (per LLM step)
- `runs/<SID>/<step>.json` — per-step summary
- `runs/<SID>/summary.md` — top-level human-readable run report
- `out/YYYY-MM-DD-HHMMSS_short.html` + `out/latest_short.html` — rated digest (from `rate`)
- `full` only: `out/YYYY-MM-DD-HHMMSS.html` + `out/latest.html` — the all-machine newsletter

## Non-interactive fallback (cron / CI)

For automation outside Claude Code, run the Python orchestrator directly with
an `--engine` override (`subagent` is forbidden — it falls back to `claude -p`
which is not covered by the Max plan):

```bash
python -m lib.steps.pipeline --sources sources.yaml \
  --engine openrouter:google/gemini-2.5-flash
```

It also stops after `select`; add `--full` to go on through `send`.

This bypasses the Agent-dispatch flow entirely and uses classic mode on every
LLM step.
