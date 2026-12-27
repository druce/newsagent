# CLAUDE.md — newsagent:beehiiv

Working notes for Claude in this directory. This is a self-contained **skill** that imports
an HTML digest into a beehiiv **draft**. Read `SKILL.md` for the workflow,
`references/beehiiv-internal-api.md` for the auth model + create-from-template primitive,
and `references/beehiiv-image-and-body.md` for the image-upload/body-paste detail before
executing.

## Do not waste time on these (verified dead ends)

- **Do NOT insert images as bare `<img>` / via `setContent(html)`.** They render in the live
  editor but are **silently dropped from the published web page and the EMAIL** (the
  missing-images bug, 2026-06-19). beehiiv only renders first-class `imageBlock` nodes.
  Upload each image to the post **asset** endpoint and insert an `imageBlock` — exactly what a
  real paste does (see next bullet). The old `build_hosted_html.js` (hosted-URL bare-`<img>`)
  is DELETED; the body builder is `scripts/build_doc.js`.
- **Use the ASSET endpoint, not `/images`.** A real paste does
  `POST /api/v2/publications/<pub>/assets`, multipart field **`asset[file]`** (a bare `file`
  400s: "param is missing or the value is empty: asset") → `{id, file:{url}}` at
  `…s3…/uploads/asset/file/<id>/<name>`. Then an `imageBlock` with `attrs.id`=`<id>`,
  `attrs.src`=`file.url+"?t=<ts>"`. The OLD `/images` endpoint returns a
  `media.beehiiv.com/.../uploads/**publication/file**/…` CDN url — a different namespace that
  only works as a bare `<img>`, i.e. the dropped-on-send case. `batch_image_uploader.js` now
  POSTs to `/assets` and stashes `window.__assets[<digest src>] = {id, src, title}`.
- **Do NOT `setContent()` the whole doc at once.** ~50 `imageBlock` node-views mounting in one
  transaction throws **React #185** ("max update depth"), the editor crashes, and NOTHING
  persists (the model looks right in memory but never syncs to ydoc → empty on reload/publish).
  Insert in small chunks (`window.bh.applyChunk(12)`), one chunk per `execute_javascript`
  call (the round-trip lets React settle), until `done:true`; then `stripEmptyParagraphs()`.
- **Do NOT drive the chunks with an in-page `setTimeout` loop.** Background tabs clamp timers
  to ~1/s and the loop races itself (observed: stalls + self-conflict). Drive from the caller.
- **Do NOT `PATCH` the post body.** `tiptap_state` / `draft_tiptap_state` return `200` but are
  silently ignored. Body is authored only via the editor's ydoc sync.
- **Do NOT verify the body by the live `.ProseMirror` DOM**, and **do NOT count `<img>` tags.**
  An `imageBlock` does NOT serialize to `<img>` in `getHTML()` — an `<img>` count is 0 even on
  success. Verify by the editor MODEL: `window.bh.editorCounts()` (parses `editor.getJSON()`),
  counting `imageBlock` NODES. The live DOM can also read empty for seconds during async load.
- **The persistence reload is mandatory.** After chunks + cleanup, wait ~5s, reload `/edit`,
  re-count. If a React crash ate the sync the body comes back empty — only a clean
  reload-and-recount proves it will publish/email.
- **Do NOT use shell `curl`** against beehiiv — Cloudflare 403s it. Same-origin JS only.
- **Do NOT base64-inject image bytes** through `execute_javascript` (~250k+ tokens). Base64
  the whole set into ONE `{src:{n,b}}` JSON map, `pbcopy` it (`build_image_clipboard.py`),
  deliver with a **single** paste into the `batch_image_uploader.js` catcher. Zero model tokens.
- **Do NOT loop image-by-image.** The batch paste is ~3 calls total and keyed by `src`, so
  upload completion order is irrelevant.

## Execution rules

- **Drive Chrome ONLY through the Claude Chrome tools** (`mcp__claude-in-chrome__*`) —
  navigation, clicks, typing, key events, JS injection, tab create/close. **If the tools
  aren't available, STOP and report the error**; never fall back to Playwright, another
  headless browser, `curl`, or `osascript` Chrome control. `osascript` may **move windows,
  never drive a page** — its one sanctioned use is flipping a hidden tab visible (below).
  Never `tell application "Google Chrome" to …`.
- `execute_javascript` does **not await** → two-call stash pattern (`window.__x` +
  sentinel string; read `JSON.stringify(window.__x)` next call). No top-level `return` —
  use an IIFE.
- Return values containing the publication UUID or a token get redacted by the harness
  ("Cookie/query string data"). Return **counts/booleans**, keep asset URLs in
  `window.__assets` and use them in-page.
- Navigating to `/edit` wipes `window.*` but NOT `localStorage` (per-origin). On the
  dashboard, after uploads, `window.bh.buildDoc(digestHtml)` builds the TipTap doc (real
  `imageBlock`/paragraph/`hr` nodes) and stashes it in `localStorage['__bh_doc']`. On `/edit`,
  re-inject `build_doc.js`, then drive `window.bh.applyChunk(12)` ONE call per
  `execute_javascript` until `{done:true}` (first call seeds via `setContent` of the first
  chunk; later calls `insertContentAt` the end). Then `window.bh.stripEmptyParagraphs()` once.
  Then `localStorage.removeItem('__bh_doc')`.
- **Verify the body by the editor MODEL, not the live DOM.** `window.bh.editorCounts()` parses
  `editor.getJSON()` and counts `imageBlock` NODES (NOT `<img>` — imageBlock doesn't emit one).
  Success = `imgs === N` (TOTAL `<img>` in digest, `grep -c '<img'`), `hrs === P`
  (`grep -c '<hr'`), `links === L` (`grep -c '<a href'`), `emptyParas === 0`, `lastText` ends
  with the "Follow … on Bluesky" footer. **Then RELOAD `/edit` and re-count** — a React-#185
  crash leaves the right model in memory but unsynced, so only a clean reload proves the body
  will persist/publish/email.
- **Computer-tool coordinates are SCREENSHOT pixels, not CSS pixels.** `getBoundingClientRect()`
  returns CSS px; the screenshot is wider (observed 1092 px vs `window.innerWidth` 697 —
  scale ≈ 1.57, and it is NOT `devicePixelRatio`). Multiply JS-computed coords by
  `screenshotWidth / window.innerWidth` before clicking, or clicks land at ~2/3 of the
  intended position. A mis-scaled click once dropped a Backspace into a headline and
  silently deleted a character. After any selection-dependent click, verify
  `window.getSelection().toString()` in JS before acting. To repair a damaged paragraph,
  triple-click it (real gesture → PM selection) and dispatch a synthetic
  `ClipboardEvent('paste')` with the corrected `<p>…</p>` fragment.
- After the body write, run an integrity diff before calling it done — **without the
  clipboard**: extract the digest's non-image `<p>` texts locally (python HTMLParser,
  whitespace-normalized), inject that JSON array through `execute_javascript`, and check each
  string appears in `editor.getText({blockSeparator:'\n'})` (also normalized). ~7–8 KB of
  text per call is fine. The digest is flat — no `<h2>` sections; each check string is the
  post text plus its `- source` suffix. This caught a deleted character and a stray trailing
  "x" after the footer link on earlier runs. (The old route — pbcopy the digest and paste it
  into a `<textarea>` catcher on /edit — stopped delivering on 2026-07-19/20; prefer the
  injected-JSON diff, which also has no tab-visibility requirement.)
- **Every clipboard paste needs a VISIBLE tab** (`document.visibilityState === 'visible'`).
  A hidden tab (background tab, minimized/occluded window) receives NO key events from the
  computer tool — `key cmd+v` silently no-ops while JS injection and clicks keep working, so
  it masquerades as a page/catcher bug (burned ~10 calls on 2026-07-20 before diagnosis).
  Check `visibilityState` before each paste. **No Claude Chrome tool can raise a window or
  activate a tab** (`tabs_create_mcp` does NOT activate its new tab; `resize_window` resizes
  without raising; `select_browser`/`switch_browser` pick a browser, not a tab), so if hidden
  you must escalate outside the tools — re-checking `visibilityState` after each step:
  (1) `open -a "Google Chrome"` from Bash — no Apple-events grant needed; (2) `tabs_create_mcp`
  + close the new tab; (3) `osascript` to **System Events** →
  `tell application "System Events" to tell process "Google Chrome"` →
  `set frontmost to true` + `keystroke "9" using command down` (Cmd+9 = last tab; new MCP
  tabs sit at the end) — the step that worked on 2026-07-21 and 2026-08-08 when 1–2 didn't.
  System Events can also read/fix window geometry (`AXPosition`/`AXSize`/`AXMinimized`,
  `perform action "AXRaise"`). Diagnostic: if `window.innerWidth` matches a different window's
  size, the tab is a background tab there. Confirm `document.activeElement` is the catcher
  immediately before `cmd+v`. Dead end: `file_upload` rejects host filesystem paths, so it
  cannot replace the paste transport.
- **The visibility escalation is HOST-APP dependent — never hardcode one route.** macOS TCC
  keys Accessibility and Apple Events to the responsible GUI app (the terminal, or the Claude
  desktop app, that `claude` runs under — identify it with `ps -o pid=,ppid=,comm=` up the
  chain), not to `claude` itself. Measured 2026-08-08 (`auth_value` 2 = allowed, 0 = denied,
  no row = never decided):

  | Grant | `net.kovidgoyal.kitty` | `com.anthropic.claudefordesktop` |
  |---|---|---|
  | Accessibility | 2 | 2 |
  | Apple Events → System Events | **2** | **(no row)** |
  | Apple Events → Google Chrome | **0** | **2** |

  So step 3 works under kitty but under the desktop app raises a TCC prompt or fails
  `-1743 Not authorized to send Apple events to System Events`; `tell application "Google
  Chrome"` is the exact inverse. This is why the escalation is a walked list, not a fixed
  step. Re-read current grants with:
  `sqlite3 "/Library/Application Support/com.apple.TCC/TCC.db" "select client,auth_value from access where service='kTCCServiceAccessibility';"`
  and
  `sqlite3 ~/"Library/Application Support/com.apple.TCC/TCC.db" "select client,indirect_object_identifier,auth_value from access where service='kTCCServiceAppleEvents';"`
- **Stash the draft id in `localStorage['__bh_draft']` right after creation** and navigate
  to `/edit` via in-page `location.href` using it. Tab groups can vanish mid-run
  (2026-07-21); `window.__draft` dies with the tab, localStorage survives, and the UUID
  never has to pass through a (redactable) tool result.
- **TipTap auto-links bare domains** in plain text during insert (2026-07-19:
  "ludic.mataroa.blog" in a link-less post gained a link mark → `links` read L+1). Diff
  editor hrefs against the stashed doc's hrefs, then `tr.removeMark` the extras — leave the
  text alone.

## Requirements

- Needs the Claude Chrome extension + a logged-in `app.beehiiv.com` tab (macOS for the
  clipboard staging). Playwright is not a substitute.
- `scripts/beehiiv_browser.js` owns the internal-API auth model + the create-from-template
  primitive (`getAuth`, `bhGet/Post/Patch/Delete`, `findTemplate`, `setTitle`,
  `createDraftFromTemplate`); `references/beehiiv-internal-api.md` documents it.
- This is an undocumented API + a live-editor write; both can drift. Rediscover endpoints via
  `performance.getEntriesByType('resource')`, not by hooking `window.fetch`. Update these
  docs when you find differences.

## Inputs are fixed (don't search)

- Alternate source: the edition markdown (`out/latest-edition.md`). Convert it with
  `scripts/edition_md_to_html.py` first: `## Section` → `<h1>` → beehiiv Heading 1 node, and
  one `<hr />` content break before every heading but the first and one above the footer (the md's divider lines (`---`, `———`, …) are
  ignored). Verify `heads` as well as imgs/hrs/links. The subtitle line goes to the post's
  `web_subtitle` + `email_preview_text` via `setSubtitle()`, not the body. See SKILL.md
  "Alternate source".

- Digest: `/Users/drucev/projects/newsagent/out/latest-bsky.html` (symlink to the dated
  `out/bsky-YYYY-MM-DD-HHMMSS.html` from the `newsagent:bluesky` step; regenerated daily — image &
  post count vary, read it fresh each run). Body shape: a **flat list of posts** (no `<h2>`
  sections) — each post is an optional `<p><img></p>` thumbnail, then either
  `<p><a href>post text</a>  - <em>source</em></p>` or a bare `<p>post text</p>`, then `<hr />`,
  ending with a "Follow … on Bluesky" footer paragraph.
- Images dir: `/Users/drucev/projects/newsagent/download/bsky-images`. Filenames are content
  hashes with **mixed extensions** (`.jpg`/`.png`/`.webp`), referenced as absolute `file://`
  srcs — not relative `download/images/ImageN.jpg`.
- Template: `Daily`. Title: `AI Reading for <Weekday> <Month> <Day>` for today — compute it
  with `date +"AI Reading for %A %B %-d"`, don't hand-write the date. Write that same string
  to **`email_subject_line`** as well as `title`/`web_title`: the subject is a separate field
  cloned from the template's dateless `"AI Reading for"` stub, and the 2026-07-25 issue mailed
  with that bare subject because only the title was patched. `setTitle()` covers all three.

## Status

Rebuilt 2026-06-19 to fix images vanishing from the published page + email. Flow:
1. `build_image_clipboard.py` → all imgs (local + remote, AVIF→JPEG via Pillow) as one
   `{src:{n,b}}` clipboard map.
2. `batch_image_uploader.js` → one paste → uploads each to `POST /publications/<pub>/assets`
   (`asset[file]`), stashes `window.__assets[src] = {id, src}`.
3. `build_doc.js`:`buildDoc(html)` → TipTap doc of real `imageBlock` + paragraph + `hr` nodes
   → `localStorage['__bh_doc']`.
4. On `/edit`: `applyChunk(12)` driven once-per-call to `done:true`, then
   `stripEmptyParagraphs()`, then verify `editorCounts()` AND reload-and-recount.

Verified end-to-end 2026-06-19 on a scratch draft: 54 imageBlocks / 58 hr / 55 links,
persisted clean across reload (so it renders in web + email — imageBlock is the same node a
manual paste creates). The mechanism was derived by pasting an image into a scratch draft and
reading the `POST /assets` call + `editor.getJSON()` (see references). Never publish — leave a
draft and report the `draft_url`.
