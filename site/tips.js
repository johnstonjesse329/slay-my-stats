// Tips page (site/pages/tips.html, data from site/tips/tips.json through build_site.tips_site_data).
//
// boot.js loads this file on /tips only and calls SmsTips.place(host, doc). The filtering, counts,
// picking and address logic are plain functions at the top (tested in node by
// infra/tests/test_tips.py); place() is the DOM part under them.
//
// Filters: character tabs, one topic (chips; a select on phones) and one creator. They live in the
// address as ?char=silent&topic=elites&creator=jorbs, defaults left out, and Back restores them.
// A tip the data marks "outdated" (from an older game build) is hidden unless "Show outdated tips" is
// ticked (?outdated=1); counts and "Show all N" only count the tips that are visible.
(function (root) {
  "use strict";

  // Every word the page adds (drafts until the owner approves them). Topic labels by topic key.
  const TEXT = {
    all: "All",
    allTopics: "All topics",
    allCreators: "All creators",
    characterLabel: "Character",
    topicLabel: "Topic",
    creatorLabel: "Creator",
    act: n => `Act ${n}`,
    showAll: n => `Show all ${n}`,
    none: "No tips",
    showOutdated: "Show outdated tips",
    filters: "Filters",
    outdatedNote: b => `From build ${b}, since changed.`,
    seeNewer: "See the newer tip.",
    buildAtUpload: b => `Build current at upload: ${b}`,
    clear: "Clear filters",
    topics: {
      pathing: "Pathing",
      elites: "Elites",
      deckbuilding: "Deckbuilding",
      "card-picks": "Card picks",
      shops: "Shops",
      "rest-sites": "Rest sites",
      "relics-potions": "Relics & potions",
      combat: "Combat",
      mindset: "Mindset",
      "character-plan": "Character plan",
      "co-op": "Co-op",
    },
  };

  const PREVIEW = 3;  // tips a topic group shows under "All topics" before "Show all"
  const CHAR_ORDER = ["ironclad", "silent", "defect", "regent", "necrobinder", "fool"];
  // The three character colours too dark for text get a lighter tint (CHAR_TEXT_TINT in js/data.js).
  const TEXT_TINT = { "#e05c5c": "#e28b8b", "#5b9bd5": "#7fb0e0", "#b07dd4": "#c08ee0" };

  const slug = s => String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const DEFAULTS = { char: "all", topic: "all", creator: "all", outdated: false };

  // "m:ss", or "h:mm:ss" from an hour on.
  function fmtTime(t) {
    const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = t % 60;
    const two = n => String(n).padStart(2, "0");
    return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
  }
  // "Mar 8, 2026" (in the visitor's language) from a "YYYY-MM-DD" calendar date, with no timezone shift.
  function fmtDate(iso) {
    const [y, m, d] = iso.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  }
  // The upload date of a tip's video ("" when the data has none).
  const videoDate = (doc, tip) => ((doc.videos || {})[tip.video] || {}).date || "";
  // The game build current when a tip's video went up ("" when the data has none).
  const videoBuild = (doc, tip) => ((doc.videos || {})[tip.video] || {}).gameBuild || "";
  const isOutdated = t => t.status === "outdated";
  const videoUrl = tip =>`https://www.youtube.com/watch?v=${encodeURIComponent(tip.video)}&t=${tip.t}`;

  // The characters that have tips, in roster order (unknown ones after, by name), as lower-case keys.
  function characters(tips) {
    const have = [...new Set(tips.map(t => t.character).filter(c => c !== "any").map(c => c.toLowerCase()))];
    const rank = c => (CHAR_ORDER.includes(c) ? CHAR_ORDER.indexOf(c) : CHAR_ORDER.length);
    return have.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
  }
  // [{key, name}] for every creator, by name.
  function creators(tips) {
    const names = [...new Set(tips.map(t => t.creator))].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
    return names.map(name => ({ key: slug(name), name }));
  }

  // The address's filters, each one kept only when the data knows it.
  function parseQuery(search, doc) {
    const q = new URLSearchParams(search);
    const char = (q.get("char") || "").toLowerCase();
    const topic = q.get("topic") || "";
    const creator = (q.get("creator") || "").toLowerCase();
    return {
      char: characters(doc.tips).includes(char) ? char : "all",
      topic: doc.topics.includes(topic) ? topic : "all",
      creator: creators(doc.tips).some(c => c.key === creator) ? creator : "all",
      outdated: q.get("outdated") === "1" && doc.tips.some(isOutdated),
    };
  }
  function buildQuery(state) {
    const q = new URLSearchParams();
    for (const k of ["char", "topic", "creator"]) if (state[k] !== DEFAULTS[k]) q.set(k, state[k]);
    if (state.outdated) q.set("outdated", "1");
    const s = q.toString();
    return s ? `?${s}` : "";
  }

  // The tips a state shows, leaving out the filter named in `skip` (so a tab's count says what picking it gives).
  function matching(tips, state, skip) {
    return tips.filter(t =>
      (state.outdated || !isOutdated(t))
      && (skip === "char" || state.char === "all" || t.character.toLowerCase() === state.char)
      && (skip === "topic" || state.topic === "all" || t.topic === state.topic)
      && (skip === "creator" || state.creator === "all" || slug(t.creator) === state.creator));
  }
  const count = (tips, state, skip, key, value) => matching(tips, state, skip).filter(t =>
    key === "char" ? t.character.toLowerCase() === value : key === "topic" ? t.topic === value : true).length;

  // n tips, one per creator before any creator repeats (creators in order of first appearance, each
  // creator's own tips in source order).
  function pickSpread(tips, n) {
    const by = new Map();
    for (const t of tips) { if (!by.has(t.creator)) by.set(t.creator, []); by.get(t.creator).push(t); }
    const queues = [...by.values()], out = [];
    for (let round = 0; out.length < n && queues.some(q => q.length > round); round++) {
      for (const q of queues) if (q[round] && out.length < n) out.push(q[round]);
    }
    return out;
  }

  // The groups a state shows: [{topic, tips (all of the group, newest video first, ties in source order), shown}]
  // in topic order, empty groups left out. Under "All topics" a group shows PREVIEW tips unless its topic is
  // in `expanded`; the spread then draws each creator's newest tip first.
  function groups(doc, state, expanded) {
    const list = matching(doc.tips, state);
    return doc.topics.map(topic => {
      const all = list.filter(t => t.topic === topic).sort((a, b) => videoDate(doc, b).localeCompare(videoDate(doc, a)));
      const full = state.topic !== "all" || expanded.has(topic) || all.length <= PREVIEW;
      return { topic, tips: all, shown: full ? all : pickSpread(all, PREVIEW) };
    }).filter(g => g.tips.length);
  }

  // What opening the newer tip `id` takes: {patch, topic} where patch is the filters to clear when the tip is
  // filtered out (the outdated switch stays as it is), and topic is the group to expand so the tip is in the
  // list; null when `id` is not a tip.
  function reveal(doc, state, id) {
    const target = doc.tips.find(t => t.id === id);
    if (!target) return null;
    const patch = matching([target], state).length ? {} : { char: "all", topic: "all", creator: "all" };
    return { patch, topic: target.topic };
  }

  const api = { TEXT, isOutdated, videoBuild, reveal, PREVIEW, slug, fmtTime, videoUrl, characters, creators, parseQuery, buildQuery, matching, count, pickSpread, groups, fmtDate, videoDate };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.SmsTips = api;
  if (typeof document === "undefined") return;

  // ---- The page ----------------------------------------------------------------------------
  function el(tag, props, kids) {
    const node = document.createElement(tag);
    Object.assign(node, props || {});
    for (const k of kids || []) node.append(k);
    return node;
  }
  const charName = c => c.charAt(0).toUpperCase() + c.slice(1);

  function place(host, doc) {
    const { tips } = doc;
    const chars = doc.chars || {};
    const charInfo = c => chars[c.toUpperCase()] || {};
    const charHtml = (c, withName) => {
      const info = charInfo(c);
      const color = info.color || "#a0a0b8";
      const icon = info.icon ? `<img class="char-icon" src="${info.icon}" alt="${withName ? "" : charName(c)}">` : "";
      return `<span class="char-label" style="--char-color:${color};--char-text:${TEXT_TINT[color.toLowerCase()] || color}">${icon}${withName ? `<span class="tips-char-name">${charName(c)}</span>` : ""}</span>`;
    };
    let state = parseQuery(location.search, doc);
    const expanded = new Set();

    // Controls, built once; update() only changes their counts and which one is pressed.
    const tabs = el("div", { className: "tips-tabs", role: "tablist" });
    tabs.setAttribute("aria-label", TEXT.characterLabel);
    const tabBtns = new Map();
    for (const c of ["all", ...characters(tips)]) {
      const b = el("button", { type: "button", className: "opb-tab", role: "tab" });
      b.dataset.char = c;
      b.innerHTML = `${c === "all" ? TEXT.all : charHtml(c, true)}<span class="opb-count"></span>`;
      if (c === "all") b.classList.add("tips-tab-all"); else b.style.setProperty("--char-color", charInfo(c).color || "#a0a0b8");
      tabBtns.set(c, b);
      tabs.append(b);
    }
    const chips = el("div", { className: "tips-chips", role: "group" });
    chips.setAttribute("aria-label", TEXT.topicLabel);
    const chipBtns = new Map();
    for (const k of ["all", ...doc.topics]) {
      const b = el("button", { type: "button", className: "pill pill-sm tips-chip" });
      b.dataset.topic = k;
      b.innerHTML = `<span class="tips-chip-name">${k === "all" ? TEXT.allTopics : TEXT.topics[k]}</span><span class="opb-count"></span>`;
      chipBtns.set(k, b);
      chips.append(b);
    }
    const topicSelect = el("select", { className: "roster-sort tips-topic-select" });
    topicSelect.setAttribute("aria-label", TEXT.topicLabel);
    const creatorSelect = el("select", { className: "roster-sort tips-creator-select" });
    creatorSelect.setAttribute("aria-label", TEXT.creatorLabel);
    creatorSelect.append(el("option", { value: "all", textContent: TEXT.allCreators }),
      ...creators(tips).map(c => el("option", { value: c.key, textContent: c.name })));
    const list = el("div", { className: "tips-list" });
    const outdatedBox = el("input", { type: "checkbox" });
    const outdatedLabel = el("label", { className: "tips-outdated-toggle" }, [outdatedBox, document.createTextNode(TEXT.showOutdated)]);
    outdatedLabel.hidden = !tips.some(isOutdated);

    // Phones: the controls sit behind the shared Filters control (dashboard.css), with the picked character
    // and its count beside it; on a wider window the wrappers add no box (players.css).
    const filtersBtn = el("button", { type: "button", className: "filter-summary filters-btn" });
    filtersBtn.innerHTML = `<span class="filter-label">${TEXT.filters}</span> <span class="filters-count"></span>`;
    filtersBtn.setAttribute("aria-expanded", "false");
    const filtersX = el("button", { type: "button", className: "filters-x", textContent: "✕", hidden: true });
    filtersX.setAttribute("aria-label", TEXT.clear);
    const filtersCtl = el("div", { className: "filters-ctl" }, [filtersBtn, filtersX]);
    const picked = el("span", { className: "tips-picked" });
    const controls = el("div", { className: "tips-controls" }, [el("div", { className: "tips-filterrow" }, [filtersCtl, picked]),
      el("div", { className: "tips-panel" }, [el("div", { className: "tips-top" }, [tabs, creatorSelect]), chips, topicSelect, outdatedLabel])]);
    filtersBtn.addEventListener("click", () => filtersBtn.setAttribute("aria-expanded", String(controls.classList.toggle("expanded"))));
    // Escape closes the open panel and returns focus to its button, as on OP runs.
    controls.addEventListener("keydown", e => {
      if (e.key !== "Escape" || e.defaultPrevented || !controls.classList.contains("expanded")) return;
      e.preventDefault();
      controls.classList.remove("expanded");
      filtersBtn.setAttribute("aria-expanded", "false");
      filtersBtn.focus({ preventScroll: true });
    });
    filtersX.addEventListener("click", () => { set({ ...DEFAULTS }); filtersBtn.focus({ preventScroll: true }); });

    host.textContent = "";
    host.append(controls, list);

    function tipHtml(t) {
      const act = t.act !== "any" ? `<span class="tips-act">${TEXT.act(t.act)}</span>` : "";
      const who = state.char === "all" && t.character !== "any" ? `<span class="tips-who">${charHtml(t.character.toLowerCase(), false)}</span>` : "";
      const link = `<a class="tips-link" href="${videoUrl(t)}" target="_blank" rel="noopener">${esc(t.creator)} ${fmtTime(t.t)} ↗</a>`;
      const date = videoDate(doc, t);
      const build = videoBuild(doc, t);
      const built = build ? `<span class="tips-build">${esc(TEXT.buildAtUpload(build))}</span>` : "";
      const when = date ? `<time datetime="${esc(date)}">${fmtDate(date)}</time>` : "";
      const note = isOutdated(t) ? `<span class="tips-outdated-note">${esc(TEXT.outdatedNote(build))}${
        t.supersededBy ? ` <a class="tips-newer" href="#" data-tip="${esc(t.supersededBy)}">${TEXT.seeNewer}</a>` : ""}</span>` : "";
      return `<li class="tips-row${isOutdated(t) ? " tips-outdated" : ""}" data-tip-id="${esc(t.id)}"><span class="tips-text">${esc(t.text)}</span> <span class="tips-meta">${who}${act}${link}${when}${built}</span>${note}</li>`;
    }

    function update() {
      for (const [c, b] of tabBtns) {
        b.setAttribute("aria-selected", String(c === state.char));
        b.querySelector(".opb-count").textContent = (c === "all" ? matching(tips, { ...state, char: "all" }).length : count(tips, state, "char", "char", c)).toLocaleString();
      }
      topicSelect.textContent = "";
      for (const [k, b] of chipBtns) {
        const n = (k === "all" ? matching(tips, state, "topic").length : count(tips, state, "topic", "topic", k)).toLocaleString();
        b.setAttribute("aria-pressed", String(k === state.topic));
        b.querySelector(".opb-count").textContent = n;
        topicSelect.append(el("option", { value: k, selected: k === state.topic, textContent: `${k === "all" ? TEXT.allTopics : TEXT.topics[k]} (${n})` }));
      }
      creatorSelect.value = state.creator;
      outdatedBox.checked = state.outdated;
      const on = Object.keys(DEFAULTS).filter(k => state[k] !== DEFAULTS[k]).length;
      filtersCtl.classList.toggle("on", on > 0);
      filtersCtl.querySelector(".filters-count").textContent = on || "";
      filtersX.hidden = !on;
      picked.innerHTML = tabBtns.get(state.char).innerHTML;
      const shown = groups(doc, state, expanded);
      list.classList.toggle("tips-single", state.topic !== "all");
      if (!shown.length) {
        list.innerHTML = `<div class="tips-none" role="status"><p>${TEXT.none}</p><button type="button" class="pill tips-clear">${TEXT.clear}</button></div>`;
        return;
      }
      list.innerHTML = shown.map(g => `<section class="tips-group"><h2>${TEXT.topics[g.topic]}</h2><ul>${g.shown.map(tipHtml).join("")}</ul>${
        g.shown.length < g.tips.length ? `<button type="button" class="pill pill-sm tips-more" data-topic="${g.topic}">${TEXT.showAll(g.tips.length.toLocaleString())}</button>` : ""}</section>`).join("");
    }
    const esc = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

    // A change made by the visitor adds a history entry; Back restores the one before.
    function set(patch) {
      state = { ...state, ...patch };
      history.pushState(null, "", location.pathname + buildQuery(state) + location.hash);
      update();
    }
    tabs.addEventListener("click", e => { const b = e.target.closest(".opb-tab"); if (b) set({ char: b.dataset.char }); });
    chips.addEventListener("click", e => { const b = e.target.closest(".tips-chip"); if (b) set({ topic: b.dataset.topic }); });
    topicSelect.addEventListener("change", () => set({ topic: topicSelect.value }));
    creatorSelect.addEventListener("change", () => set({ creator: creatorSelect.value }));
    outdatedBox.addEventListener("change", () => set({ outdated: outdatedBox.checked }));
    list.addEventListener("click", e => {
      if (e.target.closest(".tips-clear")) { set({ char: "all", topic: "all", creator: "all" }); return; }
      const newer = e.target.closest(".tips-newer");
      if (newer) {
        e.preventDefault();
        const go = reveal(doc, state, newer.dataset.tip);
        if (!go) return;
        expanded.add(go.topic);
        set(go.patch);
        const row = [...list.querySelectorAll(".tips-row")].find(r => r.dataset.tipId === newer.dataset.tip);
        if (row) row.scrollIntoView({ block: "center" });
        return;
      }
      const more = e.target.closest(".tips-more");
      if (more) { expanded.add(more.dataset.topic); update(); }
    });
    window.addEventListener("popstate", () => { state = parseQuery(location.search, doc); update(); });
    update();
  }
  api.place = place;
})(typeof window !== "undefined" ? window : globalThis);
