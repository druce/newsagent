/* dump_draft.js — READ-ONLY dump of the live beehiiv draft for newsagent:check.
 * Run in the logged-in /posts/<id>/edit tab via the Claude Chrome extension's javascript tool,
 * AFTER pasting skills/beehiiv/scripts/beehiiv_browser.js (for window.bh.bhGet).
 * Paste this whole file, then call window.ck.*. It never dispatches a transaction or PATCHes.
 *
 * Why a download: the dump must reach disk byte-for-byte (curly quotes, en dashes, full URLs
 * with their tracking params). Returning it through the tool result would route it through
 * the model (which may "fix" characters while copying) and the harness redacts results that
 * look like tokens. ck.download() saves ~/Downloads/beehiiv-check-<id8>-<stamp>.json.
 *
 *   ck.start()      kick off the post-fields fetch (title, subject, subtitle, preview) → 'started'
 *                   (javascript tool does not await: call ck.build() in a second call)
 *   ck.build()      walk the editor model → window.__ck_dump; returns a small summary
 *                   {blocks, links, images, headings, lists, post_ok, bytes}
 *   ck.download()   save the dump as a file → {file, bytes}
 *   ck.part(i)      FALLBACK when the download doesn't land: slice i of the dump JSON with every
 *                   href reduced to host + path hash + query KEYS (values dropped, so nothing
 *                   looks like a credential) → {i, of, text}
 *   ck.toBlocks(j)  pure: editor getJSON() → blocks (exported for tests)
 *
 * SENT issues (newsagent:edition step 0, `edition --sync-sent`): from any app.beehiiv.com tab,
 *   ck.startSent(days)  fetch every post sent in the last `days` (default 7) → 'started'
 *   ck.sentStatus()     {done, posts:[{title, sent_at, links}]} once the fetch finishes
 *   ck.download()       saves ~/Downloads/beehiiv-sent-<stamp>.json
 * A sent post is status 'published' + send_status 'sent'; scheduled_at is its send time and
 * tiptap_state its body (same JSON as the editor's getJSON()).
 */
(function () {
  function textOf(n) {
    if (!n) return '';
    if (n.type === 'text') return n.text || '';
    if (n.type === 'hardBreak') return '\n';
    return (n.content || []).map(textOf).join('');
  }

  function runsOf(n) {
    var out = [];
    (n.content || []).forEach(function (c) {
      if (c.type === 'hardBreak') { out.push({ text: '\n', href: null, italic: false, bold: false }); return; }
      if (c.type !== 'text') { var t = textOf(c); if (t) out.push({ text: t, href: null, italic: false, bold: false }); return; }
      var marks = c.marks || [], link = null, italic = false, bold = false;
      marks.forEach(function (m) {
        if (m.type === 'link') link = (m.attrs && m.attrs.href) || '';
        else if (m.type === 'italic' || m.type === 'em') italic = true;
        else if (m.type === 'bold' || m.type === 'strong') bold = true;
      });
      out.push({ text: c.text || '', href: link, italic: italic, bold: bold });
    });
    // merge adjacent runs with identical marks
    var merged = [];
    out.forEach(function (r) {
      var p = merged[merged.length - 1];
      if (p && p.href === r.href && p.italic === r.italic && p.bold === r.bold) p.text += r.text;
      else merged.push(r);
    });
    return merged;
  }

  function toBlocks(json) {
    var blocks = [];
    (json.content || []).forEach(function (n) {
      var t = n.type;
      if (t === 'paragraph' || t === 'heading') {
        var b = { type: t, text: textOf(n), runs: runsOf(n) };
        if (t === 'heading') b.level = (n.attrs && n.attrs.level) || 1;
        blocks.push(b);
      } else if (t === 'bulletList' || t === 'orderedList') {
        blocks.push({ type: t, items: (n.content || []).map(function (li) { return textOf(li).trim(); }) });
      } else if (t === 'horizontalRule') {
        blocks.push({ type: t });
      } else if (t === 'imageBlock' || t === 'image') {
        var a = n.attrs || {};
        blocks.push({ type: t, src: a.src || '', caption: textOf(n) || a.title || '' });
      } else {
        var at = n.attrs || {};
        blocks.push({ type: t, text: textOf(n) || at.url || at.src || at.href || '' });
      }
    });
    return blocks;
  }

  function postId() {
    var m = location.pathname.match(/\/posts\/([^/]+)/);
    return (m && m[1]) || localStorage.getItem('__bh_draft') || null;
  }

  function start() {
    window.__ck_post = null;
    var id = postId();
    if (!window.bh || !window.bh.bhGet) { window.__ck_post = { error: 'paste beehiiv_browser.js first' }; return 'no bh'; }
    if (!id) { window.__ck_post = { error: 'no post id' }; return 'no id'; }
    window.bh.bhGet('/posts/' + id).then(function (d) {
      var p = d.post || d;
      window.__ck_post = { title: p.web_title || p.title || null, subject: p.email_subject_line || null,
        subtitle: p.web_subtitle || null, preview: p.email_preview_text || null, status: p.status || null };
    }).catch(function (e) { window.__ck_post = { error: String(e).slice(0, 120) }; });
    return 'started';
  }

  function build() {
    var pm = document.querySelector('.ProseMirror');
    if (!pm || !pm.editor) return { error: 'no editor on .ProseMirror (is /edit loaded?)' };
    var blocks = toBlocks(pm.editor.getJSON());
    var post = window.__ck_post || { error: 'post fetch not finished; call ck.start(), wait, then ck.build()' };
    var id = postId();
    window.__ck_dump = { version: 1, fetched_at: new Date().toISOString(), post_id8: id ? String(id).slice(0, 8) : null,
                         post: post, blocks: blocks };
    var links = 0;
    blocks.forEach(function (b) { (b.runs || []).forEach(function (r) { if (r.href) links++; }); });
    var cnt = function (ty) { return blocks.filter(function (b) { return b.type === ty; }).length; };
    return { blocks: blocks.length, link_runs: links, images: cnt('imageBlock') + cnt('image'),
             headings: cnt('heading'), lists: cnt('bulletList') + cnt('orderedList'), hrs: cnt('horizontalRule'),
             post_ok: !post.error, post_error: post.error || null, bytes: JSON.stringify(window.__ck_dump).length };
  }

  function startSent(days) {
    days = days || 7;
    window.__ck_dump = null; window.__ck_sent_err = null;
    if (!window.bh || !window.bh.bhGet) { window.__ck_sent_err = 'paste beehiiv_browser.js first'; return 'no bh'; }
    var since = Date.now() - days * 864e5;
    window.bh.bhGet('/posts?page=1&per_page=25&order=desc&sort=newest_first').then(function (l) {
      var sent = (l.posts || []).filter(function (p) {
        return p.status === 'published' && p.send_status === 'sent' && p.scheduled_at &&
               Date.parse(p.scheduled_at) >= since;
      });
      return Promise.all(sent.map(function (p) {
        return window.bh.bhGet('/posts/' + p.id).then(function (d) {
          var q = d.post || d, ts = q.tiptap_state;
          if (typeof ts === 'string') ts = JSON.parse(ts);
          return { post_id8: String(p.id).slice(0, 8), title: q.web_title || q.title || p.title,
                   sent_at: p.scheduled_at, blocks: toBlocks(ts || {}) };
        });
      }));
    }).then(function (posts) {
      window.__ck_dump = { version: 1, kind: 'sent', fetched_at: new Date().toISOString(), days: days, posts: posts };
    }).catch(function (e) { window.__ck_sent_err = String(e).slice(0, 160); });
    return 'started';
  }

  function sentStatus() {
    if (window.__ck_sent_err) return { error: window.__ck_sent_err };
    var d = window.__ck_dump;
    if (!d || d.kind !== 'sent') return { done: false };
    return { done: true, posts: d.posts.map(function (p) {
      var links = 0;
      p.blocks.forEach(function (b) { (b.runs || []).forEach(function (r) { if (r.href) links++; }); });
      return { title: p.title, sent_at: p.sent_at, links: links };
    }) };
  }

  function stamp() {
    var d = new Date(), z = function (x) { return (x < 10 ? '0' : '') + x; };
    return d.getFullYear() + z(d.getMonth() + 1) + z(d.getDate()) + '-' + z(d.getHours()) + z(d.getMinutes()) + z(d.getSeconds());
  }

  function download() {
    if (!window.__ck_dump) return { error: 'call ck.build() first' };
    var s = JSON.stringify(window.__ck_dump);
    var file = window.__ck_dump.kind === 'sent' ? 'beehiiv-sent-' + stamp() + '.json'
      : 'beehiiv-check-' + (window.__ck_dump.post_id8 || 'draft') + '-' + stamp() + '.json';
    var a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([s], { type: 'application/json' }));
    a.download = file;
    document.body.appendChild(a); a.click(); a.remove();
    return { file: file, bytes: s.length };
  }

  function safeHref(h) {
    if (!h) return h;
    try {
      var u = new URL(h), keys = [], hash = 0, p = u.pathname;
      u.searchParams.forEach(function (_v, k) { keys.push(encodeURIComponent(k) + '='); });
      for (var i = 0; i < p.length; i++) hash = (hash * 31 + p.charCodeAt(i)) >>> 0;
      return u.protocol + '//' + u.hostname + '/p' + hash.toString(36) + (keys.length ? '?' + keys.join('&') : '');
    } catch (e) { return 'invalid:'; }
  }

  function part(i, size) {
    if (!window.__ck_dump) return { error: 'call ck.build() first' };
    size = size || 12000;
    var safe = JSON.parse(JSON.stringify(window.__ck_dump));
    safe.safe_hrefs = true;
    safe.blocks.forEach(function (b) { (b.runs || []).forEach(function (r) { r.href = safeHref(r.href); }); });
    var s = JSON.stringify(safe);
    return { i: i, of: Math.ceil(s.length / size), text: s.slice(i * size, (i + 1) * size) };
  }

  var api = { start: start, build: build, download: download, part: part, toBlocks: toBlocks,
              startSent: startSent, sentStatus: sentStatus };
  if (typeof window !== 'undefined') window.ck = api;
  if (typeof module !== 'undefined') module.exports = api;
  return typeof window !== 'undefined' ? { ck: 'ready', editor: !!(document.querySelector('.ProseMirror') || {}).editor } : api;
})();
