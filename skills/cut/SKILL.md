---
name: cut
description: Propose items to cut from the current beehiiv draft (the edition imported by newsagent:finalize edition, after the editor's hand edits), targeting 50 items max, against house-style §5. Read-only. Dumps the live draft via the Claude Chrome extension (same dump and #N numbering as newsagent:check), joins each item to published_articles by URL, checks the last 7 sent issues for repeats, and prints a ranked cut list plus up to 5 borderline keeps. `/cut n` proposes exactly n. Use when the user asks what to cut, to trim or shorten the draft, or to get it under 50.
compatibility: Requires the Claude Chrome extension and a logged-in app.beehiiv.com session, like newsagent:check. Offline mode (`--dump PATH`) needs neither.
---

# newsagent:cut

Proposes cuts. **The beehiiv draft is the source of truth**: never read `out/latest-edition.md`
or any other edition .md, for this issue or earlier ones. Item metadata comes from the
`published_articles` table; earlier issues come from its `published_at` stamps, which
`edition --sync-sent` keeps equal to what the sent beehiiv issues carried.

This command only reads. It never edits, deletes or publishes anything in beehiiv and never
runs newsagent:fix. You (the session) make every judgment inline: no subagents, no
`claude -p`, no LLM engine calls.

**Arguments (optional):** a number `n` (propose exactly n cuts, even below 40 left), a
draft `/edit` URL, and/or `--dump PATH` to work from a saved dump (skip step 1).

## 1. Dump the draft

Follow newsagent:check's steps 0 and 1 exactly (`skills/check/SKILL.md`): open the draft, paste
`beehiiv_browser.js` + `dump_draft.js`, `ck.start()`, `ck.build()`, `ck.download()`. Use the
same fallback if the download doesn't land.

## 2. Build the context

```bash
.venv/bin/python -m lib.steps.cut [--n N] [--dump PATH]   # default: newest ~/Downloads/beehiiv-check-*.json
```

It numbers items with /check's parser (so `#N` matches /check for the same draft), computes how
many to cut, archives the dump to `beehiiv-dumps/YYYY-MM-DD-HH-MM.json`, and writes
`runs/cut-<stamp>/view.md` and `context.json`. Read `view.md` in full. It has:

- the first line of your output, `Cut <n> of <N> → <N-n> left`: use its numbers as they are;
- one line per item: `#N kicker :: summary - Source <host> | tags`. Tags:
  - `NOT IN DB`: no `published_articles` row for the URL in the last 7 days, so it was **added
    by hand in beehiiv** (or its URL was changed there);
  - `MANUAL`: **added by hand** in the curate page (`+ Add story`), no rating;
  - `rating R`, `cat`: the pipeline's rating and category, as hints only;
  - `RAN <stamp>`: the same URL went out in one of the last 7 issues;
  - `~cos date 'headline' (site)`: a similar story in the last 7 issues (stored embeddings,
    ≥0.70). This is a candidate only; read both and decide;
- possible duplicates in this draft (same link, or embedding cosine ≥0.75);
- every story from the last 7 issues before this draft's own edition, for judging
  story-level repeats, including items with no embedding (`NOT IN DB`, `MANUAL`).

## 3. Choose the cuts

Read `docs/style/house-style.md` §5 now. It is the standard; this file doesn't restate it.

- Each cut gets exactly one label: `vendor PR`, `small round`, `trade/supply chain`,
  `paper no hook`, `regional`, `duplicate/already run`, `lab product news`, `sponsored`.
  If fewer than n items fit a label, fill the rest with `weakest in section`: the least
  interesting item of a section, judged on the kicker and the news.
- Protect what §5 lists as usually kept. A label match isn't enough when the item has a
  real hook (a striking number, a top-tier outlet's scoop, an export-control angle).
- **Duplicates in this draft:** cut one and name the one to keep (`keep #N`), preferring the
  primary or less-paywalled source. Never propose cutting both.
- **Already run:** a `RAN` tag, or a story in the prior-issues list that this item adds nothing
  to (same news, even with a different link). A follow-up with new facts is not a repeat.
- **Hand-added stories** (`NOT IN DB`, `MANUAL`) are never cuts unless they're a duplicate or
  already run. Otherwise, list them under borderline at most.
- Ratings are hints only. A low rating doesn't make a cut, and a high one doesn't save an item.
- Propose exactly n cuts. Order them from most to least confident, so the editor can stop
  partway down.

## 4. Output

Print exactly this and nothing else: no intro, no summary, no copy edits.

```
Cut <n> of <N> → <N-n> left
#<item> <kicker or first words> - <label>: <reason, 15 words max>

Borderline keeps
#<item> <kicker or first words> - <why it's close, why it stays>
```

- `<kicker or first words>` is the kicker, or the summary's first 4–5 words when there's no
  kicker.
- A duplicate's reason names the keeper: `#14 Pew pew - duplicate/already run: same Pew survey as #15; keep #15 (primary)`.
- At most 5 borderline keeps; omit the section if there are none.
- 0 cuts: the first line is `Cut 0 of <N> → <N> left: nothing to cut` and nothing follows
  except borderline keeps, if any.
