# House style — Skynet and Chill

Kickers and subtitles are calibrated in gold-headlines.md; voice is in style-guide.md.

## 1. Issue anatomy

- **Subject / H1:** `AI Reading for <Weekday> <Month> <D>` (e.g. "AI Reading for Monday October 26"). Fixed template.
- **Subtitle** (preheader and line under the H1): 2–8 words, sentence case (a referenced title keeps its own capitalization), riffs on the lead theme. Checked before send; it is the first text readers see in the inbox.
- **Body:** about 8–14 clusters separated by a content break (`---`), each opening with a section headline and usually an image (captions left empty). about 40–50 items per issue; 2–7 items per cluster. Fold a lone item into a related cluster or the final catchall cluster.
- **Section headlines**: each cluster opens with a headline on its own line. 2–6 words, sentence case (a referenced title keeps its own capitalization), no terminal punctuation except a question's `?` (`Who regulates the watchmen?`). A funny, punny riff on the cluster's theme: `Gray market gold rush`, `Money for nothing, chips for free`, `Science fiction, minus the fiction`, `Bots and pieces`. A cultural pun on a popular film, song, novel, idiom, meme or other reference. No repeats within an issue; nothing from gold-headlines.md gold section headlines.
- **Order:** by editorial weight and newsworthiness first: the lead cluster is the day's dominant story, 3–10 items, chosen by editorial weight, not digest order. After that, the standing section order in `config.yaml` (`section_seeds`) is a guideline: insert and reorder sections as needed to keep related stories together. Tail = culture, oddities, light items.
- **Embeds:** YouTube and X embeds render in plain text as `Youtube: <title> (url)` / `Tweet: (url)`. These are embeds, not errors.
- **Footer:** `Follow the latest AI headlines via druce.ai on Bluesky`, after a content break.

## 2. Item format

```
[Optional kicker: Summary sentence](url) - _Source_
```

**Summary**

- One sentence, sentence case, active voice. Lead with the actor: "Meta releases…", "Jamie Dimon says…".
- **Tense:** present for current actions and statements ("says", "launches", "finds"); past for completed events ("withdrew", "patched").
- **15–25 words, hard cap 30.** Count the words; over the cap, cut a clause, not the specific.
- **One main fact:** who did what, plus the detail that makes it news. Drop backstory, "who previously…" modifiers and secondary names; the reader can click.
- At least one concrete specific where the source has one: a number, a name, a date, a comparison. "Up to 70% of websites", "$124 billion", "from 27% to 9%".
- **Attribution verbs:** says, warns, finds, estimates, claims, alleges. Use "claims" or "says" for vendor benchmarks and unverified assertions; never state them as fact.
- Never a second sentence. A semicolon may join one closely related second fact, within the cap.
- No terminal period. **[normalize]**: the machine summaries omit it; hand-typed items often add one.
- **Not allowed in the summary:** the source's Title Case headline, first-person source copy ("We gave Claude…", "When we started asking questions…"), vendor marketing voice ("you can explore and use directly"), questions, clickbait.

**Sentence clarity:** four questions to ask of every summary. Rewrite when a reader could take the sentence the wrong way; leave it when only taste is at stake.

- **Who is doing each "-ing" phrase?** It attaches to the nearest actor, so put it beside the right one. Not "union members seek government help winning recognition after Google refused, aiming to keep its technology from the US and Israeli militaries" (Google is aiming) but "union members, aiming to keep its technology from the US and Israeli militaries, seek government help winning recognition after Google refused".
- **What does each trailing phrase describe?** Put it next to that noun. Not "photos that likely show China's 3-megaton hydrogen bomb test, publicly unnoticed for 58 years" (the test went unnoticed) but "photos, publicly unnoticed for 58 years, that likely show China's 3-megaton hydrogen bomb test".
- **What does each pronoun (it, its, they, their) refer to?** If two nouns fit, or none does, name the thing. Not "Flock employees have resigned over police abuse of its AI license plate readers" but "of the company's AI license plate readers". Not "a bill barring AI from denying claims; 84% of insurers say they use it" (use it to deny claims?) but "say they use AI".
- **Is a disputed or unverified claim stated as fact?** Attribute it or cut it. Not "it silently cut protein sequences from a student's data" but "a student says it silently cut…".

**Kicker:** see gold-headlines.md. Rules that affect formatting:

- Sentence case, except where a referenced title's own capitalization is the joke.
- 1–7 words; up to 10 for a ventriloquism or deadpan line. A funnier kicker may bend this (style-guide.md).
- Followed by `: ` (colon, space).
- A kicker ending in a question mark takes no colon: `Sparking joy? Meta releases…`.
- Not a hyphen, semicolon or period as the delimiter. **[normalize]**
- Most items carry a kicker.

**Source label**

- ` - _Source_`: space, hyphen, space, then the italic name. Not a link, no trailing space inside the underscores.
- Use the publication's name, not a URL, domain, page title or section tag.

| Use | Not |
|---|---|
| The Register | theregister |
| TNW | TNW \| Artificial-intelligence, TNW \| Openai, The Next Web |
| AP | Associated Press News |
| BBC News | BBC |
| CBS News | CBS |
| NBC News | NBC |
| New York Post | NY Post, California Post (for nypost.com URLs) |
| Tom's Hardware | Tom's Hardwar, Tom’s Hardware |
| LessWrong | Less Wrong |
| YouTube | Youtube (in labels) |
| The Daily Beast | The Daily Beastf |
| AOL | AOL.com |
| SafeDep | SafeDep - Real-time Open Source Software Supply Chain Security |
| X (formerly Twitter) | X, X (formerly Twitter |

Keep as-is: `the Guardian` (the paper's own styling), `WIRED`, `DIGITIMES`. Personal blogs and Substacks: the publication name if it has one, otherwise the author's name (`Derek Thompson`). Vendor first-party posts: the company (`Anthropic`, `OpenAI`, `Google Cloud Blog`).

## 3. Mechanics

- **AI**, not A.I. Convert NYT style. **US, UK, UN**, not U.S., U.K., U.N. **[normalize]**
- **Money:** `$40 billion`, `$500 million`, `$1.25 trillion`. Not `$40b`, `$40B`, `$150M`.
- **Numbers:** spell out one through nine (four AI agents, six staff); numerals for 10 and up and for all money, percentages, multiples and units (`$5 million`, `3%`, `3x`, `2.25 GW`). Spell out a number that starts the sentence. `%`, not "percent".
- **Dates:** AP style. With a day, abbreviate Jan., Feb., Aug., Sept., Oct., Nov., Dec. (Oct. 14); never abbreviate March–July (July 1, 2027) or a month without a day (in September).
- **Serial comma:** none (Michigan, Pennsylvania and Iowa). **[normalize]**
- **Model names** as the vendor writes them: GPT-6 Astra, GPT-5.6 Sol, Claude Opus 5.5, Gemini 4 Argon, DeepSeek-V4.1-Flash, Muse Spark Open. Company names likewise: Nvidia (not NVIDIA, except the NVIDIA Blog label), Z.ai, SpaceXAI.
- **Quotes:** double quotes for direct quotes; single quotes only inside double. **[normalize]**
- **Apostrophes and quote marks:** straight (`'` `"`) everywhere. The pipeline emits straight; hand-typed text often comes in curly, and issues currently mix both within one item. **[normalize]**
- **Dashes:** no em dashes in summaries; use a comma or semicolon. Ranges take a hyphen (`100-150%`, `100-180 ms`), not an en dash. Kickers may use a dash when it is the joke (`Recursive self-improv—OH GOD`).
- **Spelling:** American. Convert copied British spellings (defences, behaviour, data centres, realised).
- **Gift links:** keep, and say so in the text only if the source is otherwise paywalled: `(gift link)`.
- **URLs:** strip tracking parameters before send: `utm_*`, `_bhlid`, `guccounter`, `guce_*`, `twclid`, `smid`, `ck_subscriber_id` (that one is your own subscriber ID), `syn-*`, `?st=`. Keep `accessToken`, `gift`, `unlocked_article_code`.

## 4. Editorial asides

The editor's own voice, as an italic line directly under an item.

- Lowercase start, conversational (`b/c`, `gonna`, `tho`, `lol`, `/s`), usually 1–2 sentences.
- 0–4 per issue is typical. Multi-paragraph takes occur; leave them where the editor put them.
- Italic with underscores, one pair per line; no bold, no `==highlight==` markup.
- **Editing rule:** fix typos and broken markdown only. Do not change wording, opinion, tone or position, and do not generate asides.

## 5. Selection (what CUT should favor)

From four digest-vs-published comparisons: the editor keeps about a third of ~120–130 machine items and adds 4–6 of his own.

**Usually kept:** misbehaving or rogue agents; AI-bubble, debt and IPO narrative; lab drama (OpenAI, Anthropic, Meta, xAI); politics, elections and deepfakes; data-center and power backlash; jobs data with numbers; odd consumer stories; culture and entertainment; op-eds with a clear thesis from major outlets.

**Usually cut** (CUT reasons use these labels):

- **Vendor PR:** product launches without a hook, B2B surveys (PR Newswire, vendor blogs citing their own stats)
- **Small round:** funding rounds, unless the outlet is top-tier or the amount or backer is itself news
- **Trade/supply chain:** DigiTimes-style items, unless there's an export-control or market angle
- **Paper, no hook:** academic and medical papers without a striking number
- **Regional:** no wider stake
- **Duplicate / already run:** duplicates in this draft, and stories run in the last 7 issues (check against the recent issues you've been given)
- **Lab product news:** positive news for frontier labs that isn't a capability jump (price cuts, integrations)
- **Sponsored:** `/spons/` in the URL, `TNW | Contributed`

When two sources cover one story, keep one link: prefer the primary source or the less-paywalled one.

## 6. Pre-send checklist

Recurring errors in the 50 issues, roughly in order of reader impact:

1. **Preheader/subtitle.** Oct 11 shipped the generation prompt as the subtitle ("You are a seasoned culture-tech editor writing a witty, irreverent newsletter…"). Oct 1 shipped "The Unites States of Super Intellgence". Read the subtitle aloud before send.
2. **Section headlines.** One per cluster; typos, sentence case, no terminal punctuation (a question keeps its `?`), no repeats within the issue (§1).
3. **Names in summaries.** Observed: "lon Musk", "Christoperh Lloyd", "Yaymo", "Jean Talinn", "Mutinty", "hinese", "isclosed", "BIg Green Machine".
4. **Source label matches URL.** "The Potential Surface" has been applied to Gary Marcus, Tae Kim and other Substacks (looks like a pipeline default); an MIT Technology Review label pointed at a different Download story (Oct 12).
5. **Broken markdown:** `)_ - TIME_`, `](url)- _Source_` (missing space), `_X (formerly Twitter_`, `_NBC _`, stray `[S](url)` after a label, link-wrapped labels, `====` highlight artifacts, stray bold on items.
6. **Grammar inside summaries:** subject-verb agreement ("the PHP flaw were found"), comma splices joining two clauses, dropped articles, stray characters ("Trump's. chatbot", "A chip startup Tenstorrent").
7. **Censored or stripped words** leaving garbage (`';' apps`).
8. **Tracking parameters** (§3).
