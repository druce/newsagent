# newsagent

Daily AI newsletter agent built as a Claude Code skill plugin (`newsagent:*`).

Gathers headlines from ~18 sources, filters by AI-relevance via LLM, downloads + summarizes articles, drops stories already published in recent days, boosts stories with wide same-day coverage, scores via multi-axis ratings + Bradley-Terry pairwise battles, clusters by topic, and picks a diverse top-K (MMR with LLM noise-assignment and cluster-merge). You curate the picks on a local page, then `edition` drafts the issue in house style and imports it into a beehiiv draft for final human editing.

**Status:** all build phases complete (`phase-0-complete` … `phase-8-complete`), plus curate / edition / fix / GUI since. 1,315 tests.

**Design doc:** [CLAUDE_REFACTOR.md](CLAUDE_REFACTOR.md) (mostly historical) · **Conventions:** [CLAUDE.md](CLAUDE.md) · **House style:** [docs/style/](docs/style/)

---

## Daily publishing workflow

1. **`/newsagent:pipeline`** — gathers, filters, summarizes, rates and clusters the day's stories,
   then stops after `select`. Run it from a Claude Code session: it dispatches parallel Agents for
   the LLM steps. Its outputs:
   - every rated article goes into the `published_articles` table, with the MMR picks marked
     `selected=1`; step 3 offers them all
   - `out/latest_short.html`: the rated-bullet digest, written and emailed by `rate`. Also stamped
     `out/<stamp>_short.html`, where `<stamp>` is the session start time, `YYYY-MM-DD-HHMMSS`.

   Run it as often as you like (e.g. morning and evening). `/newsagent:pipeline edition` goes
   straight on to step 3 and waits at round 1. `/newsagent:pipeline full` goes on to
   write an all-machine newsletter (`out/latest.html`) and email it. Details under *How to run*.

2. **Curate (optional; round 1 in step 3 offers every rated story)** — `.venv/bin/python -m lib.steps.curate` opens http://127.0.0.1:8766/, a page over
   `published_articles` for every session since noon yesterday (unselected stories rated 1 or below
   are hidden; `--all` shows them). **Select** toggles a story in or
   out of the issue. **✎ Edit** fixes the URL, headline or source, **Delete** removes the row, and
   **+ Add story** adds your own. Details under *Curate stories*.

3. **`/newsagent:edition`** — drafts the issue in house style, stopping twice for you: round 1
   picks the stories, then Opus agents write each item (kicker + one-sentence summary + source,
   plus alternative kickers) and edit the whole issue down to 50, and round 2 is your final pick,
   with kickers, headlines and titles editable in place. It then fixes routine style, fetches a
   candidate image per item and writes `out/editions/<stamp>/issue.md`
   (+ `out/latest-edition.md`). It then runs **`/newsagent:finalize edition`** automatically,
   which imports the markdown into a **beehiiv draft**. That needs a `claude --chrome` session
   with a logged-in `app.beehiiv.com` tab. Details under *Draft the issue from your picks*.

4. **Human editing in beehiiv** — keep the best image per section and delete the rest, settle and
   delete any `- Check:` notes, and rewrite whatever needs it. Edit the beehiiv
   draft, not the local `.md`: the draft is the source of truth from here on.

5. **Final AI review: CUT, CHECK, FIX** — before sending:
   - **CUT:** **`/newsagent:cut [n]`** reads the live draft and proposes stories to cut, using
     the selection rules in [house-style.md §5](docs/style/house-style.md) (vendor PR, small
     funding rounds, duplicates, stories run in the last 7 issues, …). By default it proposes
     max(N − 50, 5) cuts but never leaves fewer than 40; `n` asks for exactly n. Cuts are ranked
     most to least confident, plus up to 5 borderline keeps. It's read-only: you make the cuts.
   - **CHECK:** an AI pass that proofs against the pre-send checklist in
     [house-style.md §6](docs/style/house-style.md) (subtitle, names, source labels, broken
     markdown, grammar, tracking params). It produces a list of fixes.
   - **FIX:** paste that list into **`/newsagent:fix`**. It applies each find → replace directly
     to the live beehiiv draft and keeps link/italic marks, so edited link text stays linked.
     It never touches the local `.md` and never publishes.

   Then **send from beehiiv yourself**. No skill publishes or schedules.
   See the [published newsletter](https://skynetandchill.druce.ai/).

6. **`/newsagent:sync-sent`** — the one command after sending. It confirms that today's issue went
   out, syncs the database with what beehiiv sent, and starts posting the stories to Bluesky and X
   in the background, without asking again. `--no-share` only syncs (those stories go out with the
   next posting run, if that is within 36 hours). Details under *Post the sent
   issue to Bluesky + X*.

The older Bluesky-based roundup (🦋 share → `/newsagent:bluesky` → `/newsagent:beehiiv`, or
`/newsagent:finalize` with no argument) still works; see *Bluesky tools* below.

---

## Per-step reference

| Skill | What it does |
|---|---|
| `newsagent:start` | Create session, validate `sources.yaml`. |
| `newsagent:gather` | Fetch from RSS / HTML / REST. HTML uses adaptive scraping (httpx + BeautifulSoup → Playwright fallback). `sites.scrape_method` is an operator-set pin, never auto-written. |
| `newsagent:filter` | LLM-classify AI relevance (parallel Haiku subagents); drop non-AI by default. |
| `newsagent:download` | httpx → Playwright fetch + trafilatura extract; Bright Data Web Unlocker for `bright_data_enabled` domains and as a last-resort fallback. |
| `newsagent:dedupe` | Cosine-similarity dedup (threshold 0.95) on OpenAI embeddings of full bodies, to remove syndicated reprints. Runs before `summarize` so duplicates aren't summarized. |
| `newsagent:summarize` | Per-article bullet summary + ≤25-word one-line headline. |
| `newsagent:crossdedupe` | Drop stories already published in the last N days (default 4), even from a different outlet/URL — cosine shortlist on `title+short_summary` embeddings + an Opus same-story judge. |
| `newsagent:coverage` | Count same-day articles reporting the same event; `rate` boosts each by log2 of the group size. Drops nothing. |
| `newsagent:rate` | Yes/no predicates per axis (quality, on-topic, importance) via the OpenAI Decisions API + Swiss-paired Bradley-Terry battles → composite rating. Writes the `_short.html` digest and emails it. |
| `newsagent:cluster` | UMAP reduce → Optuna-tuned HDBSCAN → LLM cluster naming. |
| `newsagent:select` | LLM noise mining → cluster-name consolidation → reassignment → global MMR top-K (default 60). Writes `published_articles`. |
| `newsagent:draft` | Parallel section drafters; each runs a critic-optimizer loop. |
| `newsagent:rewrite` | Whole-newsletter critic-optimizer + title generation. |
| `newsagent:send` | Render HTML, write `out/<stamp>.html` + `out/latest.html`, email via Gmail. Like `draft` and `rewrite`, runs only in `pipeline full` or by hand. |
| `newsagent:pipeline` | Top-level orchestrator for the steps above, through `select`; `full` goes on through `send`. |
| `newsagent:edition` | House-style issue draft: pick stories (round 1), agents write and edit, final pick (round 2) → `out/editions/<stamp>/` → beehiiv draft. |
| `newsagent:finalize` | `finalize edition`: import `out/latest-edition.md` into beehiiv. No argument: run `bluesky` then `beehiiv`. Chrome/beehiiv-login pre-flight first; never falls back to a headless browser. |
| `newsagent:cut` | Propose cuts from the live beehiiv draft (house-style §5, target 50 items). Read-only. |
| `newsagent:fix` | Apply a pasted copy-edit fix list to the live beehiiv draft. |
| `newsagent:beehiiv` | Import the Bluesky digest (or an edition `.md`) into a beehiiv draft via the Chrome extension. Draft only — never publishes. |
| `newsagent:bluesky` | Standalone Bluesky digest. |
| `newsagent:gui` | Local pipeline GUI with live diagram, logs, and chat/run buttons. |
| `newsagent:progress`, `sessions`, `show` | State inspection. |
| `newsagent:recover`, `reset`, `checkpoint` | Error recovery. |
| `newsagent:diff`, `gc`, `backfill-published` | Maintenance. |
| `newsagent:sync-sent` | After sending: confirm today's issue went out, sync `published_articles` (incl. final headlines), start posting to Bluesky + X. `--no-share`: sync only. |

Curation (`lib.steps.curate`) and the share posters (`lib.steps.bsky_share`,
`lib.steps.bsky_share_v3`; `bsky_share_v2` is deprecated) are plain CLIs with no skill.

---

## Quick start

```bash
# 1. Install Python deps — Python 3.11 only (3.12+ breaks unpickling umap_reducer.pkl)
cp dot-env.txt .env                          # fill in API keys (see below)
python3.11 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. Install Playwright's Firefox build (required — used by gather, download, and Bluesky image fetch).
#    Firefox is used instead of Chromium because Google SSO flags Chromium as insecure.
.venv/bin/python -m playwright install firefox

# 3. Get the pretrained UMAP reducer (~400 MB, gitignored)
cp ~/projects/OpenAIAgentsSDK/umap_reducer.pkl ./

# 4. Run the pipeline from a Claude Code session in this repo
/newsagent:pipeline
```

## Systemwide config

Systemwide settings live in `config.yaml` (separate from `sources.yaml`,
which defines feed sources). `blocked_domains` lists content-farm domains
to drop everywhere — checked against the initial URL at gather time and
re-checked against the final URL at download time, so aggregator redirects
(Google News, HN links) can't smuggle a banned domain through.

## API keys

All optional except where you actually use the corresponding feature.

| Var | What for |
|---|---|
| `OPENAI_API_KEY` | Embeddings (required for dedupe/crossdedupe/coverage/cluster/select) + the Decisions API rating axes in `rate` + `openai:` engine |
| `GOOGLE_API_KEY` | Google engine — default for Bradley-Terry battles, the classic-mode coverage/crossdedupe judges, and site-name lookup |
| `OPENROUTER_API_KEY` | OpenRouter engine (Gemini, DeepSeek, Llama, etc.), opt-in |
| `NEWSAPI_API_KEY` | Only if the `NewsAPI` source is enabled in `sources.yaml` |
| `BSKY_USERNAME` / `BSKY_SECRET` | For `newsagent:bluesky` and the share-to-Bluesky daemons |
| `BSKY_QUEUE_PORT` | Optional. Port for the share-to-Bluesky enqueue daemon (default `8765`); must match the port the newsletter's butterfly links point at |
| `CURATE_PORT` / `CURATE_HOST` | Optional. Port / bind address for the curation page (default `8766` / `127.0.0.1`) |
| `GUI_PORT` | Optional. Port for the pipeline GUI (default `8767`) |
| `GMAIL_USER` / `GMAIL_PASSWORD` | Only if you want the emailed digest (`rate`) and newsletter (`send`); both fall back to a warning when these are missing |
| `BRIGHTDATA_API_KEY` (+ optional `BRIGHTDATA_ZONE`) | Paywall routing in `download` for domains with `sites.bright_data_enabled=1`, and the last-resort fallback |

**No Anthropic direct API.** Per project policy, Claude models run as Agents dispatched by the
skills inside your Claude Code session (or, in classic mode, the `subagent` engine). Never
`ANTHROPIC_API_KEY`.

---

## How to run

### Interactive vs. classic mode

The LLM steps (filter, summarize, crossdedupe, coverage, cluster, select, draft, rewrite) have
two modes:

- **Interactive (the normal path):** the skill runs `--prepare-batches`, dispatches parallel
  Claude Agents from your Claude Code session over the batch files, then runs
  `--apply-results <dir>`. `/newsagent:pipeline` and the per-step `/newsagent:<step>` skills do
  this for you.
- **Classic:** run the step CLI without those flags and it calls each prompt through its
  configured engine in-process (see *Engine configuration*). The fallback `subagent` engine
  shells out to `claude -p`.

### A. End-to-end

```bash
/newsagent:pipeline                      # fresh run (interactive), start through select
/newsagent:pipeline edition              # … then /newsagent:edition, up to round 1
/newsagent:pipeline full                 # … through send: also writes and emails the all-machine newsletter
/newsagent:pipeline --resume SID         # pick up from the first incomplete step
/newsagent:pipeline --from cluster --session SID
```

**Scheduled runs:** launchd (`com.drucev.newsagent.pipeline`) runs `pipeline.applescript` at 07:00
and 18:00. The script picks the command by the clock: from 07:00 to 17:59 it opens
`claude --chrome` on `/newsagent:pipeline edition`, so round 1 is waiting when you sit down; at
other hours it runs the plain pipeline, whose stories appear in the next morning's round 1.
`osascript pipeline.applescript --print [HOUR]` shows the command without running it. Without
Chrome the morning run still reaches round 1 and round 2; only the beehiiv import has to be
rerun (`/newsagent:finalize edition`).

The Python orchestrator runs classic mode:

```bash
.venv/bin/python -m lib.steps.pipeline --sources sources.yaml
.venv/bin/python -m lib.steps.pipeline --resume SID
.venv/bin/python -m lib.steps.pipeline --only rate --session SID
.venv/bin/python -m lib.steps.pipeline --engine openrouter:google/gemini-2.5-flash
# --full          go on past select: draft, rewrite, send (the emailed newsletter)
# --no-email      with --full, skip the newsletter email
# --no-summary    skip writing runs/<SID>/summary.md
# --cached-pages  read html sources from runs/<SID>/pages/ during gather
```

When a run finishes you get:
- `out/<YYYY-MM-DD-HHMMSS>_short.html` + `out/latest_short.html` — the rated digest.
  The time is the session's start time, so two runs on the same day don't collide.
- With `full` only: `out/<YYYY-MM-DD-HHMMSS>.html` + `out/latest.html` — the all-machine newsletter.
- `published_articles` rows for every rated article (picks marked `selected=1`).
- `runs/<SID>/summary.md` — human-readable run report (`.venv/bin/python -m lib.run_summary --session SID`).
- `runs/<SID>/*.json` and `runs/<SID>/<step>.log` — per-step artifacts and logs.

#### B. Step-by-step (classic mode)

Useful when developing, debugging, or wanting to inspect state between steps.

```bash
.venv/bin/python -m lib.steps.start --sources sources.yaml --session demo-1
.venv/bin/python -m lib.steps.gather --session demo-1
.venv/bin/python -m lib.steps.progress --session demo-1     # inspect
.venv/bin/python -m lib.steps.show demo-1
.venv/bin/python -m lib.steps.filter --session demo-1
.venv/bin/python -m lib.steps.download --session demo-1 --max 50
.venv/bin/python -m lib.steps.dedupe --session demo-1
.venv/bin/python -m lib.steps.summarize --session demo-1
.venv/bin/python -m lib.steps.crossdedupe --session demo-1 --lookback-days 4
.venv/bin/python -m lib.steps.coverage --session demo-1
# rate also writes out/<stamp>_short.html + out/latest_short.html and emails the digest
# (--no-email to skip, --to ADDR to override the recipient)
.venv/bin/python -m lib.steps.rate --session demo-1
.venv/bin/python -m lib.steps.cluster --session demo-1
.venv/bin/python -m lib.steps.select --session demo-1 --k 60
# optional: the all-machine newsletter (out/latest.html), emailed
.venv/bin/python -m lib.steps.draft --session demo-1 --max-edits 2 --parallelism 4
.venv/bin/python -m lib.steps.rewrite --session demo-1 --max-edits 2
.venv/bin/python -m lib.steps.send --session demo-1
```

#### C. Single step on an existing session

```bash
# Rerun just one step (overwrites that step's outputs; later steps untouched)
/newsagent:filter --session demo-1
.venv/bin/python -m lib.steps.rate --session demo-1 --no-email
```

### Curate stories (optional)

`/newsagent:edition` has its own story-picking page (round 1, below) that offers every rated
story whatever is selected here. This page is for browsing, fixing or adding stories earlier.

A local web page over the `published_articles` table: every article from sessions since
noon of the previous calendar day, grouped by category (alphabetical, then "Other", then
uncategorized) and sorted by rating, 50 per page. Each row shows the headline link and
summary bullets plus a **Select** button that flips `published_articles.selected` on the
spot (no reload).

Each row also has a **✎ Edit** button that opens an inline form for the URL, headline
(`short_summary`) and source (`site_name`) — e.g. to repoint an aggregator link at the
underlying story. No other column changes, and embeddings are not recomputed. The form has
**Delete** (hard-deletes the row, with an inline yes/no). **+ Add story** at the top inserts a
row into the most recent session with category "Other", title = headline, source defaulting
to the URL's domain, and `selected=1`. A URL that already exists is rejected.

```bash
.venv/bin/python -m lib.steps.curate                 # http://127.0.0.1:8766/
# --since 2026-11-14-12-00-00   earliest session id to show (default: noon yesterday)
# --all                         also show unselected stories rated 1 or below
# --latest                      only the most recent session
# --port / --host               override $CURATE_PORT / $CURATE_HOST
```

Note: unselecting an article that the edition already stamped (`published_at`) also removes it
from crossdedupe's "already published" set — your picks are the record of what went out.

### Pick stories and draft the issue (`/newsagent:edition`)

`/newsagent:edition` drafts the issue in house style from the stories you pick, using the pipeline's own `cluster` and `select` steps:
1. `edition --prepare` builds a synthetic `edition-<stamp>` session from every rated
   story since noon yesterday that no earlier edition ran (re-embedding each story's title + article text).
2. The real `cluster` and `select` steps run on it, and global MMR
   pre-picks `curation.preselect` stories (50 in `config.yaml`).
3. Round 1 (`edition --round1`, http://127.0.0.1:8768/): you pick the stories from their
   one-line and bullet summaries. Stories rated under `curation.min_rating` (1.5) are hidden
   unless you ask for them. Every click is saved; Done continues.
4. One Opus agent per section runs a write → critique → improve loop: a section title (plus
   N alternatives) and, per item, a kicker, a one-sentence headline, a source label and N
   alternative kickers. Likely cross-section duplicates are flagged, never merged.
5. One Opus agent runs the whole-issue loop: issue order, copy edit, kicker de-duplication,
   the subtitle, and trimming to `curation.max_items` (50). Stories it leaves out are listed
   with a reason; stories you added by hand are never left out.
6. Round 2 (`edition --round2`, http://127.0.0.1:8769/): you make the final pick from the
   finished one-line items. Click an alternative kicker to swap it in or type your own; edit
   headlines, sources, links, section titles and the subtitle in place; move stories; bring back
   anything the edit or round 1 left out. Every change is saved; Done continues.
7. `edition --finish` applies the mechanical style fixes (quotes, AI/US, money, AP dates, source
   labels, tracking parameters…), fetches a candidate image for every story (the article's
   og:image, 600px wide, cached in `download/edition-images/`), writes the issue folder, and
   stamps the final list as published (`published_at`), which is what `crossdedupe` suppresses
   later. `--as-edited` skips round 2.
8. `/newsagent:finalize edition` runs automatically and imports the md into a beehiiv
   draft (Chrome extension + beehiiv login required).

If the last issue was never synced (`edition --sync-status`; normally `/newsagent:sync-sent` did
it after sending), `/newsagent:edition` starts by syncing `published_at` with the issues beehiiv
actually sent in the last 7 days (`edition --sync-sent --yes`, after a read-only dump of the
sent posts through the Chrome extension). Stories cut in beehiiv before sending are cleared,
and stories added in beehiiv are inserted as hand-added rows, so `crossdedupe` and the next
edition only treat as "already run" what readers actually got.

Each issue is kept in `out/editions/<stamp>/`: `issue.md` (exactly what was imported;
`out/latest-edition.md` links to it), `round1.json`, `issue-edit.json` (as the agents left it),
`issue-final.json` (after round 2), `fixes.json` and, after `/newsagent:sync-sent`, `sent.json`
(the issue as beehiiv sent it). The only notes imported are `- Check: …`
bullets under stories with an unresolved flag; delete them in beehiiv before sending. The style is defined by
`docs/style/style-guide.md`, `gold-headlines.md` and `house-style.md`; edit those to
change it.

```bash
/newsagent:edition                 # 3 alternative kickers per item
/newsagent:edition --kickers 10    # more alternatives
```

### Propose cuts from the beehiiv draft (`/newsagent:cut`)

```bash
/newsagent:cut        # max(N-50, 5) cuts, never below 40 items left
/newsagent:cut 8      # exactly 8
```

Dumps the live draft through Chrome (same dump and `#N` numbering as `/newsagent:check`),
then runs `.venv/bin/python -m lib.steps.cut [--n N] [--dump PATH]`. That step joins each item
to `published_articles` by URL (rating, manual, or not in the DB = added in beehiiv), lists the
last 7 sent issues for repeat checks, and archives the dump to
`beehiiv-dumps/YYYY-MM-DD-HH-MM.json`. The session running the skill picks the cuts. Never reads
the edition `.md`. See [skills/cut/SKILL.md](skills/cut/SKILL.md).

### Apply copy-edit fixes to the beehiiv draft (`/newsagent:fix`)

Paste a fix list after the command, e.g. `#12 Nvidia says…: "old" → "new"` or
`Old: "…" New: "…"`. Each fix must match exactly once in the live draft. The batch is applied
all-or-nothing through the editor model (`skills/beehiiv/scripts/fix_text.js`), so link and
italic marks survive. It also handles consistency passes such as curly → straight quotes.
Requires the same Chrome + beehiiv login as `beehiiv`. See
[skills/fix/SKILL.md](skills/fix/SKILL.md).

### Watch a run in the pipeline GUI (`/newsagent:gui`)

A local read-only page showing a session's steps as a live diagram: status, metric
line and duration on each node, with draft → rewrite drawn as the critic loop. Click a
node for **Doc** (its SKILL.md), **Code** (step module + prompts), **Log** and **State**
(the step's checkpoint as a sortable table, plus `runs/<SID>/<step>.json`). The bottom
pane follows the running step's log (every step writes `runs/<SID>/<step>.log`).

To chat with Claude and run steps from the page, start a connected Claude Code session
in a second terminal. Chat messages and the **▶ Run next** / **▶▶ Run all** buttons go
into that session through a Claude Code channel (`lib/gui_channel.py`), and Claude's
replies (and any tool-permission prompts, with Allow/Deny) appear in the chat pane.
**■ Stop** kills the running step's process and tells Claude not to continue;
**⟲ Reset** starts a fresh session. Channels need an interactive session logged in
with claude.ai (not `claude -p`). Details in `skills/gui/SKILL.md`.

```bash
.venv/bin/python -m lib.steps.gui                    # http://127.0.0.1:8767/
# --session SID   session to open first (default: most recent; the page has a picker)
tools/claude-gui.sh                                  # connected Claude Code session
```

### Bluesky tools

The older roundup used Bluesky as a CMS for staging posts:
🦋-share stories from `out/latest_short.html`, then `/newsagent:bluesky`
harvests the [druce.ai feed](https://bsky.app/profile/druce.ai) and `/newsagent:beehiiv`
imports the digest into beehiiv. `/newsagent:finalize` (no argument) runs those last two back
to back and stops without touching beehiiv when there are no new posts.

#### Bluesky digest (`/newsagent:bluesky`)

Fetches posts since the last run (per-handle dedup marker, capped at `--limit`, default and API
max 100), downloads + resizes post images, and reorders posts into topical groups ranked by a
news-importance rubric. Writes `out/bsky-<stamp>.html` + `out/latest-bsky.html` (wall-clock
stamp, so each render is a new file). Pun-forward headline suggestions go to a separate
artifact, `runs/bsky-<handle>/titles.json`.

```bash
# Requires BSKY_USERNAME + BSKY_SECRET; default handle is druce.ai
/newsagent:bluesky
```

#### Share newsletter items to Bluesky (🦋 queue + auto-poster)

Each item row in `out/latest_short.html` (and in `out/latest.html`, after a `full` run) has a 🦋 link. Run the
daemon, open the **local `file://` copy**, and click 🦋 on any story — its title + URL are
queued and posted to your Bluesky as a link-preview card (post text = the title, card =
the URL).

```bash
# Requires BSKY_USERNAME + BSKY_SECRET; serves the enqueue endpoint + drains the queue
.venv/bin/python -m lib.steps.bsky_share --interval 60
# --once  drains a single pending item and exits
# --port  overrides $BSKY_QUEUE_PORT (default 8765)
# curl http://127.0.0.1:8765/health   -> {"status":"ok",...}
```

**You always know whether a click landed.** The pages probe the daemon on load (and again
whenever the tab regains focus):

| What you see | What it means |
|---|---|
| Red banner at the top of the page | Daemon unreachable — clicks are **not** being saved directly. The banner names the start command and disappears on its own once you start the daemon and switch back to the tab. |
| 🦋 → grey ✓ | Queued. The daemon also prints `Queued: "<title>"` (or `Dup:` if you already queued that URL). |
| 🦋 → red ✗ | The direct call failed. Hover for the reason. One small popup window opens showing the daemon's own reply — **all** failures reuse that same window, never one per click. Clicking a red ✗ again navigates in that window, which no browser policy can block. |

Notes: the 🦋 link only works from the local file — email clients strip the script, leaving
a plain link that only resolves on the daemon's own machine. Links point at literal
`127.0.0.1`, not `localhost`, because the latter also resolves to `::1` where the
IPv4-only daemon isn't listening. Each URL is queued at most once, ever (permanent dedup).
One item posts per `--interval` for gentle rate-limiting; the queue lives in the
`bsky_queue` table (`sqlite3 newsletter_agent.db "select status, title from bsky_queue"`).

#### Post the sent issue to Bluesky + X (v3)

After the issue is sent, run `/newsagent:sync-sent`. It stops if today's issue hasn't gone out;
otherwise it writes each story's `final_headline` ("Kicker: headline" as it ran) and
`final_order`, lists what it will post, and starts the poster (`--detach`). The poster keeps going
after you close Claude or the terminal, and logs to `logs/bsky-share-<stamp>.log`. `kill PID` stops
it after the story in progress. Only one runs per database; a running one picks up newly synced
stories by itself. To run it by hand:

```bash
.venv/bin/python -m lib.steps.bsky_share_v3 --dry-run   # order, pending channels, LONG flags
.venv/bin/python -m lib.steps.bsky_share_v3             # one story every 300s, Bluesky + X
.venv/bin/python -m lib.steps.bsky_share_v3 --detach    # the same, in the background
.venv/bin/python -m lib.steps.bsky_share_v3 --hours 48 --no-x
```

Stories stamped in the last `--hours` (36) go out in issue order. Bluesky gets the headline
(≤300 chars) as a link card; X gets the headline (≤256) plus the URL via Buffer
(`BUFFER_API_KEY`, `BUFFER_CHANNEL_ID`; missing → Bluesky only). Over-length headlines are
cut at a sentence or word boundary and flagged. Each channel's status is tracked separately
(`bsky_status`, `x_status`); a Buffer rate limit turns X off for the rest of the run.

#### Auto-post a session's picks (v2, deprecated)

Posts the session's `selected=1` stories from `published_articles`, highest rating first,
one every `--interval` seconds, and exits when none are left. Post text is the
`short_summary` one-liner; each row's `bsky_status` becomes `posted` or `failed` (failures
are not retried). Independent of the 🦋 queue.

```bash
.venv/bin/python -m lib.steps.bsky_share_v2                 # most recent session, every 180s
.venv/bin/python -m lib.steps.bsky_share_v2 --session SID --interval 120
.venv/bin/python -m lib.steps.bsky_share_v2 --dry-run       # list posting order only
```

---

## How to check status

### Quick check (most recent session)

```bash
.venv/bin/python -m lib.steps.progress
```

Output:
```
Session:  2026-05-18-091533
Progress: 81.8% (9/11 steps)
Next:     cluster
Headlines: 412
Clusters:  0
Sections:  0

WORKFLOW
Progress: 81.8% (9/11 complete)
Next Step: Step 9: Cluster Topics
...
```

### List all recent sessions

```bash
.venv/bin/python -m lib.steps.sessions --limit 10
```

### Deep dive on one session

```bash
.venv/bin/python -m lib.steps.show 2026-05-18-091533
.venv/bin/python -m lib.steps.show 2026-05-18-091533 --step rate   # one step's checkpoint
```

Dumps the full state record: workflow report, per-step checkpoints with timestamps, headline/cluster/section counts, newsletter title and length.

### Compare two sessions

```bash
.venv/bin/python -m lib.steps.diff 2026-05-17-180012 2026-05-18-091533
```

Shows side-by-side metrics and URL overlap (Jaccard).

---

## Recovering from errors

### A step errored mid-run

```bash
# See where it stopped
.venv/bin/python -m lib.steps.progress --session demo-1

# Clear error markers and print the next step to invoke
.venv/bin/python -m lib.steps.recover demo-1

# Re-enter the pipeline from the first incomplete step (a run that ended at select is finished)
/newsagent:pipeline --resume demo-1
```

### Force a specific step to redo

```bash
# Reset one step and everything after
.venv/bin/python -m lib.steps.reset demo-1 --from cluster --yes

# Or reset only error steps to NOT_STARTED
.venv/bin/python -m lib.steps.reset demo-1 --errors --yes

# Or reset everything (rare)
.venv/bin/python -m lib.steps.reset demo-1 --all --yes
```

If a step crashed after doing its work but before saving its checkpoint,
`.venv/bin/python -m lib.steps.checkpoint SID STEP` marks it complete by hand.

### Garbage-collect old sessions

```bash
# Dry-run (shows what would be deleted)
.venv/bin/python -m lib.steps.gc --older-than 30

# Actually delete
.venv/bin/python -m lib.steps.gc --older-than 30 --yes
```

Deletes `agent_state` rows and `runs/<SID>/` directories only. Never touches the `articles`, `urls`, `newsletters`, `sites` tables — those are content, not state.

### Rebuild the cross-day dedup store

`.venv/bin/python -m lib.steps.backfill_published --days 14` (dry-run; add `--yes` to write)
rebuilds `published_articles` from past `select` checkpoints.

---

## Pipeline reference

```
start → gather → filter → download → dedupe → summarize → crossdedupe → coverage → rate → cluster → select
```

With `full`: `… → draft → rewrite → send`. Then, outside the session pipeline:
edition → finalize edition → (human edit) → check → fix → send in beehiiv → sync-sent.

---

## Engine configuration

Each `PromptConfig` declares its own `default_engine` and `reasoning_effort` (0–10). Most
prompts default to `subagent`; the rating axes default to `openai-decisions:gpt-6-luna`, and
battles, site-name lookup and the classic-mode coverage/crossdedupe judges default to Gemini
Flash-Lite. Resolution precedence:

1. `--engine <id>` CLI arg (per step)
2. `NEWS_PROMPT_<NAME>_ENGINE=<id>` env var (per prompt)
3. `PromptConfig.default_engine`
4. `"subagent"` (implicit fallback)

Engine identifier formats:

| Identifier | Auth |
|---|---|
| `subagent` | None — runs a `claude -p` subprocess |
| `openrouter:<model>` | `OPENROUTER_API_KEY` |
| `openai:<model>` | `OPENAI_API_KEY` |
| `openai-decisions:<model>` | `OPENAI_API_KEY` — OpenAI Decisions API, yes/no predicate → probability (the `rate_*` axes) |
| `google:<model>` | `GOOGLE_API_KEY` |

`reasoning_effort` maps to provider-specific knobs:
- **OpenRouter:** `extra_body.reasoning.effort` (low/medium/high, or disabled at 0)
- **OpenAI:** `reasoning_effort` API param (minimal/low/medium/high), silently dropped on non-reasoning models
- **Google:** `thinking_config.thinking_level` (minimal at 0, low 1–3, medium 4–6, high 7–10)
- **Subagent:** `claude --effort` level (0–3 low, 4–6 medium, 7–8 high, 9–10 xhigh)

### Per-prompt override examples

```bash
# One engine for all LLM prompts in a classic run
.venv/bin/python -m lib.steps.pipeline --engine openrouter:google/gemini-2.5-flash

# Override a single prompt via env var
NEWS_PROMPT_BATTLE_ENGINE=openrouter:google/gemini-2.5-flash \
  .venv/bin/python -m lib.steps.rate --session demo-1
```

---

## Architecture

- **SQLite source of truth:** `newsletter_agent.db` with tables `urls`, `articles`, `sites`, `newsletters`, `published_articles`, `agent_state`, `bsky_queue`. Every step checkpoints to `agent_state` keyed by `(session_id, step_name)`. `published_articles` (one row per URL) feeds curation, edition, crossdedupe and the v3 Bluesky/X poster.
- **Pydantic state:** `NewsletterAgentState` extends a generic `WorkflowState` (14 ordered steps with status + timing).
- **Single LLM entry point:** `lib/llm.call_prompt(prompt_name, inputs, engine=...)`. Engines live in `lib/engines/`.
- **Per-prompt config:** each prompt is a separate module under `lib/prompts/` declaring engine + reasoning_effort + schema.
- **Adaptive HTML scraping:** httpx first, Playwright on failure. `sites.scrape_method` is an operator-curated pin; a step only logs a "consider pinning" notice. Parser differs by step — `gather` uses BeautifulSoup to harvest `<a>` tags from landing pages; `download` uses trafilatura to extract the main article body.
- **Critic-optimizer loops** (`lib/critic.py`): generic helper used by both `draft` (per section, parallel) and `rewrite` (whole newsletter). Stops at `accept=True` or score ≥ 8.0; default `max_edits=2`.

## Layout

```
newsagent/
├── .claude-plugin/           # plugin.json, marketplace.json
├── lib/
│   ├── state.py              # NewsletterAgentState + WorkflowState
│   ├── db.py                 # SQLite schema + dataclasses
│   ├── llm.py                # call_prompt, registry
│   ├── critic.py             # critic-optimizer loop
│   ├── rating.py             # Swiss pairing + Bradley-Terry
│   ├── clustering.py         # UMAP + HDBSCAN + Optuna
│   ├── mmr.py                # MMR diversity selection
│   ├── embeddings.py         # OpenAI text-embedding-3-large
│   ├── published.py          # published_articles store
│   ├── curate.py             # curation page
│   ├── edition.py, edition_images.py   # house-style issue draft + og:image fetch
│   ├── gui*.py, gui_page.html          # pipeline GUI + Claude Code channel
│   ├── steplog.py            # per-step runs/<SID>/<step>.log
│   ├── run_summary.py        # runs/<SID>/summary.md generator
│   ├── appconfig.py          # config.yaml loader
│   ├── config.py             # rating weights
│   ├── engines/              # subagent, openrouter, openai_chat, openai_decisions, google
│   ├── fetch/                # RSS, HTML (adaptive), REST, Playwright, Bright Data, site logins
│   ├── prompts/              # 25 PromptConfigs (one per file)
│   ├── steps/                # one CLI per step + curate/edition/gui/bsky/maintenance
│   └── bluesky/              # api, og_tags, images
├── skills/                   # SKILL.md per slash command (30 skills)
├── agents/                   # section-drafter, section-critic, newsletter-critic
├── docs/style/               # style-guide, house-style, gold-headlines
├── tools/                    # check_batch.py, claude-gui.sh, gui-channel.mcp.json
├── tests/                    # 1,315 tests
├── config.yaml               # systemwide settings (blocked_domains)
├── sources.yaml              # source feeds
├── umap_reducer.pkl          # 400 MB pretrained UMAP (gitignored)
└── newsletter_agent.db       # SQLite source of truth
```

## Tests

```bash
.venv/bin/pytest tests/                              # all
.venv/bin/pytest tests/ --cov=lib --cov-report=term  # with coverage
.venv/bin/pytest tests/test_step_filter.py -v        # one file
```

## Tech stack

Python 3.11 · Pydantic v2 · SQLite (stdlib) · Click · httpx · trafilatura · feedparser · BeautifulSoup · Playwright · OpenAI SDK · google-genai · UMAP · HDBSCAN · Optuna · scikit-learn · choix · Pillow · pytest + respx

## License

MIT
