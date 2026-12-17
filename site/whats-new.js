// What's new (site/pages/whats-new.html, its posts from site/whats-new/).
//
// On every page: the site bar's dot by What's new, shown until this browser has opened the page
// since the newest post (build_site.py puts that post's date and id on the dot).
//
// On the page itself (boot.js calls placeWhatsNew once the posts are in): each post's reactions,
// and for a post that closes feedback notes, "You asked for this" (with how many other players
// did) for those who did. The page prints no request count; credit for an idea goes on the item
// itself in the post. Both come from /auth/reactions (infra/lambda/ingest/reactions.py).
// Anyone can see the counts; reacting signs in through Steam first and comes back to the post.
// A "Who reacted" button under each bar opens an inline list of the Steam names behind each
// reaction (GET /auth/reactions?who=<post>, readable signed out), loaded on first open. After the
// player's own change with the list open it is read again with fresh=1, and a reply older than
// the latest request is dropped. Steam IDs never reach the page; a name links to /u/<slug> when
// that player has a published profile.
(function () {
  "use strict";
  // reactions.KINDS, in the same order. The art is the game's, already on the site.
  const KINDS = [
    { kind: "flame", label: "Rest Site", src: "/node_icons/rest_site.png" },
    { kind: "elite", label: "Elite", src: "/node_icons/elite.png" },
    { kind: "skull", label: "Red Skull", src: "/thumbs/relic_images/red_skull.webp" },
    { kind: "eye", label: "Glass Eye", src: "/thumbs/relic_images/glass_eye.webp" },
    { kind: "huh", label: "Unknown", src: "/node_icons/event.png" },
    { kind: "flower", label: "Happy Flower", src: "/thumbs/relic_images/happy_flower.webp" },
  ];
  const SEEN_KEY = "smst-whats-new-seen";

  function seen(value) {
    try {
      if (value === undefined) return localStorage.getItem(SEEN_KEY);
      localStorage.setItem(SEEN_KEY, value);
    } catch (e) { /* storage off: the dot just keeps showing */ }
    return null;
  }

  const dot = document.querySelector(".new-dot[data-latest]");
  const latest = dot ? dot.dataset.latest : "";
  if (dot && !/^\/whats-new(\/|$)/.test(location.pathname) && seen() !== latest) dot.hidden = false;

  let signedIn = false;
  const posts = {};  // post id -> {bar, counts: {kind: n}, mine: Set, busy: Set}

  function el(tag, props, children) {
    const node = Object.assign(document.createElement(tag), props || {});
    (children || []).forEach(c => node.append(c));
    return node;
  }

  function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }

  function render(id) {
    const post = posts[id];
    post.bar.querySelectorAll("button.react").forEach(button => {
      const { kind, label } = KINDS.find(k => k.kind === button.dataset.kind);
      const n = post.counts[kind] || 0;
      const on = post.mine.has(kind);
      button.setAttribute("aria-pressed", String(on));
      button.querySelector(".react-count").textContent = n ? String(n) : "";
      button.title = `${label}${n ? ` · ${plural(n, "reaction")}` : ""}${signedIn ? "" : " · sign in to react"}`;
      button.setAttribute("aria-label", `${label}, ${plural(n, "reaction")}${on ? ", including yours" : ""}`);
    });
    const any = Object.values(post.counts).some(n => n > 0);
    post.whoButton.hidden = !any;
    if (!any) closeWho(id);
  }

  function say(id, message) {
    const status = posts[id].bar.querySelector(".react-status");
    status.textContent = message;
    clearTimeout(status.timer);
    if (message) status.timer = setTimeout(() => { status.textContent = ""; }, 6000);
  }

  function buildBar(article) {
    const id = article.dataset.post;
    const bar = article.querySelector(".post-reactions") || article.appendChild(el("div", { className: "post-reactions" }));
    bar.setAttribute("role", "group");
    bar.setAttribute("aria-label", "Reactions");
    bar.hidden = true;  // until the counts load; left hidden if they can't
    const whoButton = el("button", { type: "button", className: "react-who-btn", textContent: "Who reacted" });
    whoButton.setAttribute("aria-expanded", "false");
    const whoPanel = el("div", { className: "react-who", hidden: true });
    whoPanel.id = `who-${id}`;
    whoButton.setAttribute("aria-controls", whoPanel.id);
    bar.replaceChildren(...KINDS.map(({ kind, label, src }) => el("button", {
      type: "button", className: "react",
    }, [
      el("img", { src, alt: "", width: 22, height: 22, loading: "lazy", decoding: "async" }),
      el("span", { className: "react-count" }),
    ])), whoButton, el("span", { className: "react-status", role: "status" }),
    whoPanel);
    bar.querySelectorAll("button.react").forEach((button, i) => {
      button.dataset.kind = KINDS[i].kind;
      button.addEventListener("click", () => toggle(id, KINDS[i].kind));
    });
    posts[id] = { bar, counts: {}, mine: new Set(), busy: new Set(), whoButton, whoPanel,
                  whoOpen: false, whoLoaded: false, whoRequest: 0 };
    whoButton.hidden = true;  // until the post has a reaction
    whoButton.addEventListener("click", () => {
      if (posts[id].whoOpen) closeWho(id); else openWho(id);
    });
  }

  function closeWho(id) {
    const post = posts[id];
    if (!post.whoOpen) return;
    post.whoOpen = false;
    post.whoRequest++;  // a reply still on its way is no longer wanted
    post.whoPanel.hidden = true;
    post.whoButton.setAttribute("aria-expanded", "false");
  }

  function openWho(id) {
    const post = posts[id];
    post.whoOpen = true;
    post.whoPanel.hidden = false;
    post.whoButton.setAttribute("aria-expanded", "true");
    if (!post.whoLoaded) loadWho(id, false);
  }

  function showWho(id, who) {
    const post = posts[id];
    const rows = KINDS.filter(k => who[k.kind]).map(({ kind, label, src }) => {
      const { names, more } = who[kind];
      const list = el("span", { className: "react-who-names" });
      names.forEach((n, i) => {
        if (i) list.append(", ");
        list.append(n.slug ? el("a", { href: "/u/" + encodeURIComponent(n.slug), textContent: n.name })
                           : document.createTextNode(n.name));
      });
      if (more > 0) list.append(el("span", { className: "react-who-more", textContent: `${names.length ? " " : ""}+${more} more` }));
      return el("p", { className: "react-who-row" }, [
        el("img", { src, alt: label, width: 22, height: 22, decoding: "async" }),
        el("span", { className: "react-who-count", textContent: String(names.length + Math.max(0, more)) }),
        list,
      ]);
    });
    post.whoPanel.replaceChildren(...rows);
    post.whoLoaded = true;
  }

  async function loadWho(id, fresh) {
    const post = posts[id];
    const request = ++post.whoRequest;
    if (!post.whoLoaded) post.whoPanel.replaceChildren(el("p", { className: "react-who-msg", textContent: "Loading…" }));
    try {
      const data = await call({ credentials: "same-origin" },
        `who=${encodeURIComponent(id)}${fresh ? "&fresh=1" : ""}`);
      if (request !== post.whoRequest) return;
      showWho(id, data.who || {});
    } catch (e) {
      if (request !== post.whoRequest) return;
      post.whoLoaded = false;
      const retry = el("button", { type: "button", className: "react-who-btn", textContent: "Try again" });
      retry.addEventListener("click", () => loadWho(id, true));
      post.whoPanel.replaceChildren(el("p", { className: "react-who-msg" },
        ["Couldn't load who reacted. ", retry]));
    }
  }

  function take(data) {
    signedIn = !!data.signedIn;
    Object.entries(data.posts || {}).forEach(([id, view]) => {
      const post = posts[id];
      if (!post) return;
      post.counts = view.counts || {};
      post.mine = new Set(view.mine || []);
      post.bar.hidden = false;
      render(id);
      if (view.asked) showAsked(post.bar.closest("article"), view.asked);
    });
  }

  function showAsked(article, asked) {
    article.querySelector(".post-asked")?.remove();
    if (!asked.mine) return;
    const others = Math.max(0, asked.count - 1);
    const text = others ? `You asked for this, with ${plural(others, "other player")}` : "You asked for this";
    const line = el("p", { className: "post-asked", textContent: text });
    article.querySelector(".post-content").prepend(line);
  }

  async function call(options, query) {
    const response = await fetch("/auth/reactions" + (query ? "?" + query : ""), options);
    let data = {};
    try { data = await response.json(); } catch (e) { /* not JSON: a 404 from a local server */ }
    if (!response.ok) throw Object.assign(new Error(data.message || "Reactions are unavailable right now."), { status: response.status });
    return data;
  }

  async function toggle(id, kind) {
    const post = posts[id];
    if (!signedIn) {
      location.assign("/auth/login?next=" + encodeURIComponent(`/whats-new/${id}`));
      return;
    }
    if (post.busy.has(kind)) return;
    post.busy.add(kind);
    const on = !post.mine.has(kind);
    const before = { counts: { ...post.counts }, mine: new Set(post.mine) };
    // Show it at once; the answer brings the real counts.
    post.counts[kind] = Math.max(0, (post.counts[kind] || 0) + (on ? 1 : -1));
    if (on) post.mine.add(kind); else post.mine.delete(kind);
    render(id);
    try {
      take(await call({ method: "POST", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ post: id, kind, on }) }));
      if (post.whoOpen) loadWho(id, true);
    } catch (e) {
      post.counts = before.counts;
      post.mine = before.mine;
      if (e.status === 401) signedIn = false;
      render(id);
      say(id, e.status === 401 ? "Sign in again to react." : e.message);
    } finally {
      post.busy.delete(kind);
    }
  }

  window.placeWhatsNew = function (section, postId) {
    if (latest) {
      seen(latest);
      if (dot) dot.hidden = true;
    }
    const articles = [...section.querySelectorAll("article.post[data-post]")];
    articles.forEach(buildBar);
    if (postId) {
      const target = articles.find(a => a.dataset.post === postId);
      if (target) {
        articles[0].querySelector("details").open = false;
        target.querySelector("details").open = true;
        target.classList.add("post-focus");
        const title = target.querySelector(".post-head h2")?.textContent.trim();
        if (title) document.title = `${title} — What's new — Slay My Stats`;
        target.scrollIntoView({ block: "start" });
      } else {
        section.prepend(el("p", { className: "posts-missing",
          textContent: "That post isn't here any more. Here's everything else." }));
      }
    }
    if (!articles.length) return;
    const params = new URLSearchParams({ posts: articles.map(a => a.dataset.post).join(",") });
    const fixes = articles.filter(a => a.dataset.fixes)
      .map(a => `${a.dataset.post}:${a.dataset.fixes.split(",").join(".")}`);
    if (fixes.length) params.set("fixes", fixes.join(","));
    call({ credentials: "same-origin" }, params.toString()).then(take).catch(() => { /* bars stay hidden */ });
  };
})();
