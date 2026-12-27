# CLAUDE.md — newsagent

## What this project is

A daily AI newsletter agent, built from scratch as a `newsagent:*` Claude Code skill plugin. **All 9 build phases (0–8) are complete.** Tags: `phase-0-complete` through `phase-8-complete`.

The legacy implementation at `~/projects/OpenAIAgentsSDK/` is read-only reference — used during porting for prompt text, scraping logic, and Bradley-Terry math. Do not import from it.

**Design spec:** [CLAUDE_REFACTOR.md](CLAUDE_REFACTOR.md) — the original architectural plan (mostly historical now).
**Per-phase plans:** `docs/superpowers/plans/` — one detailed implementation plan per phase, with full code and tests. Kept locally only; not tracked in the repo.
**Top-level overview:** [README.md](README.md) — end-user docs.

## Hard constraints (locked in via memory)

These were set by the user during the build and are non-negotiable in future work:

1. **No Anthropic direct API.** No `anthropic` SDK, no `ANTHROPIC_API_KEY`. Claude models route through the `subagent` engine (which subprocesses `claude -p` against the user's Claude Code subscription). Allowed engines: `subagent`, `openrouter:<m>`, `openai:<m>`, `openai-decisions:<m>` (OpenAI Decisions API, yes/no predicate → probability; the rate_* axes), `google:<m>`.
2. **Embeddings = OpenAI `text-embedding-3-large`.** Matches the legacy `umap_reducer.pkl` dimensions. Do not substitute another provider.
3. **PromptConfig per legacy style.** Each prompt binds to a specific `default_engine` and `reasoning_effort` (0–10 scale). Subagent is the implicit fallback default if not specified.
4. **Adaptive HTML scraping (runtime fallback) + operator-curated pins.** Each step adapts at fetch time: `gather` tries `httpx + BeautifulSoup` first (extracts `<a>` tags from landing pages), falls back to Playwright on failure; `download` follows the same `httpx → Playwright` shape but uses trafilatura on article pages. **`sites.scrape_method` is operator-curated config (a hard pin), NOT a heuristic cache** — gather/download never auto-write it. When httpx fails and Playwright recovers, the step logs a "consider pinning" notice; the operator decides whether to set `UPDATE sites SET scrape_method='playwright' WHERE domain=...`. Aggregator hosts with JS-based redirects (`news.google.com`, `t.co`, `lnkd.in`, `link.medium.com`, `l.facebook.com`, `out.reddit.com`) get an extra 10s `wait_for_url` after DCL in Playwright so the redirect resolves before we snapshot HTML. Domains marked `sites.bright_data_enabled=1` (Bloomberg, WSJ, CNN, Forbes, Fast Company by default) skip httpx/Playwright and route through the Bright Data Web Unlocker (`BRIGHTDATA_API_KEY` required, async + Semaphore(8); native proxy `brd.superproxy.io:44445` by default since 2026-12-05, `BRIGHTDATA_MODE=api` for the old SDK `/request` path); URLs that fail both http and Playwright also get a final BD attempt as a fallback.

See `~/.claude/projects/-Users-drucev-projects-newsagent/memory/` for the full memory store.

## Reading the reference implementation

When tweaking ported behavior, the legacy implementation at `~/projects/OpenAIAgentsSDK/` is still the source of truth on intent. See the `legacy-reference` skill for the topic→file map.

Do not import from that path; do not modify it.

## Workflow

`start → gather → filter → download → dedupe → summarize → crossdedupe → coverage → rate → cluster → select`

A run ends at `select` and counts as finished there (`lib.state.counted_steps`: progress, run
summary, `--resume`, GUI). `draft → rewrite → send` (the all-machine newsletter, `out/latest.html`,
emailed) run only on request: `/newsagent:pipeline full`, `lib.steps.pipeline --full`, or `--from draft`.
Once one of them has started, all 14 steps count.

`/newsagent:pipeline edition` continues into `/newsagent:edition` after `select`. launchd runs
`pipeline.applescript` at 07:00 and 18:00; the script passes `edition` (with `claude --chrome`) from
07:00 to 17:59 and nothing otherwise. Test it with `osascript pipeline.applescript --print [HOUR]` only:
any run without `--print` starts a real pipeline.

Plus the standalone `newsagent:bluesky`, `newsagent:beehiiv`, and the
recovery/maintenance skills (including `newsagent:backfill-published`, which
rebuilds the `published_articles` store from past `select` checkpoints). `newsagent:finalize` chains bluesky → beehiiv after
a Chrome/beehiiv-login pre-flight (`finalize edition` skips bluesky and imports `out/latest-edition.md`;
`newsagent:edition` calls it automatically after rendering); it is the only skill that hard-requires the
Chrome extension end to end and it never falls back to a headless browser.
`newsagent:cut [n]` proposes cuts from the live beehiiv draft (read-only; house-style §5,
default max(N−50, 5) keeping ≥40). `lib.steps.cut` reuses `lib.check.parse` for /check's `#N`
numbering, joins items to `published_articles` by URL (7 days; `manual=1` = curate-added,
missing = added in beehiiv), compares with the last 7 `published_at` stamps before the
draft's own, and archives the dump to `beehiiv-dumps/` (gitignored). It never reads edition `.md` files.
`newsagent:sync-sent` is the one command after the issue is sent: Chrome dump of sent issues →
`edition --sync-sent --today --yes --sent-dump FILE` (exits 1, writing nothing, unless today's issue
went out) → `bsky_share_v3 --detach` (Bluesky + X via Buffer, in the background, log in `logs/`). Running
it is the go-ahead to post, with no second confirmation; `--no-share` syncs only, and its `edition`
mode (used by `newsagent:edition` step 0, only when `--sync-status` says NOT SYNCED) never posts.
Never run `bsky_share_v3` without `--dry-run` while developing: `.env` holds live credentials.
`newsagent:fix` applies a pasted list of copy-edit fixes to that beehiiv draft in place
(editor-model find → replace via `skills/beehiiv/scripts/fix_text.js`, marks preserved so
link text stays linked); it never touches the local .md and never publishes.

`dedupe` runs between `download` and `summarize` so duplicate articles aren't summarized twice. It's a full member of `WORKFLOW_STEPS` (see `lib/state.py`).

The three de-duplication/coverage steps are easy to confuse — `dedupe` is within-session syndicated-reprint removal on full bodies, `crossdedupe` is cross-day story-level suppression against `published_articles`, `coverage` counts same-day duplicate reporting without dropping anything. Details in `skills/crossdedupe/SKILL.md` and `skills/coverage/SKILL.md`.

## Engine layer

`lib.llm.call_prompt(name, inputs, engine=...)` is the only entry point. Resolution precedence:
1. `engine=` kwarg
2. `NEWS_PROMPT_<NAME>_ENGINE` env var
3. `PromptConfig.default_engine`
4. `"subagent"` (implicit)

Each engine accepts `reasoning_effort: int = 4` and maps it to provider-specific knobs (see `lib/engines/*.py`).

`call_prompt_batch` runs the same prompt over many inputs in parallel via `ThreadPoolExecutor` (both engines are blocking I/O).

## Critic-optimizer loop

`lib/critic.py:critic_optimizer_loop` is the generic helper. Both `newsagent:draft` (per section, parallel via ThreadPoolExecutor) and `newsagent:rewrite` (whole newsletter) use it. Short-circuits when critic returns `accept=True` OR `score >= 8.0`. Default `max_edits=2`.

## State and data storage

- `newsletter_agent.db` — SQLite source of truth. Tables: `urls`, `articles`, `sites` (with `scrape_method`), `newsletters`, `agent_state`, `bsky_queue`, `published_articles`. Every step checkpoints to `agent_state` keyed by `(session_id, step_name)`. `bsky_queue` backs the share-to-Bluesky daemon (`url` UNIQUE → permanent dedup). `published_articles` is one row per URL (`url` UNIQUE) for every rated article: title, short_summary (one-liner), summary (bullets), site_name, cat, rating, `selected` (MMR pick), a `title+short_summary` embedding (selected rows only), `published_at`, `bsky_status/uri/error/attempts` and `x_status/id/error`, and `final_headline`/`final_order` (the story's link text and position in the sent beehiiv issue, written by `edition --sync-sent`). `lib.steps.bsky_share_v3` posts the sent issue (`final_headline` set, `published_at` in the last 36h) in issue order, one story every 300s (`--detach`: as its own process; `kill PID` finishes the current story first; one poster per database), to Bluesky and to X via Buffer (`lib/buffer_api.py`, `BUFFER_API_KEY`/`BUFFER_CHANNEL_ID`); `bsky_share_v2` (session picks by rating, `short_summary` text) is deprecated; v1's 🦋 daemon still uses `bsky_queue`. Written by `select` (all rated rows, `published_at` NULL); `send` does not stamp (it only records a session's rows, unstamped, if `select` didn't). "Published" = `selected=1 AND published_at IS NOT NULL`, stamped by `edition --finish` from the round 2 list and then corrected after sending by `edition --sync-sent` (`/newsagent:sync-sent`, or the next `/edition` if that never ran) to what the sent beehiiv issues actually carried (cut-before-send rows cleared, stories added in beehiiv inserted as `manual=1`) — the only rows `crossdedupe` reads for cross-day story-level suppression. On a URL seen again later, an unpublished row is overwritten by the newer session; a published row stays frozen; `bsky_*`/`x_*` are never overwritten.
- `config.yaml` — systemwide operator settings (loaded by `lib/appconfig.py`).
  Currently `blocked_domains`: domains (and their subdomains) dropped at
  gather time (initial URL) and again at download time after redirects
  resolve (final URL) — the session-state record is removed but the `urls`
  row is kept for cross-session dedup. Distinct from per-source
  `include`/`exclude` in `sources.yaml`, which only apply to html sources.
  Also `curation` (`min_rating`, `preselect`, `max_items`: how an edition picks stories) and
  `section_seeds`: standing section names (Nvidia, China, AI Safety and Risk, …), in
  guideline order, used by both the daily pipeline and `/edition`. Select's consolidate round
  takes them as a menu, not a checklist (seed name verbatim when a theme fits; merged or split
  per day). Rewrite's critique/improve and the edition issue prompts order sections by editorial
  weight first, then by this list as a guideline, culture and light items last
  (`lib/prompts/_section_order.py`).
- `download/` — article text cache (sha256-of-url filename).
- `download/bsky-images/` — Bluesky image cache.
- `runs/<SID>/` — per-step JSON artifacts (gather.json, filter.json, cluster.json, draft.json, etc.) + `summary.md` from `newsagent:pipeline`.
- `out/YYYY-MM-DD-HHMMSS.html` — all-machine newsletter (+ `out/latest.html` symlink), written only by a `full` run. The
  `HHMMSS` is the session's start time (parsed from the session id), so the 07:00 and
  18:00 runs of a day get separate files and re-running a step overwrites in place.
- `out/YYYY-MM-DD-HHMMSS_short.html` — rated-digest bullets written by `rate` (+ `out/latest_short.html` symlink).
- `out/editions/<stamp>/` — one folder per issue: `issue.md` (what was imported to beehiiv;
  `out/latest-edition.md` links to it), `round1.json`, `issue-edit.json`, `issue-final.json`,
  `fixes.json`, and `sent.json` (as beehiiv sent it, added by `edition --sync-sent`). Kept for review and debugging; `gc` never touches `out/`. Issues before
  2026-12-27 are `out/edition-<stamp>.md`; `recent_kickers` reads both. `lib/issue_lint.py`
  (automatic fixes, leftover flags) shares `lib/check.py`'s rules with `/check`.
- `out/bsky-YYYY-MM-DD-HHMMSS.html` — Bluesky digest (+ `out/latest-bsky.html`). No session to
  anchor to, so this stamp is wall-clock at write time: each render is a new file.

## Environment

Copy `dot-env.txt` to `.env` — it lists every key. All are optional except the ones you actually use. Non-obvious ones:

- `BSKY_QUEUE_PORT` — optional, port for the share-to-Bluesky enqueue daemon (default `8765`). Baked into the 🦋 enqueue links **and** the shared client script by `lib.utilities.render_row_action_links` / `render_bsky_share_script`, so render-time and runtime must agree — a mismatch now shows the page's red "daemon not reachable" banner. Links use literal `127.0.0.1`, never `localhost` (which also resolves to `::1`, where the IPv4-only daemon isn't listening). The page's health probe is `GET /enqueue` with **no `u`** (200 + CORS, writes nothing) rather than `/health`, so an already-running older daemon can't be misreported as down; don't turn that into a 400.
- `GMAIL_USER` / `GMAIL_PASSWORD` — only if you want the post-rate email digest. `rate` writes `out/<stamp>_short.html` + `out/latest_short.html` unconditionally; the email send is auto-attempted but degrades to a warning when these are missing. Use `--no-email` to skip explicitly.

**Do NOT set or expect `ANTHROPIC_API_KEY`.** Claude models go through the `subagent` engine via your Claude Code subscription.

## Commands

Every step is `.venv/bin/python -m lib.steps.<step>` (see `lib/steps/` for the list, `--help` for flags). The non-obvious ones:

```bash
# Orchestrator — fresh run, or resume
.venv/bin/python -m lib.steps.pipeline --sources sources.yaml   # through select; --full: through send
.venv/bin/python -m lib.steps.pipeline --resume SID
.venv/bin/python -m lib.steps.pipeline --from cluster --session SID

# Curation page (optional: /edition's round 1 offers every rated story, whatever this page
# selected; stories added here carry over): toggle published_articles.selected for sessions since noon yesterday;
# inline ✎ Edit (url / short_summary / site_name only), Delete, + Add story (latest session, cat Other);
# hides unselected stories rated <= 1 unless --all
.venv/bin/python -m lib.steps.curate   # http://127.0.0.1:8766/

# Pipeline GUI: workflow diagram, per-step Doc/Code/Log/State pop-ups, live log pane, chat +
# Run/Stop/Reset driving an interactive session via the newsagent-gui channel (lib/gui_channel.py).
# Step CLIs tee output to runs/<SID>/<step>.log (lib/steplog.py). See skills/gui/SKILL.md.
.venv/bin/python -m lib.steps.gui      # http://127.0.0.1:8767/
tools/claude-gui.sh                    # claude session connected to the GUI's chat/buttons

# Issue draft from every rated story since noon yesterday (house style, docs/style/): /newsagent:edition
# --prepare (synthetic edition-<stamp> session) → cluster → select --no-record
# (k = config.yaml curation.preselect) → --round1 SID (editor picks stories) → --prepare-drafts SID (agents) → --apply-drafts SID (issue agent; benches down to
# curation.max_items) → --round2 SID (final pick from finished items) → --finish SID (style fixes,
# out/editions/<stamp>/, stamps published_at) → newsagent:finalize edition.
.venv/bin/python -m lib.steps.edition --sync-status         # step 0: was the last issue synced? only if not:
.venv/bin/python -m lib.steps.edition --sync-sent [--yes]   # published_at := sent issues (dump via Chrome); --today: only if today's went out
.venv/bin/python -m lib.steps.edition --prepare [--kickers N]
.venv/bin/python -m lib.steps.edition --round1 SID   # http://127.0.0.1:8768/ — pick stories; saves every click, Done continues
.venv/bin/python -m lib.steps.edition --round2 SID   # http://127.0.0.1:8769/ — final pick, kickers, titles; Done writes issue-final.json
.venv/bin/python -m lib.steps.edition --finish SID [--as-edited]   # render + stamp; --as-edited skips round 2

# Install (Playwright browser is a separate step)
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m playwright install firefox
```

See [README.md](README.md) for full end-user workflows and engine override examples.

## Conventions

- **One `PromptConfig` per file** under `lib/prompts/`. Each declares `default_engine`, `reasoning_effort`, and Pydantic input/output schemas.
- **Each step CLI** is a Click command at `lib/steps/<step>.py:cli`. The `cli` is what gets invoked when you `python -m lib.steps.<step>`.
- **SKILL.md** is the agent-facing contract under `skills/<name>/SKILL.md`. Python logic lives in `lib/steps/<name>.py`.
- **Idempotency:** re-running a step on the same session overwrites that step's outputs but leaves later steps untouched.
- **Per-run artifacts** go to `runs/<SID>/<step>.json`. Not load-bearing; for observability.
- **TDD discipline:** every implementation task in the phase plans follows write-tests → confirm-fail → implement → confirm-pass → commit.
- **`.venv/bin/pytest`** not system pytest. Use the project virtualenv.
- **Pyright "could not be resolved" warnings** are an IDE config issue, not real bugs. Tests pass via pytest.
- **Never edit `~/projects/OpenAIAgentsSDK/`.** It's read-only reference.
