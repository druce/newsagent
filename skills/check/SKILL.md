---
name: check
description: Final proofread and copy-edit of the current beehiiv draft (the edition imported by newsagent:finalize edition, after the editor's hand edits) against docs/style/, via the Claude Chrome extension. Read-only. Dumps the live draft, lints it (item count over 50, missing section titles, missing or extra images, leftover editor notes and stray text, source labels, tracking params, house-style §3 mechanics), then proofreads every item and fact-checks each summary against its source article (title, extracted facts and article text from published_articles), and writes a report in three parts (summary, flags, and a fix list ready to paste into newsagent:fix). Use whenever the user asks to check, proof, review, copy-edit or preflight the beehiiv draft or "today's issue" before sending, or asks "is the draft ready?", even if they don't say "check".
compatibility: Requires the Claude Chrome extension and a logged-in app.beehiiv.com session, the same hard requirement as newsagent:beehiiv and newsagent:fix. No headless fallback. Offline mode (`--dump PATH`) needs neither.
---

# newsagent:check

A last read of the issue as subscribers will get it. **The beehiiv draft is the source of truth**:
the editor has cut, reordered and rewritten it since import, so never read `out/latest-edition.md`.
This command only reads. It never edits the draft, never publishes, and never runs newsagent:fix.
The user pastes the fix list into `/newsagent:fix` themselves.

**Argument (optional):** a draft `/edit` URL, or `--dump PATH` to review a saved dump without a
browser (skip steps 0–1).

## The standard

Read all three docs before reviewing; they are the rules, and this file doesn't repeat them:
`docs/style/house-style.md` (format, mechanics, §6 checklist), `docs/style/gold-headlines.md`
(kickers, section headlines, subtitles), `docs/style/style-guide.md` (voice).

You are checking a beehiiv document, not markdown. Markdown syntax rules in the docs
(`_Source_` underscores, `---`, `==highlight==`) translate to their rendered form: the source label
is italic and not linked, the kicker and summary are one link, a content break separates sections
and sits above the footer (correct, not an untitled section; a missing one is a warning),
nothing is stray-bold. The linter checks those marks for you.

## Steps

### 0. Open the draft

Same as newsagent:fix step 0: `tabs_context_mcp{createIfEmpty:true}`, `navigate` to the draft's `/edit`
URL (the user's, or `location.href = '/posts/' + localStorage.getItem('__bh_draft') + '/edit'` from any
`app.beehiiv.com` page), and poll until `document.querySelector('.ProseMirror').editor` exists.

### 1. Dump it

In `javascript_tool`, paste `skills/beehiiv/scripts/beehiiv_browser.js`, then
`skills/check/scripts/dump_draft.js` (it returns `{ck:'ready', editor:true}`). The tool doesn't await
promises, so:

1. `ck.start()` → `'started'` (fetches title, subject, subtitle, preview text).
2. `JSON.stringify(ck.build())`. If `post_ok` is false and the error says the fetch isn't finished,
   wait 2s and call it again.
3. `JSON.stringify(ck.download())` → `{file}`. It lands in `~/Downloads/`.

The download keeps the dump byte-for-byte (curly quotes, en dashes, full URLs), which the
mechanical checks depend on, so don't transcribe the draft by hand. **Fallback** only if the file
never appears (step 2 says "no beehiiv-check-*.json"): call `ck.part(0)`, `ck.part(1)`… up to `of`,
concatenate the `text` fields exactly, write them with the Write tool to
`runs/check-manual/dump.json`, and pass `--dump` in step 2. That copy has hosts and query keys but no
full URLs, which is enough for every check.

### 2. Lint

```bash
.venv/bin/python -m lib.steps.check            # newest ~/Downloads/beehiiv-check-*.json
```

It prints the counts and an output dir `runs/check-<stamp>/` with `lint.json` (findings) and
`view.md` (the whole issue, one numbered line per item: `#N kicker :: summary (Nw) - Source <host>`,
asides beneath, sections with their image count), and `sources.md`: for each item, its
`published_articles` row (title, the bullet facts summarize extracted) and the first ~2,500
characters of the downloaded article. Items added in beehiiv have no row; items whose download
failed have facts but no text. Read all three. **Item numbers** (`#1…`) count linked
items in body order. They're a pointer for the user and for /fix, which finds text by quote.

### 3. Review

Go through the issue as six passes. The linter's findings are a head start, not the review:
it catches patterns, and you catch everything that needs reading.

1. **Errors.** Typos, grammar (subject-verb agreement, comma splices, dropped articles, stray
   characters), broken sentences, internal inconsistencies across items (a name, number or
   model spelled two ways; a figure that changes between items), and kickers that need a fact
   the summary omits. The linter's `name_variant` hits list names and model versions that
   differ between items. Fix one only when it is an obvious error the other items settle
   (`Helios` once, `Helium` twice in the same story). Flag one that isn't obvious, saying both
   forms may be right (`GPT-6.2 Astra` in one item, `6.3` in two). Put it under Borderline when
   the variant is clearly intended (a product really named `Claudnt`).
2. **Copy.** Anything that doesn't fit house-style §2: summaries over 30 words or carrying a
   second sentence, the source's Title Case headline instead of a summary, vendor marketing voice,
   first-person source copy, questions, clickbait, missing actor-first lead, wrong tense, a
   kicker that is a label not a joke, generic AI splices, a kicker echoed in its summary, kicker
   and headline repeats within the issue.
3. **Sentences.** Ask house-style §2's four "Sentence clarity" questions of every summary, one
   item at a time, in order. Do this as its own pass, not while looking for something else. Write
   `runs/check-<stamp>/sentences.txt` with a line for every item: `N: ok`, or a fix line in the
   step 4 format (`7: "old" → "new" (as written, Google is the one "aiming")`; an item may have
   more than one). Propose a fix only when a reader could misread the sentence, and say in the
   explanation what the wrong reading is. When it's a matter of taste, write
   `N: ok (borderline: why)` and list it under Borderline. Check each rewrite against the
   30-word cap. Then run:

   ```bash
   .venv/bin/python -m lib.steps.check --dump runs/check-<stamp>/dump.json --sentences runs/check-<stamp>/sentences.txt
   ```

   It exits 1 and names any item without a line. Go back and read those items; don't fill in
   `ok` to satisfy it. Carry the fix lines into `fixes.txt` in step 4 (one that depends on a
   fact you can't confirm goes under Flags as an `if wrong:` line instead).
4. **Consistency.** House-style §2–3: source labels (the table, and the label matches the link's
   host), kicker delimiters, money, numbers, dates, US/UK, serial commas, quotes, dashes,
   spelling, terminal periods, tracking params. Confirm or drop each linter hit with severity
   `check`; those are heuristics (a "3" may be a version number).
5. **Fact check.** Read each summary (and any kicker that makes a factual claim) against its
   entry in `sources.md`: does it say what the article says? Look for a wrong number, date,
   name, title or ranking; the wrong body (a council committee's vote reported as the full
   council's; "a bill" vs. "bills"); a reversed relationship (agents "powering" a model the model
   runs); a claim stated as fact that the source attributes or hedges ("says", "estimates",
   "sources say"); a stale state (an ouster that has since been reversed); a missing qualifier
   that overstates the result ("math problems" when the source says grade-school math); a person
   or product that needs a role to make sense (`CEO Andy Jassy`, `rival decision model Jev`); and
   source naming (`The Times of Israel`, a company's own styling such as `doubleAI`). When the
   article text is cut short or missing, flag a doubt rather than fix it.
6. **§6 checklist**, in full: subtitle read aloud (typos, prompt text), section headlines, names,
   source label vs. URL, broken formatting, grammar, censored or stripped words, tracking params.

Also flag, from the lint: more than 50 items (say the count), sections with no headline, sections
with no image or more than one, and any leftover editor notes or stray text.

**Over 50 items: propose the cuts.** Pick exactly enough to get to 50, best candidates first:
one of each duplicate pair, then stories with no article behind them, vendor PR, minor or
regional stories, the weakest jokes. Keep every section at two or more items. List them in a
table the editor can work through with Cmd-F in beehiiv, using the item's `find` text from
`lint.json` (its first three words):

| # | Search for | Why |
|---|---|---|
| 12 | `Survey says, humans` | same Pew survey as #13 |

**Wrong source labels: fix the source too.** A label comes from the `sites` table (`name` for
the link's domain), so a wrong one comes back in every edition until that row is fixed. For each
label you fix, show the SQL under the fix's flag or in the Fixes section's notes. The linter puts it
in a `label_table` finding's `sql` field. For any other label you judge wrong, get it with
`.venv/bin/python -m lib.steps.check --site-sql <host> "<Right Name>"`. Don't run the SQL: the
editor does. For a Substack it inserts
the publication's own row and leaves the shared `substack.com` row alone. No SQL needed means the table is already right and only this draft's label is off.

Italic asides are the editor's voice: fix typos and broken formatting only. Never reword them.

### 4. Fix or flag

Propose a **fix** for anything you can correct from the draft and `sources.md`. **Flag** anything
you can't, saying why and what you'd need: a fact that isn't in the item or its source, a URL change (tracking
params are in the link, and /fix edits text only), an image to add or delete, a block to delete,
a call only the editor can make (a likely duplicate, a weak story to cut).

When a flag would have a clear fix **if** the problem turns out to be real, show that fix under
the flag, ready to paste: `if wrong: 36: "GPT-6.2 Astra" → "GPT-6.3 Astra"`. The linter puts the
likely replacement in a finding's `suggest` field (the majority spelling or version, or the
cleaned URL for tracking params). Write your own for the rest: a likely duplicate's cut, a
label to correct, a name to restore from the kicker. A conditional fix that /fix can't apply
(a URL, a subtitle in Settings) still shows the exact new value to paste in beehiiv. Leave the
line off only when no single fix is right (a missing image, a fact the source excerpt doesn't settle).

A fix must be appliable by `/newsagent:fix`:

- `old` is copied exactly from the draft (from `view.md` or `dump.json`: keep curly quotes as
  they are), as short as possible while unique in the whole draft.
- `old` stays inside one formatting run: the kicker and summary are one link, the source label is a
  separate italic run, and ` - ` between them is plain. Never span the link and the label.
- Never add facts that aren't in the source. A rewrite may cut, reorder or rephrase what the
  item says, and may add or correct a fact taken from the item's `sources.md` entry. Name the
  source in the explanation (`the tie was in the transportation committee, per WIRED`).
- One change per fix line, unless two touch the same few words.

Fix lines start with the item number (`21:`), or `S7:` for a section headline. A fix to an
item's italic aside or source label uses the item's number.

Write the fixes to `runs/check-<stamp>/fixes.txt`, one per line, then:

```bash
.venv/bin/python -m lib.steps.check --dump runs/check-<stamp>/dump.json --verify-fixes runs/check-<stamp>/fixes.txt
```

Put the `if wrong:` lines that /fix would apply in `runs/check-<stamp>/fixes-if.txt` and verify
them the same way. Every line in both files must come back `ok`. For a `BAD` line: lengthen `old` within its run if it has
several matches, split it if it crosses a formatting boundary, or re-copy it if it isn't found.
If `old` still can't be made unique (a source label like `Bloomberg`), keep the fix and name the
item's first words in the explanation so /fix can use them as `near`.

### 5. Report

Write `runs/check-<stamp>/report.md` and show it in full. Use exactly this structure:

~~~
# Check: <title> (<status>)

## 1. Summary
- **Title / subject:** "<title>". <Template correct and <date> is a <weekday> | the problem>.
- **Subtitle / preheader:** "<subtitle>" (<N> words, <what it riffs on>). <OK | the problem>.
- **Items:** **<N>**. <Within the 50 limit | Over the 50 limit: cut <M> (table below)>.
- **Sections:** <S>, <each with a heading | which lack one>. Sizes: <sizes, from counts.section_sizes>.
- **Images:** <I> for <S> sections. <OK | which sections lack one, how many are extra>.
- **Extraneous text:** <none | what and how much; it must be deleted>.
- **Footer:** <"Follow the latest AI headlines via druce.ai on Bluesky", linked. OK | the problem>.

## 2. Flags
<ref>: "<old>" (flag only: <explanation; what's needed to fix it>)
    if wrong: <ref>: "<old>" → "<new>"

<if over 50: the cut table>

<if a source label is wrong: the SQL, in a ```sql block>

## 3. Borderline / not flagged
<ref>: "<text>" (<why you left it alone>)

## 4. Fixes for /newsagent:fix
```
<item#>: "<old>" → "<new>" (<explanation>)
```
~~~

- `<ref>` is the item number (`21`), a section (`S4`), or `issue`, `title`, `subtitle`,
  `preview`. A section flag quotes the headline (`S4: "Bots and piece" (flag only: no image…)`);
  an issue-level flag quotes the count (`issue: "52 items" (flag only: over the 50 limit; cut 2)`).
- Order flags and fixes by item number, issue- and section-level first.
- Fixes go in one fenced block so the user can copy it whole, e.g.
  `21: "a few weeks worth" → "a few weeks' worth" (apostrophe)`.
- **Borderline / not flagged** lists what you considered and deliberately left alone, each with
  the reason, so the editor can overrule you: a linter hit you dropped (`Grey's Annotation` is the
  joke, not British spelling), a style rule you judged the joke should bend, a deliberate censored quote, a likely duplicate you'd keep. Keep it to real judgment
  calls; don't list items that are simply fine.
- If there's nothing to fix, flag or call borderline, say so in that section rather than leaving it empty.
- End by noting that nothing was changed and the draft is still unpublished.
