// Page speed reports: how long a page takes to be shown, how taps respond and which of our scripts' errors
// happen. A report is one GET of /perf.txt; CloudFront's access log keeps its query for the morning digest and
// nothing reads the reply. Only these fields are sent, never a slug, run number, name, message, address or URL:
//   all    v, b (site code version), p (page), d (phone|desktop), t (view|taps|err)
//   view   k (load|move), s (shown|left|failed|hidden), ms, dl (load of a player page: when the player's data arrived)
//          shown run views also: su (summary painted), qd (last queued section drawn), js (time in the section steps
//          under the summary), ly (layout forced after each), pw (how long the page waited for the party members'
//          copies), a (back to a run already drawn), fa (the run was won and went through all three acts).
//          A view whose run was drawn twice sends no qd, js or ly
//          hidden: the document was hidden when it opened and its load is not timed; pr when it was prerendering
//   taps   n, ms (slowest), c (its control), ev (slowest Event Timing), m, mm, mx (Modded tag), ox (other
//          pop-ups that closed by themselves)
//   err    e (error type), f (our file), l, c (line, column)
//   all    q (the report's number in this page load, from 1), x (a|b|c, a page load opened with ?test=)
// Runs before every other script. Nothing here may throw into the page, touch the DOM or be stored.
(function () {
  if (navigator.webdriver || !/^((gamma\.)?slay-my-stats\.com|localhost|127\.0\.0\.1)$/.test(location.hostname)) return;

  const safe = fn => (...args) => { try { return fn(...args); } catch (e) { /* never into the page */ } };
  const on = (target, type, fn) => target.addEventListener(type, safe(fn), { capture: true, passive: true });
  const afterPaint = fn => requestAnimationFrame(() => setTimeout(safe(fn), 0));
  const now = () => performance.now();
  const hidden = () => document.visibilityState === "hidden";

  // ---- Sending -----------------------------------------------------------------------------------------
  const queue = [];
  // A marked test visit (site/boot.js draws its variants): read once, kept for this page load only.
  const test = new URLSearchParams(location.search).getAll("test");
  const mark = test.length === 1 && /^[abc]$/.test(test[0]) ? { x: test[0] } : {};
  let sends = 0, seq = 0, code;
  function post(page, t, fields) {
    // Errors have their own cap of 3. A count (n, m, mx, ox) past 1000 or a time past 120000 ms is sent as that limit;
    // line and column are sent as they are.
    if (t !== "err") {
      if (++sends > 60) return;
      for (const k in fields) {
        const limit = /^(n|m|mx|ox)$/.test(k) ? 1000 : 120000;
        if (fields[k] > limit) fields[k] = limit;
      }
    }
    code ||= document.querySelector('meta[name="site-code"]')?.content;
    const phone = matchMedia("(pointer: coarse)").matches && Math.min(screen.width, screen.height) < 600;
    const query = new URLSearchParams({ v: 1, b: code, p: page, d: phone ? "phone" : "desktop", t, ...fields, q: ++seq, ...mark });
    // Default credentials: gamma's gate needs its cookie.
    fetch(`/perf.txt?${query}`, { cache: "no-store", keepalive: true, referrerPolicy: "no-referrer" }).catch(() => {});
  }
  const drain = safe(() => { while (queue.length) post(...queue.shift()); });
  function later(page, t, fields) {
    queue.push([page, t, fields]);
    if (window.requestIdleCallback) requestIdleCallback(drain, { timeout: 2000 }); else setTimeout(drain, 200);
  }

  // ---- Views -------------------------------------------------------------------------------------------
  const path = location.pathname.replace(/(.)\/$/, "$1");
  const profile = path.startsWith("/u/");
  const TABS = { overview: "overview", detail: "run", partners: "partners", cards: "cards", relics: "relics", events: "events", seeds: "seeds" };
  const SITE = ["players", "op-runs", "hall-of-fame", "tips", "feedback", "whats-new", "about", "upload"];
  // [page, key] of the address. A run page's key names the run; null until one is chosen.
  function here() {
    const [tab, ts] = location.hash.slice(1).split("/");
    if (profile) {
      const page = TABS[tab] || "overview";
      return [page, page !== "run" ? page : /^\d+$/.test(ts) ? "run:" + ts : null];
    }
    const name = path.split("/")[1];
    const page = !name || name === "index.html" ? (tab === "upload" ? "upload" : "home") : SITE.includes(name) ? name : "other";
    return [page, page];
  }
  // done: nothing more to time (shown, left, failed, or the document was hidden when it began).
  // draw: how a run view was drawn (su, qd, js, ly, pw, a).
  const make = (page, key, k, start) => ({ page, key, k, start, done: hidden(), open: 0, taps: {}, draw: {} });
  let view = make(...here(), "load", 0), previous = null;
  view.background = hidden();
  // The last tap or click, and the last hashchange or popstate: when it happened (At, the event's own time) and when
  // its listener ran (Seen), which is later when the page was busy.
  let tapAt = -1e9, tapSeen = -1e9, navAt = -1e9, navSeen = -1e9;

  function close(v, s) {
    v.done = true;
    const fields = { k: v.k, s, ms: Math.round(now() - v.start), ...(v.dl ? { dl: v.dl } : {}) };
    if (s === "shown" && v.page === "run") {
      for (const k of ["su", "qd", "js", "ly", "pw", "a", "fa"]) {
        // A second drawing's section figures would be a mix with the first's.
        if (v.draw[k] != null && !(v.draw.twice && /^(qd|js|ly)$/.test(k))) fields[k] = Math.round(v.draw[k]);
      }
    }
    later(v.page, "view", fields);
  }

  function begin(page, key) {
    if (view.page === page && (key == null || view.key === key)) return;
    if (view.page === page && view.key == null) { view.key = key; return; }
    // Opened in the background, and no press or navigation since it came to the front: what it goes on to draw
    // is still that load, never timed.
    if (view.background && !press) { view.page = page; view.key = key; return; }
    // Not shown yet and the visitor has done nothing since: the same wait, under its right name.
    if (!view.done && tapAt <= view.start && navAt <= view.start) { view.page = page; view.key = key; view.asked = false; view.draw = {}; return; }
    const at = now(), nav = navSeen >= tapSeen && at - navSeen < 500, since = (nav ? navSeen : at) - tapSeen;
    const start = since >= 0 && since <= 500 ? tapAt : nav ? navAt : at;
    if (!view.done) close(view, "left");
    sendTaps(view);
    previous = view;
    view = make(page, key ?? null, "move", start);
  }

  // The content of `page` (the current view's when not named) is in: recorded once it is painted.
  function shown(page) {
    const v = view;
    if (v.done || v.asked || (page && page !== v.page)) return;
    v.asked = true;
    const key = v.key;
    afterPaint(() => { if (v === view && !v.done && v.key === key && !hidden()) close(v, "shown"); });
  }
  // The run page's drawing (js/run-detail.js): its summary is in the document, a step under it has run
  // (ran and layout are durations), its last queued section is in. `again`: back to a run still drawn.
  // `waiting` and `arrived`: the page has nothing left to draw until the party members' copies are in. The first
  // unanswered `waiting` of a drawing counts.
  const drawing = () => (view.page === "run" && !view.done ? view.draw : null);
  // `full`: the run on show was won and has all three acts.
  function summary(full) {
    const v = view, d = drawing();
    if (!d) return;
    d.fa = full ? 1 : null;
    delete d.a;
    delete d.from;
    if (d.asked) { d.twice = true; return; }
    d.asked = true;
    afterPaint(() => { if (!hidden()) d.su = now() - v.start; });
  }
  function step(ran, layout) {
    const d = drawing();
    if (d) { d.js = (d.js || 0) + ran; d.ly = (d.ly || 0) + layout; }
  }
  function queued() { const d = drawing(); if (d) d.qd = now() - view.start; }
  function waiting() { const d = drawing(); if (d) d.from ??= now(); }
  function arrived() {
    const d = drawing();
    if (d && d.from != null) { d.pw = (d.pw || 0) + now() - d.from; delete d.from; }
  }
  function again() { const d = drawing(); if (d) d.a = 1; }
  function data() { if (profile && view.k === "load" && !view.done) view.dl = Math.round(now()); }
  function failed() { if (!view.done) close(view, "failed"); }

  // ---- Taps --------------------------------------------------------------------------------------------
  const CONTROLS = [["modded", ".run-modded-tag"], ["run-row", ".detail-run-item"], ["tab", ".page-tab"],
    ["filter", "#shared-filter-bar,#detail-tag-filter,#detail-partner-filter,#detail-act-filter,.filters-ctl,.op-filters,.roster-controls,.showcase-mode-filter,#controls"],
    ["card", ".card-tile,[data-card-pop]"], ["relic", ".relic-tile"], ["chart", "canvas"], ["link", "a[href]"], ["button", "button,[role=button]"]];
  // A tap on anything else (plain text, blank space) is not counted.
  const TARGET = "a[href],button,input,select,textarea,summary,label,canvas,[tabindex]:not([tabindex='-1']),[role=button],[role=option],[role=tab]," +
    "[data-tip],[data-encounter-tip],[data-pick],[data-card-pop],[data-sort]," +
    ".run-modded-tag,.card-tile,.relic-tile,.fav-item,.node-card,.run-boon-wrap,.site-tip";
  const open = new Set();
  let down = null, lastDown = null, tap = null, popup = null;
  let press = 0, clickedPress = -1;   // pointerdowns and keydowns so far, and the last one whose tap or click is noted

  // A tap ends at the first frame after the last thing it set off: its pointerup, click or pop-up.
  function paint(t) {
    t.wait++;
    afterPaint(() => {
      t.end = now() - t.start;
      if (!--t.wait) setTimeout(safe(() => commit(t)), Math.max(0, t.seen + 500 - now()));
    });
  }
  // Only what the tap's own press set off, on what was tapped, within half a second.
  function extend(el) {
    if (tap && !tap.done && tap.press === press && now() - tap.seen <= 500 && (tap.el.contains(el) || el.contains(tap.el))) paint(tap);
  }
  function noteTap(at) { clickedPress = press; tapAt = at; tapSeen = now(); }
  function commit(t) {
    if (t.done || t.wait) return;
    t.done = true;
    open.delete(t);
    const v = t.v, s = v.taps;
    v.open--;
    if (t.end) {
      s.n = (s.n || 0) + 1;
      if (!(s.ms >= t.end)) { s.ms = t.end; s.c = t.c; }
      if (t.c === "modded") { s.m = (s.m || 0) + 1; s.mm = Math.max(s.mm || 0, t.end); }
    }
    if (v.gone) sendTaps(v);
  }
  // The taps of a view that is left, or of a page being hidden. A tap still painting is waited for.
  function sendTaps(v) {
    if (v.open) { v.gone = true; return; }
    observer?.takeRecords().forEach(timed);
    const s = v.taps;
    if (!s.n) return;
    const ms = x => Math.round(x || 0);
    later(v.page, "taps", { n: s.n, ms: ms(s.ms), c: s.c, ...(s.ev ? { ev: ms(s.ev) } : {}),
      ...(s.m ? { m: s.m, mm: ms(s.mm), mx: s.mx || 0 } : {}), ...(s.ox ? { ox: s.ox } : {}) });
    v.taps = {};
  }

  function disturb() { if (popup) popup.disturbed = true; }
  on(window, "pointerdown", e => {
    disturb();
    press++;
    lastDown = { type: e.pointerType, at: now() };
    down = e.isPrimary && e.button === 0 ? { id: e.pointerId, x: e.clientX, y: e.clientY } : null;
  });
  on(window, "pointercancel", () => { down = null; });
  on(window, "pointerup", e => {
    const d = down;
    down = null;
    if (!d || e.pointerId !== d.id || e.button !== 0 || Math.hypot(e.clientX - d.x, e.clientY - d.y) >= 10) return;
    noteTap(e.timeStamp);
    const el = e.composedPath()[0];
    if (!el.closest?.(TARGET)) return;
    tap = { v: view, el, press, seen: tapSeen, start: e.timeStamp, c: CONTROLS.find(([, sel]) => el.closest(sel))?.[0] || "other", wait: 0, end: 0 };
    open.add(tap);
    view.open++;
    paint(tap);
  });
  on(window, "click", e => {
    if (!e.isTrusted) return;
    // A keyboard's click has no pointerup before it. A pointer's keeps the time of its pointerup.
    if (clickedPress !== press) noteTap(e.timeStamp);
    extend(e.composedPath()[0]);
  });
  on(window, "scroll", disturb);
  on(window, "keydown", () => { press++; disturb(); });
  const navigated = e => {
    navAt = e.timeStamp;
    navSeen = now();
    if (!hidden()) view.background = false;
  };
  on(window, "hashchange", navigated);
  on(window, "popstate", navigated);

  // Event Timing, where the browser has it: the slowest interaction of each view.
  function timed(entry) {
    if (!entry.interactionId) return;
    const s = (previous && entry.startTime <= view.start ? previous : view).taps;
    s.ev = Math.max(s.ev || 0, entry.duration);
  }
  let observer = null;
  safe(() => {
    const made = new PerformanceObserver(safe(list => list.getEntries().forEach(timed)));
    made.observe({ type: "event", durationThreshold: 16, buffered: true });
    observer = made;
  })();

  // A pop-up opened by a finger that shuts within 700 ms with nothing done to it closed by itself.
  function tipShown(trigger) {
    const at = now();
    if (lastDown && lastDown.type !== "mouse") extend(trigger);   // a mouse's hover is not part of its click
    if (popup?.trigger === trigger) return;
    popup = lastDown && lastDown.type !== "mouse" && at - lastDown.at < 1000
      ? { trigger, at, v: view, field: trigger.closest?.(".run-modded-tag") ? "mx" : "ox" } : null;
  }
  function tipHidden(onPurpose) {
    const p = popup;
    popup = null;
    if (p && !onPurpose && !p.disturbed && now() - p.at < 700) p.v.taps[p.field] = (p.v.taps[p.field] || 0) + 1;
  }

  // ---- Script errors -----------------------------------------------------------------------------------
  const reported = new Set();
  // Only a file of ours, named as build_site.py names it, its hash taken off.
  function ours(file) {
    return file?.startsWith(location.origin + "/") && /^([a-z][a-z-]*)\.[0-9a-f]{10}\.js$/.exec(file.slice(location.origin.length + 1))?.[1];
  }
  function error(err, file, line, column) {
    let name = ours(file);
    if (!name) {
      const frame = [...String(err?.stack).matchAll(/(https?:\/\/[^\s()@]+?):(\d+):(\d+)/g)].find(f => ours(f[1]));
      if (!frame) return;
      [name, line, column] = [ours(frame[1]), +frame[2], +frame[3]];
    }
    const e = /^[A-Za-z]{1,40}$/.test(err?.name) ? err.name : "Error";
    const id = [e, name, line, column].join();
    if (reported.has(id) || reported.size >= 3) return;
    reported.add(id);
    later(view.page, "err", { e, f: name + ".js", l: line | 0, c: column | 0 });
  }
  on(window, "error", e => { if (e instanceof ErrorEvent) error(e.error, e.filename, e.lineno, e.colno); });
  on(window, "unhandledrejection", e => error(e.reason));

  // ---- Opened in the background ------------------------------------------------------------------------
  safe(() => {
    if (view.background) later(view.page, "view", { k: "load", s: "hidden", ms: 0, ...(document.prerendering ? { pr: 1 } : {}) });
  })();

  // ---- Leaving -----------------------------------------------------------------------------------------
  function leave() {
    for (const t of open) { t.wait = 0; commit(t); }
    if (!view.done) close(view, "left");
    sendTaps(view);
    drain();
  }
  on(document, "visibilitychange", () => { if (hidden()) leave(); });
  on(window, "pagehide", leave);

  window.SmsSpeed = { begin: safe(begin), shown: safe(shown), data: safe(data), failed: safe(failed),
    summary: safe(summary), step: safe(step), queued: safe(queued), waiting: safe(waiting), arrived: safe(arrived),
    again: safe(again), tipShown: safe(tipShown), tipHidden: safe(tipHidden) };
})();
