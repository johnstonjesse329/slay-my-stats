// Feedback on every page. One panel with two views: write a note, or review the
// inbox. The launcher carries how many notes are open on the page you are on, and a
// separate badge says how many notes and replies you have not read. The same inbox also
// fills the Feedback page (placeFeedbackBoard), with every note site-wide, an Everyone / Mine
// toggle, replies on each note and an unread count in the site bar.
// While the unread count is above zero, the launcher and the board page open on "New for you" (an option
// of the status filter, status 'new'): this player's unread followed notes of every status, newest
// activity first, fetched by id (?unread=1&notes=1) because an unread note can be old and resolved, so no
// page of a normal list holds it. That view ignores the kind, source, author and search filters and the
// scope for the visit (they keep their values for when it is left). A note seen there stays in the list
// until the view is left or reloaded, so reaching zero never switches the view mid-read. With nothing
// unread both entry points open as before. The count that read returns replaces the cached one; if the
// badge opened the view and it comes back empty (the notes were read elsewhere), the Open view shows instead.
// Signed out (prod; gamma's gate always has a session), it leads to the Steam sign-in.
(() => {
  const host = document.createElement('div');
  host.id = 'gamma-feedback';
  document.body.append(host);
  const root = host.attachShadow({mode: 'open'});
  // Every visible string of replies, the board and unread counts, in one place. DRAFT wording: the
  // owner approves it. (The site bar's "Feedback" label is the nav comment in site/pages/feedback.html.)
  const TEXT = {
    everyone: 'Everyone', mine: 'Mine',
    oneReply: '1 reply', manyReplies: n => `${n} replies`, reply: 'Reply',
    placeholder: 'Write a reply', send: 'Send', isNew: 'New', newForYou: 'New for you',
    hidden: 'Hidden by the admin', hide: 'Hide', unhide: 'Unhide',
    signedOut: 'Sign in through Steam to read and reply.',
    openBoard: 'Open the feedback board',
    tooMany: "You've replied a lot this hour. Try again later.",
    dev: 'Maintainer', needsInfo: 'Needs info', recentActivity: 'Recent activity',
    report: 'Report', reported: 'Reported', reportedN: n => `Reported ×${n}`,
    // Board column titles, left to right; the date column names what the sort dates by.
    columns: {id: 'ID', status: 'Status', kind: 'Type', note: 'Note', author: 'Author', votes: 'Upvotes', replies: 'Replies', active: 'Active', posted: 'Posted'},
  };
  // The inbox markup, for the panel and for the board page (its own shadow root).
  function inboxHtml(board) {
    const scopes = board
      ? `<button id="scope-site" type="button" aria-pressed="true">${TEXT.everyone}</button><button id="scope-mine" type="button" aria-pressed="false">${TEXT.mine}</button>`
      : `<button id="scope-site" type="button" aria-pressed="true">Whole site</button><button id="scope-page" type="button" aria-pressed="false">This page</button>`;
    // On the board every filter sits in the one row, each only as wide as its words.
    const source = `<select id="filter-source" aria-label="Source"><option value="">Any source</option><option value="website">Website</option><option value="mod">In-game</option></select>`;
    const env = `<select id="filter-env" aria-label="Environment" hidden></select>`;
    const who = `<input id="filter-author" type="search" list="author-names" placeholder="Anyone" aria-label="Author" autocomplete="off"><datalist id="author-names"></datalist>`;
    const controls = `<div id="scope" role="group" aria-label="Inbox scope">${scopes}</div>
      <div id="filters"><select id="filter-status" aria-label="Status"><option value="new">${TEXT.newForYou}</option><option value="open">Open</option><option value="waiting">${TEXT.needsInfo}</option><option value="backlog">Backlog</option><option value="resolved">Resolved</option><option value="all">All</option></select><select id="filter-kind" aria-label="Type"><option value="">Any type</option><option value="bug">Bug</option><option value="feature">Feature request</option><option value="improvement">Improvement idea</option><option value="kudos">Kudos</option></select>${source}${env}${board ? who : ''}</div>
      <div id="find"><input id="search" type="search" placeholder="Search notes" aria-label="Search notes">${board ? '' : who}<select id="sort" aria-label="Sort by"><option value="newest">Newest</option><option value="votes">Most upvotes</option><option value="activity">${TEXT.recentActivity}</option></select></div>${board ? '<button id="filters-toggle" type="button" aria-expanded="false" aria-controls="filters"><span>Filters</span><span id="filters-count"></span></button><button id="filters-x" type="button" aria-label="Clear filters" hidden>✕</button>' : ''}`;
    return `<div id="summary-row"><p id="summary"></p><button id="toggle-all" type="button">Expand all</button></div>
      ${board ? `<div id="controls">${controls}</div>` : controls}
      <div id="notes"></div>
      <button id="load-more" type="button" hidden>Load the next 25</button>
      <p id="inbox-status" role="status"></p>
      <div id="inbox-foot"><button id="copy" type="button">Copy all notes</button>${board ? '' : `<a href="/feedback">${TEXT.openBoard}</a>`}<button id="refresh" type="button">Refresh</button></div>`;
  }
  const STYLE = `
    *{box-sizing:border-box}button,textarea,a{font:inherit;touch-action:manipulation}
    button{background:transparent;color:var(--text-dim,#c9c4e2);border:1px solid var(--line,rgba(140,125,200,.2));border-radius:6px;padding:9px 12px;cursor:pointer}
    button:hover{background:rgba(255,255,255,.06);color:#fff}button:disabled{opacity:.5}a{color:#65d5ca}
    #launcher{position:fixed;right:0;top:calc(12px + var(--dock-r,.5) * (100% - 24px));transform:translateY(calc(var(--dock-r,.5) * -100%));display:flex;align-items:center;gap:6px;padding:8px 10px 8px 12px;border:1px solid var(--line,rgba(140,125,200,.2));border-right:0;border-radius:10px 0 0 10px;background:var(--panel,#211d3a);color:#fff;font-size:var(--fs-xs);font-weight:700;white-space:nowrap;box-shadow:-3px 4px 14px #0009;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none}
    #panel:not([hidden]) ~ #launcher{display:none}
    #launcher.dragging{cursor:grabbing;box-shadow:-3px 4px 20px #000c}
    #launcher:hover{background:var(--panel-2,#2a2548);color:#fff}
    #launcher.sent{background:var(--raise,#302949);border-color:transparent}
    #launcher-count{min-width:20px;padding:1px 4px;border-radius:999px;background:var(--raise,#302949);color:#fff;font-size:var(--fs-xs);font-weight:700;text-align:center}
    #launcher:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:2px solid var(--gold,#f1ce63);outline-offset:2px}
    #panel{order:1;background:var(--panel,#211d3a);border:1px solid var(--line,rgba(140,125,200,.2));border-radius:12px;padding:16px;width:420px;max-width:calc(100vw - 16px);max-height:calc(100dvh - 100px);min-width:300px;min-height:180px;display:flex;flex-direction:column;overflow:hidden;resize:both;box-shadow:0 8px 40px #0009}
    #panel > header,#panel > #tabs{flex-shrink:0}
    #view-compose,#view-inbox{min-height:0;overflow-y:auto;overscroll-behavior:contain;scrollbar-gutter:stable}
    #panel.placed{position:fixed;max-height:calc(100dvh - 16px)}
    header{cursor:grab;touch-action:none;user-select:none}header.dragging{cursor:grabbing}header button{cursor:pointer}
    h2{display:flex;align-items:center;gap:10px}
    h2::before{content:'';width:10px;height:16px;flex:none;opacity:.7;background:radial-gradient(circle,#edc782 1.3px,transparent 1.6px) 0 0/5px 5.5px}
    header:hover h2::before{opacity:1}
    #grip{position:fixed;width:12px;cursor:ew-resize;touch-action:none;z-index:1;display:flex;align-items:center;justify-content:center}
    #grip::before{content:'';width:4px;height:48px;max-height:60%;border-radius:2px;background:#82735b;opacity:.8}
    #grip:hover::before,#grip.dragging::before{background:#edc782;opacity:1}
    article.focused{outline:2px solid #edc782;outline-offset:4px;border-radius:4px}
    .bucket-snippet{display:block;color:#bcb8b0;font-size:var(--fs-xs);font-weight:400;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .bucket-author{display:block;margin-top:2px;font-size:var(--fs-xs);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .bucket > summary::before{content:'▸';color:#edc782;flex:none;margin-right:2px}
    .bucket[open] > summary::before{content:'▾'}
    .bucket-text{min-width:0;flex:1}
    #summary-row{display:flex;justify-content:space-between;align-items:baseline;gap:10px;margin:0 0 10px}
    #summary-row #summary{margin:0}
    #toggle-all{flex:none;padding:3px 10px;font-size:var(--fs-xs);border-radius:999px}
    #panel::-webkit-resizer{background:linear-gradient(135deg,transparent 52%,#edc782 52% 60%,transparent 60% 72%,#edc782 72% 80%,transparent 80%);border-bottom-right-radius:10px}
    h2{font-size:var(--fs-md);margin:0;letter-spacing:.01em}
    header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:10px}
    #close{display:flex;align-items:center;justify-content:center;width:30px;height:30px;padding:0;border-radius:50%;font-size:18px;line-height:1;color:#e0d0f8}
    #close:hover{background:#514635;border-color:#edc782}
    #tabs{display:inline-flex;border:1px solid #82735b;border-radius:999px;overflow:hidden;margin:0 0 12px}
    #tabs button{border:0;border-radius:0;padding:6px 14px;background:#101316;color:#bcb8b0;font-size:var(--fs-sm)}
    #tabs button + button{border-left:1px solid #82735b}
    #tabs button[aria-selected="true"]{background:var(--raise,#302949);color:#fff;font-weight:700}
    #page-url{display:block;margin:0 0 10px;padding:6px 8px;border-radius:5px;background:#101316;color:#a9a4b8;font-size:var(--fs-xs);overflow-wrap:anywhere}
    #modes{display:flex;gap:6px;margin:0 0 12px}
    #pick{flex:1;background:#514635;border-color:#edc782;font-weight:600}
    #page{background:none;border:0;color:#bcb8b0;text-decoration:underline;padding:4px 2px}
    #page:hover{background:none;color:#f4f0e7}
    #target-row{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin:0 0 8px}
    #target{margin:0;font-weight:700;font-size:var(--fs-sm);min-width:0;overflow-wrap:anywhere}
    #clear{flex:none;padding:3px 10px;font-size:var(--fs-xs);border-radius:999px}
    #prior{margin:0 0 12px;padding:10px 12px;border:1px solid #635948;border-radius:8px;background:#101316}
    #prior b{display:block;margin-bottom:6px}#prior ul{margin:0;padding-left:16px;max-height:140px;overflow:auto}
    #prior li{margin:4px 0}#prior .resolved{color:#8f8a80;text-decoration:line-through}
    label{display:block;font-size:var(--fs-xs);color:#bcb8b0;margin-bottom:4px}
    textarea{width:100%;min-height:96px;background:#101316;color:#fff;border:1px solid #82735b;padding:9px;border-radius:6px;resize:vertical}
    #save{width:100%;margin-top:8px;background:#514635;border-color:#edc782;font-weight:700}
    #status,#inbox-status{margin:10px 0 0;font-size:var(--fs-xs);color:#bcb8b0;white-space:pre-wrap}
    #status:empty,#inbox-status:empty{display:none}
    #summary{margin:0 0 10px;font-size:var(--fs-xs);color:#bcb8b0}
    #summary b{color:#f4f0e7;font-size:var(--fs-sm)}
    #scope{display:inline-flex;border:1px solid #82735b;border-radius:999px;overflow:hidden;margin:0 0 12px}
    #scope button{border:0;border-radius:0;padding:6px 12px;background:#101316;color:#bcb8b0;font-size:var(--fs-sm)}
    #scope button + button{border-left:1px solid #82735b}
    #scope button[aria-pressed="true"]{background:var(--raise,#302949);color:#fff;font-weight:700}
    .bucket{border:1px solid #3a3460;border-left:3px solid #e0c468;border-radius:8px;background:#101316;margin:0 0 10px;overflow:hidden}
    .bucket.resolved{border-left-color:#4a4a5e}
    .bucket > summary{display:flex;justify-content:space-between;align-items:baseline;gap:10px;padding:9px 11px;cursor:pointer;list-style:none}
    .bucket > summary::-webkit-details-marker{display:none}
    .bucket[open] > summary{border-bottom:1px solid #2a2740}
    .bucket-label{font-weight:700;line-height:1.3}
    .bucket-meta{color:#bcb8b0;font-size:var(--fs-xs);text-align:right}
    .bucket-body{padding:2px 11px 10px}
    .row{border-bottom:1px solid #2a2740}
    /* Board: each column is as wide as its widest cell (titles included), the note takes the rest.
       The title row and every row share those columns through subgrid. */
    #notes:has(> .row-head){display:grid;grid-template-columns:auto max-content max-content max-content minmax(10em,1fr) fit-content(12em) max-content max-content max-content max-content;column-gap:10px}
    #notes:has(> .row-head) > *{grid-column:1/-1}
    .row:has(> summary){display:grid;grid-template-columns:subgrid}
    .row > summary,.row::details-content{grid-column:1/-1}  /* an open row's body sits in ::details-content */
    .row-head{display:grid;grid-template-columns:subgrid;padding:2px 8px 5px;border-bottom:1px solid #2a2740;color:#bcb8b0;font-size:var(--fs-xs);font-weight:700;letter-spacing:.04em;text-transform:uppercase;white-space:nowrap}
    .row-head > .num{text-align:right}.row-head > .who{text-align:right}
    .row > summary{display:grid;grid-template-columns:subgrid;align-items:center;padding:6px 8px;cursor:pointer;list-style:none;min-width:0}
    .row > summary > *{min-width:0;white-space:nowrap}
    .row > summary > .pill{justify-self:start}
    .row > summary::-webkit-details-marker{display:none}
    .row > summary:hover,.row[open] > summary{background:#1d2026}
    .row > summary::before{content:'▸';color:#edc782;flex:none}
    .row[open] > summary::before{content:'▾'}
    .row > summary .fbid{margin:0}
    .row-text-cell{display:flex;align-items:center;gap:6px}
    .row-text{min-width:0;overflow:hidden;text-overflow:ellipsis}
    .row > summary .note-who{margin:0;justify-self:end;max-width:100%}
    .row > summary .pill.dev{margin:0}
    .row-votes,.row-replies,.row-date{color:#bcb8b0;font-size:var(--fs-xs);text-align:right}
    .row > article{padding:6px 12px 12px 26px;border-top:0}
    .row .note-head,.row .pill.dup{display:none}  /* the summary already shows these */
    .row .reply .note-head{display:flex}  /* a reply's author and time are shown nowhere else */
    /* When the columns no longer fit (phones, narrow windows): the note's words first, then
       everything else on one line under them. In em, so it follows the text size. */
    @container notes-box (max-width:68em){
      #notes:has(> .row-head),.row:has(> summary){display:block}
      .row > summary{display:flex;flex-wrap:wrap;align-items:center;gap:3px 5px;padding:7px 4px}
      .row > summary > .pill{padding:1px 5px;letter-spacing:0;font-size:var(--fs-xs)}
      .row-head{display:none}
      .row > summary::before,.row > summary > .row-gap,.row > summary .pill.dev{display:none}
      .row-text-cell{flex:1 1 100%;order:-1}
      .row-text{white-space:normal!important;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
      .row > summary .note-who{flex:1 1 6em;min-width:6em;max-width:none;font-size:var(--fs-xs)}  /* wraps before the name gets shorter than this */
      .row-votes,.row-replies,.row-date{flex:none}
      .row > article{padding-left:8px}
    }
    article{padding:10px 0;border-top:1px solid #2a2740}article:first-child{border-top:0}
    #kinds{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
    #kinds button{padding:4px 10px;border-radius:999px;border:1px solid #4a4666;background:transparent;color:inherit;font:inherit;font-size:var(--fs-xs);cursor:pointer}
    #kinds button[aria-checked="true"]{background:#d4af37;border-color:#d4af37;color:#16141f;font-weight:700}
    .pill.kind{background:#2a2740;color:#e8e4f4}
    .pill.kind.cat-bug,.pill.kind.cat-feature,.pill.kind.cat-improvement,.pill.kind.cat-kudos{background:transparent;box-shadow:inset 0 0 0 1px currentColor}
    .pill.cat-bug{color:#f0a08f}.pill.cat-feature{color:#8cc4ec}.pill.cat-improvement{color:#cfadf0}.pill.cat-kudos{color:#ecb0d2}
    .note-comment{margin:0 0 6px;white-space:pre-wrap;overflow-wrap:anywhere}
    .note-head{display:flex;justify-content:space-between;align-items:baseline;gap:10px;margin:0 0 4px;font-size:var(--fs-xs);color:#bcb8b0}
    .note-who{min-width:0;margin-right:auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#f4f0e7;font-weight:600}
    .note-who.bare{color:#8f8a80;font-weight:400}
    .note-who.tagged{margin-right:0}
    .note-head .pill.dev{flex:none;margin:0 auto 0 6px}
    .note-head time{flex:none;white-space:nowrap}
    .note-meta{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:0;font-size:var(--fs-xs);color:#bcb8b0}
    .note-meta a{margin-left:auto}
    .pill{padding:1px 7px;border-radius:999px;font-weight:700;font-size:var(--fs-xs);letter-spacing:.03em;text-transform:uppercase}
    .pill.open{background:#2f4a5c;color:#d6e8f2}.pill.resolved{background:#4f7a45;color:#e6f5e0}.pill.backlog{background:#e0c468;color:#191c20}.pill.waiting{background:#a8433a;color:#fbe4e0}.pill.dev{background:#4a3f7a;color:#e2dcf7}
    .fbid{font-weight:700;font-size:var(--fs-xs);color:#bcb8b0;letter-spacing:.03em;margin-right:6px}
    .note-url{display:block;margin:6px 0 8px;color:#8f8a80;font-size:var(--fs-xs);overflow-wrap:anywhere}
    .note-actions{display:flex;gap:10px;align-items:center}
    .note-actions button{background:none;border:0;padding:0;color:#65d5ca;text-decoration:underline;font-size:var(--fs-xs)}
    .note-actions button:hover{background:none;color:#f4f0e7}
    .note-resolution,.note-history{margin:4px 0 0;font-size:var(--fs-xs);color:#bcb8b0;overflow-wrap:anywhere}.note-history{color:#8f8a80}
    .close-form{display:grid;gap:6px;margin:8px 0 0}.close-form textarea{min-height:56px}
    .close-form input{background:#101316;color:#fff;border:1px solid #82735b;padding:7px 9px;border-radius:6px;font:inherit}
    .close-form div{display:flex;gap:8px}
    .close-form select{background:#101316;color:#fff;border:1px solid #82735b;padding:7px 9px;border-radius:6px;font:inherit}
    #filters{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 8px}
    #find{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 8px}
    #find input,#find select{min-width:90px;background:#101316;color:#fff;border:1px solid #82735b;padding:6px 8px;border-radius:6px;font:inherit}
    #find input{flex:2}#find select{flex:1}
    .note-vote{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
    .plus{padding:3px 9px;border-radius:999px;border:1px solid #82735b;color:#f4f0e7;font-size:var(--fs-xs);font-weight:700}
    .plus[aria-pressed="true"]{background:var(--raise,#302949);border-color:transparent;color:#fff}
    .plus:disabled{opacity:.6;cursor:default}
    #filters select,#filters input{flex:1;background:#101316;color:#fff;border:1px solid #82735b;padding:6px 8px;border-radius:6px;font:inherit}
    #load-more{width:100%;margin:4px 0 0;background:#101316}
    #inbox-foot{display:flex;justify-content:space-between;gap:10px;margin-top:12px;padding-top:10px;border-top:1px solid #2a2740}
    #inbox-foot button{background:none;border:0;padding:0;color:#65d5ca;text-decoration:underline;font-size:var(--fs-xs)}
    #inbox-foot button:hover{background:none;color:#f4f0e7}
    [hidden]{display:none!important}
    #hint{display:grid;justify-items:start;gap:8px;background:#191c20;padding:12px;max-width:min(320px,calc(100vw - 24px));border:1px solid #edc782;border-radius:8px;order:0}
    #cancel{min-height:40px;justify-self:end}
    @media(max-height:520px){#panel{max-height:calc(100dvh - 16px);width:460px}textarea{min-height:64px}}
    @media(max-width:600px){
      #panel,#panel.placed{position:fixed!important;left:0!important;right:0!important;top:auto!important;bottom:0!important;width:auto!important;min-width:0;max-width:none;min-height:0;max-height:85dvh!important;resize:none;border-radius:14px 14px 0 0;padding:12px 14px calc(14px + env(safe-area-inset-bottom));overscroll-behavior:contain}
      header{cursor:default;touch-action:auto;margin-bottom:6px}h2::before{display:none}
      #find input{flex:1 1 100%}
      #close{width:40px;height:40px}
      #tabs{margin-bottom:8px}#tabs button,#scope button{padding:9px 16px}
      #page-url{display:none}
      #modes{margin-bottom:8px}#pick,#page{min-height:44px}
      #kinds{margin:4px 0}#kinds button{padding:8px 12px;font-size:var(--fs-sm)}
      textarea,select,.close-form input{font-size:var(--fs-md)}
      textarea{min-height:72px}
      #save{min-height:46px}
      #prior ul{max-height:80px}
      #launcher{padding:6px 8px 6px 10px;font-size:var(--fs-xs)}
    }
    @media(min-width:641px) and (max-width:1000px) and (pointer:coarse){
      #launcher:not(.sent){width:44px;height:44px;padding:0;justify-content:center;font-size:19px}
      #launcher:not(.sent) #launcher-label{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);}
      #launcher:not(.sent) #launcher-count{position:absolute;right:0;top:0;min-width:15px;font-size:var(--fs-xs);padding:0 3px}
    }
    /* Phone: a compact pill in the bottom-right corner, clear of the columns at the right edge, and out of the way while the page scrolls. */
    @media(max-width:640px){
      #launcher{top:auto;bottom:calc(10px + env(safe-area-inset-bottom,0px));right:10px;transform:none;min-height:44px;padding:0 14px;border-right:1px solid var(--line,rgba(140,125,200,.2));border-radius:22px;box-shadow:0 4px 14px #0009;transition:opacity .2s}
      #launcher.scrolling:not(:focus-visible){opacity:0;pointer-events:none}
    }
    /* Phones, upright or sideways: a slim icon tab on the right edge, narrow enough to stay in the page's
       gutter and panel padding, off the data. The hidden label still names it. */
    @media(max-width:700px), (orientation:landscape) and (max-height:500px) and (pointer:coarse){
      #launcher:not(.sent){top:auto;bottom:calc(10px + env(safe-area-inset-bottom,0px));right:0;transform:none;width:26px;height:44px;min-height:44px;padding:0;justify-content:center;font-size:var(--fs-md);border-right:0;border-radius:10px 0 0 10px}
      #launcher.sent{top:auto;bottom:calc(10px + env(safe-area-inset-bottom,0px));right:0;transform:none;min-height:44px;border-right:0;border-radius:10px 0 0 10px}
      #launcher:not(.sent)::before{content:"";position:absolute;inset:0 0 0 -12px}
      #launcher:not(.sent) #launcher-label{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
      #launcher:not(.sent) #launcher-count{position:absolute;right:0;top:-8px;min-width:15px;padding:0 3px}
    }
    @media(prefers-reduced-motion:reduce){#launcher{transition:none}}
    #inbox-foot a{font-size:var(--fs-xs)}
    .pill.new{background:#8ad08a;color:#102010}
    .bucket-meta .pill.new{margin-right:6px}
    .note-actions{flex-wrap:wrap}
    .note-replies{margin:8px 0 0;padding:2px 0 0 10px;border-left:2px solid #3a3460}
    .reply{padding:6px 0}.reply + .reply{border-top:1px solid #2a2740}
    .reply .note-comment{margin:0 0 4px}
    .reply-hidden .note-comment{opacity:.55;font-style:italic}
    .reply-hidden .pill{margin-left:6px;text-transform:none}
    .reply-form{display:grid;gap:6px;margin:8px 0 0}.reply-form textarea{min-height:56px}.reply-form button{justify-self:start}
    .reply-error{margin:0;font-size:var(--fs-xs);color:#f0a8a0}.reply-error:empty{display:none}
    #launcher-unread{position:absolute;left:-7px;top:-9px;min-width:18px;padding:1px 5px;border-radius:999px;background:#d9534f;color:#fff;font-size:var(--fs-xs);font-weight:700;text-align:center;box-shadow:0 1px 4px #0008}
  `;
  // Panel only: where the host sits on the page, and its shrunken forms.
  const PANEL_STYLE = `
    :host{font:var(--fs-sm)/1.45 system-ui;color:#f4f0e7;position:fixed;bottom:16px;right:48px;z-index:2147483646;display:flex;flex-direction:column;align-items:flex-end;gap:10px}
    @media(max-height:520px){:host{bottom:8px;right:44px}}
    @media(max-width:600px){:host{left:0;right:0;bottom:0;padding:0 12px calc(12px + env(safe-area-inset-bottom));align-items:flex-end}}
  `;
  root.innerHTML = `<style>${STYLE}${PANEL_STYLE}</style>
  <div id="hint" hidden><span id="pick-instructions">Click or tap to select an element, or drag to select an area. Press Escape to cancel.</span><button id="cancel" type="button" aria-describedby="pick-instructions">Cancel</button></div>
  <section id="panel" role="dialog" aria-label="Feedback" hidden>
    <header><h2>Feedback</h2><button id="close" type="button" aria-label="Close feedback" title="Close">✕</button></header>
    <div id="tabs" role="tablist"><button id="tab-inbox" type="button" role="tab" aria-selected="true" aria-controls="view-inbox">Inbox</button><button id="tab-compose" type="button" role="tab" aria-selected="false" aria-controls="view-compose">New note</button></div>
    <div id="view-compose" role="tabpanel" hidden>
      <small id="page-url"></small>
      <div id="modes"><button id="pick" type="button">Pick on page</button><button id="page" type="button">Whole page</button></div>
      <div id="target-row"><p id="target">Whole page</p><button id="clear" type="button" hidden>Clear</button></div>
      <div id="prior" hidden></div>
      <div id="kinds" role="radiogroup" aria-label="Type"><button type="button" role="radio" aria-checked="false" data-kind="bug">Bug</button><button type="button" role="radio" aria-checked="false" data-kind="feature">Feature request</button><button type="button" role="radio" aria-checked="false" data-kind="improvement">Improvement idea</button><button type="button" role="radio" aria-checked="false" data-kind="kudos">Kudos</button></div>
      <label for="comment">What should change?</label>
      <textarea id="comment" maxlength="4000" placeholder="Describe the issue or suggestion…"></textarea>
      <button id="save" type="button">Send</button>
      <p id="status" role="status"></p>
    </div>
    <div id="view-inbox" role="tabpanel">${inboxHtml(false)}</div>
  </section>
  <div id="grip" role="separator" aria-orientation="vertical" aria-label="Drag to widen the panel to the left" title="Drag to resize" hidden></div>
  <button id="launcher" type="button"><span aria-hidden="true">✎</span> <span id="launcher-label">Feedback</span><span id="launcher-count" aria-hidden="true" hidden></span><span id="launcher-unread" aria-hidden="true" hidden></span></button>`;
  const $ = id => root.getElementById(id);
  const ORIGIN = location.origin;
  const viewportNow = () => ({width: innerWidth, height: innerHeight, scale: devicePixelRatio, ...(navigator.maxTouchPoints > 0 ? {touch: true} : {})});
  let target = {kind: 'page',viewport:viewportNow()},pageCache = [], writeEnv = '', envs = [], admin = false, me = '', view = 'inbox', picking = false, start, previousFocus, oldTouchAction;
  const mark = document.createElement('div');
  Object.assign(mark.style, {position:'fixed',pointerEvents:'none',zIndex:'2147483645',border:'2px solid #f6c66d',background:'#f6c66d22',display:'none'});
  document.body.append(mark);
  function rect(box) { Object.assign(mark.style,{display:'block',left:box.x+'px',top:box.y+'px',width:box.width+'px',height:box.height+'px'}); }
  const say = (text, which) => which === 'inbox' ? inbox.say(text) : $('status').textContent = text;
  function showView(which) {
    view = which;
    $('view-compose').hidden = which !== 'compose';
    $('view-inbox').hidden = which !== 'inbox';
    $('tab-compose').setAttribute('aria-selected', String(which === 'compose'));
    $('tab-inbox').setAttribute('aria-selected', String(which === 'inbox'));
    if (which === 'compose') { $('page-url').textContent = pageUrl(); renderPrior(); }
    else inbox.load(true);
    keepOnScreen();
  }
  function openPanel() {
    if ($('panel').hidden) previousFocus = document.activeElement;
    $('panel').hidden = false;
    placePanel();
    showView(view);
    $('close').focus();
  }
  // The panel starts bottom-right above the launcher, then is pinned to the viewport so it can be
  // dragged by its header and resized from its corner; it keeps its place between openings.
  function placePanel() {
    const panel = $('panel');
    if (!panel.classList.contains('placed')) {
      const r = panel.getBoundingClientRect();
      Object.assign(panel.style, {left: r.left + 'px', top: r.top + 'px', width: r.width + 'px'});
      panel.classList.add('placed');
    }
    keepOnScreen();
  }
  function keepOnScreen() {
    const panel = $('panel');
    if (panel.hidden || !panel.classList.contains('placed')) return;
    const r = panel.getBoundingClientRect();
    panel.style.left = Math.max(8, Math.min(r.left, innerWidth - r.width - 8)) + 'px';
    panel.style.top = Math.max(8, Math.min(r.top, innerHeight - r.height - 8)) + 'px';
    syncGrip();
  }
  // A grip on the panel's left edge: widening toward the left is where the room is, and the
  // native corner handle only reaches right and down.
  function syncGrip() {
    const grip = $('grip'), panel = $('panel');
    grip.hidden = panel.hidden || !panel.classList.contains('placed');
    if (grip.hidden) return;
    const r = panel.getBoundingClientRect();
    Object.assign(grip.style, {left: (r.left - 6) + 'px', top: (r.top + 14) + 'px', height: Math.max(0, r.height - 28) + 'px'});
  }
  $('grip').addEventListener('pointerdown', e => {
    const panel = $('panel'), grip = $('grip'), right = panel.getBoundingClientRect().right;
    grip.classList.add('dragging'); grip.setPointerCapture(e.pointerId);
    const move = ev => {
      const width = Math.max(300, Math.min(right - Math.max(8, ev.clientX), innerWidth - 16));
      panel.style.width = width + 'px'; panel.style.left = (right - width) + 'px'; syncGrip();
    };
    const done = () => { grip.classList.remove('dragging'); grip.removeEventListener('pointermove', move); grip.removeEventListener('pointerup', done); grip.removeEventListener('pointercancel', done); };
    grip.addEventListener('pointermove', move); grip.addEventListener('pointerup', done); grip.addEventListener('pointercancel', done);
    e.preventDefault();
  });
  addEventListener('resize', keepOnScreen);
  // A view that fills in later (the inbox loads its notes) makes the panel taller; keep its bottom in view.
  new ResizeObserver(keepOnScreen).observe($('panel'));
  $('panel').querySelector('header').addEventListener('pointerdown', e => {
    if (e.button || e.target.closest('button') || matchMedia('(max-width:600px)').matches) return;
    const head = e.currentTarget, panel = $('panel'), r = panel.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    const move = ev => {
      panel.style.left = Math.max(8 - r.width + 80, Math.min(ev.clientX - dx, innerWidth - 80)) + 'px';
      panel.style.top = Math.max(0, Math.min(ev.clientY - dy, innerHeight - 40)) + 'px';
      syncGrip();
    };
    head.classList.add('dragging');
    const done = () => { head.classList.remove('dragging'); removeEventListener('pointermove', move); removeEventListener('pointerup', done); removeEventListener('pointercancel', done); };
    addEventListener('pointermove', move); addEventListener('pointerup', done); addEventListener('pointercancel', done);
    e.preventDefault();
  });
  function closePanel() { $('panel').hidden = true; syncGrip(); previousFocus?.focus(); }
  function pageUrl() { const url=new URL(location.href); url.searchParams.delete('feedback'); url.searchParams.delete('test'); return url.href; }
  function currentPath() { const url=new URL(pageUrl()); return url.pathname+url.search+url.hash; }
  function composer() { say(''); showView('compose'); }
  // Clear shows whenever there is something to take back: a pinned element or region, or text typed.
  function syncClear() { $('clear').hidden = target.kind === 'page' && !$('comment').value; }
  const KINDS = {bug: 'Bug', feature: 'Feature request', improvement: 'Improvement idea', kudos: 'Kudos'};
  let kind = '';
  function setKind(value) {
    kind = value;
    for (const b of $('kinds').children) b.setAttribute('aria-checked', String(b.dataset.kind === value));
  }
  function resetNote() {
    setKind('');
    target = {kind: 'page', viewport: viewportNow()};
    $('target').textContent = 'Whole page'; $('comment').value = ''; say(''); syncClear(); $('comment').focus();
  }
  // Notes already recorded for the same page and the same pick, so a reviewer
  // sees the history where they are about to write instead of repeating it.
  function sameTarget(note) {
    if (target.kind==='page') return note.target?.kind==='page';
    return note.target?.kind!=='page' && note.target?.selector===target.selector;
  }
  function renderPrior() {
    const box=$('prior'), matches=pageCache.filter(sameTarget);
    box.replaceChildren();
    if(!matches.length){box.hidden=true;return;}
    const open=matches.filter(note=>stateOf(note)==='open').length, title=document.createElement('b'), list=document.createElement('ul');
    title.textContent=`${matches.length} earlier note${matches.length===1?'':'s'} here`+(open?` · ${open} open`:' · all resolved');
    for(const note of matches.slice(0,8)) {
      const li=document.createElement('li');
      li.textContent=`${note.resolved?'[resolved] ':note.backlog?'[backlog] ':''}${note.category?`[${KINDS[note.category]||note.category}] `:''}${note.comment.replace(/\s+/g,' ').slice(0,240)}`;
      if(note.resolved) li.className='resolved';
      list.append(li);
    }
    box.append(title,list);box.hidden=false;
  }
  function stop() {
    picking=false;
    document.documentElement.style.touchAction=oldTouchAction;
    start=null;
    mark.style.display='none';
    $('hint').hidden=true;
    $('launcher').hidden=false;
    $('panel').hidden=false;
    keepOnScreen();
    $('pick').focus();
  }
  function selector(el) {
    const parts=[];
    for(let node=el;node && node!==document.body;node=node.parentElement) {
      if(node.id) {parts.unshift('#'+CSS.escape(node.id)); break;}
      parts.unshift(node.localName+`:nth-of-type(${Array.from(node.parentElement.children).filter(n=>n.localName===node.localName).indexOf(node)+1})`);
    }
    return parts.join(' > ');
  }
  function point(event) {return {x:event.clientX,y:event.clientY};}
  function box(a,b) {return {x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x),height:Math.abs(a.y-b.y)};}
  document.addEventListener('pointerdown', e => {
    suppressClick=picking;
    if(!picking || e.composedPath().includes(host)) return;
    e.preventDefault();e.stopImmediatePropagation();start=point(e);
  },true);
  document.addEventListener('pointermove',e=>{
    if(!picking || e.composedPath().includes(host)) return;
    e.preventDefault();
    if(start) rect(box(start,point(e)));
    else if(e.target instanceof Element) rect(e.target.getBoundingClientRect());
  },{capture:true,passive:false});
  document.addEventListener('pointerup',e=>{
    if(!picking || !start) return;
    if(e.composedPath().includes(host)){start=null;mark.style.display='none';return;}
    e.preventDefault();e.stopImmediatePropagation();
    const area=box(start,point(e)), el=document.elementFromPoint(start.x,start.y);
    if(!el) return;
    target={kind:area.width>12 || area.height>12?'region':'element',selector:selector(el),text:(el.innerText || el.getAttribute('aria-label') || '').slice(0,1000),
      viewport:viewportNow(),scroll:{x:scrollX,y:scrollY},
      rect:area.width>12 || area.height>12?area:Object.fromEntries(['x','y','width','height'].map(k=>[k,el.getBoundingClientRect()[k]]))};
    stop();composer();$('target').textContent=`Pinned: ${target.text.slice(0,100) || el.localName}`; syncClear(); $('comment').focus();
  },true);
  document.addEventListener('pointercancel',()=>{if(picking){start=null;mark.style.display='none';}},true);
  // Consume the synthetic click following selection, including links and buttons.
  let suppressClick=false;
  document.addEventListener('click',e=>{if(suppressClick && !e.composedPath().includes(host)){e.preventDefault();e.stopImmediatePropagation();suppressClick=false;}},true);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){if(picking)stop();else if(!$('panel').hidden)closePanel();}});
  let signedOut=false;
  // Back to this page after Steam; the hash stays behind (the server takes a path and query only).
  const signIn = () => location.assign('/auth/login?next='+encodeURIComponent(location.pathname+location.search));
  async function api(body, params) {
    const query=body?'':'?'+new URLSearchParams(params||{}).toString();
    const response=await fetch('/auth/feedback'+query,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
    if(response.status===401) signedOut=true;
    if(response.status===429) throw new Error(TEXT.tooMany);
    if(!response.ok){
      let message='';try{message=(await response.json()).message||'';}catch{}
      throw new Error(response.status===401?'Sign in through Steam to use feedback.':message||`Could not ${body?'save':'load'} feedback. Please retry.`);
    }
    const data=await response.json();
    if(data.me) me=data.me;
    if(data.env){writeEnv=data.env;admin=!!data.admin;if(String(data.envs)!==String(envs)){envs=data.envs||[data.env];syncEnvs();}}
    return data;
  }
  const ENV_NAMES = {gamma:'Gamma',prod:'Prod'};
  // The environment picker appears only when this inbox can read more than its own notes.
  const inboxes = [];
  const syncEnvs = () => { for (const box of inboxes) box.syncEnvSelect(); };
  const stateOf = note => note.resolved?'resolved':note.backlog?'backlog':'open';
  const fbId = note => Number.isInteger(note.seq)?'FB-'+note.seq:'';
  const indent = (text, pad) => String(text ?? '').split('\n').map(line => pad + line).join('\n');
  // Plain-text copy of one note. `thread` is its replies (oldest first), 'failed' when they would not load, or empty.
  const report = (note, thread = []) => {
    const parts = [`Feedback ${fbId(note)||note.id}${note.env&&envs.length>1?' ('+(ENV_NAMES[note.env]||note.env)+')':''}\n${note.category?(KINDS[note.category]||note.category)+' · ':''}${{resolved:'Resolved',backlog:'Backlog',open:'Open'}[stateOf(note)]} · ${new Date(note.created*1000).toISOString()}\n${note.url || ORIGIN + note.path}\n${JSON.stringify(note.target,null,2)}`,
      `Report:\n${indent(note.comment, '  ')}`];
    if (thread === 'failed') parts.push("Replies: couldn't load");
    else {
      const shownReplies = [...thread].filter(reply => !reply.hidden).sort((a, b) => a.created - b.created);
      if (shownReplies.length) parts.push('Replies:\n' + shownReplies.map(reply =>
        `  ${new Date(reply.created*1000).toISOString()} · ${author(reply)}${reply.author_admin?' (admin)':''}\n${indent(reply.comment, '    ')}`).join('\n'));
    }
    if (note.resolved) {
      const lines = [`  Outcome: ${OUTCOMES[note.outcome]||'Resolved'}`,
        note.resolved_by && `  Resolved by: ${author(note, 'resolved_by')}`,
        note.close_note && `  Close note: ${String(note.close_note).replace(/\n/g, '\n    ')}`,
        note.resolved_in && `  Commit: ${note.resolved_in}`,
        note.duplicate_of && `  Duplicate of: ${note.duplicate_of}`].filter(Boolean);
      parts.push('Resolution:\n' + lines.join('\n'));
    }
    return parts.join('\n\n');
  };
  function updateCount() {
    const open=pageCache.filter(note=>stateOf(note)==='open').length;
    $('launcher-count').textContent=open?String(open):'';
    $('launcher-count').hidden=!open;
    $('launcher').title=open?`${open} open note${open===1?'':'s'} on this page`:'Send feedback on this page';
  }
  // One bucket per whole-page note set and per pinned element or region, so the
  // inbox reads as categories instead of a single stream.
  function bucketOf(note) {
    if(note.source==='mod')return {key:'mod',kind:'in-game',label:'In-game feedback'};
    const page=note.target?.kind==='page', selector=note.target?.selector||'';
    return {key:(page?'page:':'element:')+note.path+(page?'':':'+selector),
            kind:page?'whole page':note.target?.kind==='region'?'region':'element',
            label:page?'Whole page':(note.target?.text||'').replace(/\s+/g,' ').trim().slice(0,110)||selector||'Unknown element'};
  }
  const when = ts => new Date(ts*1000).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'});
  // A name the lookup gave once stays for the session, so a later response where Steam could not be
  // asked does not turn the same person back into an ID fragment.
  const names = new Map();
  const nameOf = (note, field = 'author') => {
    const id = String(note[field]), name = note[field + '_name'];
    if (name) names.set(id, name);
    return names.get(id) || '';
  };
  // A name that links to the author's profile when they have a published one; else plain text.
  const setWho = (el, note) => {
    el.textContent = '';
    const page = note.author_page;
    if (typeof page === 'string' && /^\/u\/[^\/\?#]+$/.test(page)) {
      const link = document.createElement('a');
      link.href = page; link.textContent = author(note); link.className = 'note-who-link';
      el.append(link);
    } else el.textContent = author(note);
  };
  const author = (note, field = 'author') => nameOf(note, field) || 'Steam …' + String(note[field]).slice(-4);
  const OUTCOMES = {done:'Done',declined:'Declined',duplicate:'Duplicate'};
  const editDrafts = new Map();
  const pendingVotes = new Set();
  const voteTotal = note => (note.plus_count || 0) + (note.plus_count === 1 ? ' vote' : ' votes');
  const replyLabel = note => note.reply_count ? (note.reply_count === 1 ? TEXT.oneReply : TEXT.manyReplies(note.reply_count)) : TEXT.reply;
  const isHere = note => !note.env || note.env === writeEnv;
  // Unread: notes and replies you have not read, asked for at most every five minutes per tab session.
  // Filled into the site bar's Feedback link and the launcher's own badge; a 401 means signed out, so nothing shows.
  const UNREAD_KEY = 'smst-feedback-unread', UNREAD_MS = 5 * 60 * 1000;
  let unreadCount = 0;
  function showUnread() {
    const n = unreadCount;
    for (const el of document.querySelectorAll('.fb-unread')) { el.textContent = n ? String(n) : ''; el.hidden = !n; el.title = n ? `${n} ${TEXT.isNew}` : ''; }
    $('launcher-unread').textContent = n ? String(n) : '';
    $('launcher-unread').hidden = !n;
  }
  function unreadChanged(delta) {
    unreadCount = Math.max(0, unreadCount + delta);
    try { sessionStorage.removeItem(UNREAD_KEY); } catch {}
    showUnread();
  }
  let unreadReady = Promise.resolve();  // settles when the count is known (the board waits for it to pick its first view)
  // A read that returns the notes also returns the true count: it replaces the cached one, in both badges.
  function setUnread(n) {
    unreadCount = Math.max(0, Number(n) || 0);
    try { sessionStorage.setItem(UNREAD_KEY, JSON.stringify({count: unreadCount, at: Date.now()})); } catch {}
    showUnread();
  }
  async function refreshUnread() {
    let cached = null;
    try { cached = JSON.parse(sessionStorage.getItem(UNREAD_KEY)); } catch {}
    if (cached && Date.now() - cached.at < UNREAD_MS) { unreadCount = cached.count || 0; showUnread(); return; }
    try {
      unreadCount = Number((await api(null, {unread: '1'})).unread) || 0;
      try { sessionStorage.setItem(UNREAD_KEY, JSON.stringify({count: unreadCount, at: Date.now()})); } catch {}
    } catch { unreadCount = 0; }
    showUnread();
  }
  // One inbox per place it is shown: the panel, and the board page. Each owns its list, filters and open threads.
  function makeInbox(root, board) {
  const $ = id => root.getElementById(id);
  let notes = [], scope = 'site', status = 'open', filterKind = '', filterSource = '', envFilter = '', nextCursor = null;
  const say = text => { $('inbox-status').textContent = text; };
  // The environment picker appears only when this inbox can read more than its own notes.
  function syncEnvSelect() {
    const select=$('filter-env');
    select.replaceChildren(...envs.map(e=>new Option(ENV_NAMES[e]||e,e)),...(envs.length>1?[new Option('Both','both')]:[]));
    select.hidden=envs.length<2;
    select.value=envFilter||writeEnv;
  }
  // Replies already fetched, which notes have theirs open, and what was typed but not sent.
  const replyCache = new Map(), openThreads = new Set(), replyDrafts = new Map(), threadLoads = new Map();
  // A note that has replies shows them without a click; closedThreads holds the ones shut by hand.
  const closedThreads = new Set();
  const threadOpen = note => note.reply_count ? !closedThreads.has(note.id) : openThreads.has(note.id);
  // Replies are fetched when their note first comes on screen (its row opened, or scrolled to), not for the whole list.
  const threadWatch = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
    for (const {isIntersecting, target} of entries) {
      // Inside a closed row the browser still reports it as on screen; checkVisibility knows better.
      if (!isIntersecting || !target._show || target.checkVisibility?.() === false) continue;
      threadWatch.unobserve(target);
      const show = target._show; target._show = null; show();
    }
  }, {rootMargin: '800px 0px'});  // a little ahead of the scroll, so a thread is there when it is reached
  const matchesStatus = note => status==='all'||(status==='waiting'?stateOf(note)==='open'&&!!note.waiting:stateOf(note)===status);
  const matchesFilter = note => matchesStatus(note)&&(!filterKind||note.category===filterKind)&&(!filterSource||(note.source||'website')===filterSource);
  const lastActive = note => Math.max(note.activity || 0, note.created || 0);
  // A name tag after the author for the owner's notes and replies, when the server marks them author_admin.
  function nameTag(item, who) {
    if (!item.author_admin) return null;
    const tag = document.createElement('span');tag.className = 'pill dev';tag.textContent = TEXT.dev;
    who.classList.add('tagged');
    return tag;
  }
  function buckets(list) {
    if (sort === 'activity') {
      return [...list].sort((a,b)=>lastActive(b)-lastActive(a)||b.created-a.created||a.id.localeCompare(b.id))
        .map(note=>({...bucketOf(note),key:'activity:'+note.id,notes:[note],open:Number(stateOf(note)==='open')}));
    }
    if (sort === 'votes') {
      return [...list].sort((a,b)=>(b.plus_count||0)-(a.plus_count||0)||b.created-a.created||a.id.localeCompare(b.id))
        .map(note=>({...bucketOf(note),key:'vote:'+note.id,notes:[note],open:Number(stateOf(note)==='open')}));
    }
    const map=new Map();
    for(const note of list) {
      const bucket=bucketOf(note);
      if(!map.has(bucket.key)) map.set(bucket.key,{...bucket,notes:[]});
      map.get(bucket.key).notes.push(note);
    }
    const out=[...map.values()];
    for(const bucket of out) {
      bucket.notes.sort((a,b)=>b.created-a.created);
      bucket.open=bucket.notes.filter(note=>stateOf(note)==='open').length;
    }
    return out.sort((a,b)=>b.notes[0].created-a.notes[0].created);
  }
  // Edits and votes can finish out of order, so those callers merge only the fields they change.
  function replaceNote(updated, fields) {
    const swap=list=>list.map(item=>item.id===updated.id?(fields?{...item,...fields}:updated):item);
    notes=swap(notes);
    pageCache=swap(pageCache);
  }
  function focusNoteAction(note, action) {
    $('notes').querySelector(`article[data-id="${CSS.escape(note.id)}"] ${action}`)?.focus();
  }
  // "Phone 402×754" from the saved viewport; nothing when the note has none.
  function deviceLabel(vp) {
    const w = Math.round(Number(vp?.width)), h = Math.round(Number(vp?.height));
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return '';
    return (w < 600 ? 'Phone' : w < 1024 ? 'Tablet' : 'Desktop') + ' ' + w + '×' + h;
  }
  function noteArticle(note) {
    const article=document.createElement('article');article.dataset.id=note.id;
    const comment=document.createElement('p'),meta=document.createElement('p'),
      pill=document.createElement('span'),time=document.createElement('time'),who=document.createElement('span'),head=document.createElement('p'),
      place=document.createElement('a'),actions=document.createElement('div'),resolve=document.createElement('button'),
      url=document.createElement('small');
    comment.className='note-comment';comment.textContent=note.comment;
    pill.className='pill '+stateOf(note);pill.textContent=note.resolved?(OUTCOMES[note.outcome]||'Resolved'):note.backlog?'Backlog':'Open';
    time.textContent=when(note.created);
    setWho(who,note);who.className='note-who'+(nameOf(note)?'':' bare');if(/^\d+$/.test(String(note.author)))who.title=String(note.author);
    head.className='note-head';
    // +1: one per person, tapped again to take back. The count is everyone who has agreed.
    // A note from another environment is shown read-only: its +1 and actions belong there.
    const here=!note.env||note.env===writeEnv;
    const plus=document.createElement('button'),mine=!!note.plus_mine,vote=document.createElement('span'),count=document.createElement('span');
    plus.type='button';plus.className='plus';plus.setAttribute('aria-pressed',String(mine));
    plus.textContent=mine?'✓ +1':'+1';
    plus.setAttribute('aria-label','Upvote');
    count.className='vote-count';count.id='votes-'+note.id;count.textContent=voteTotal(note);
    plus.setAttribute('aria-describedby',count.id);
    plus.title=!here?'Only on '+(ENV_NAMES[note.env]||note.env):mine?'Take back your +1':'Add your +1';
    plus.disabled=!here||pendingVotes.has(note.id);
    plus.onclick=async()=>{
      pendingVotes.add(note.id);
      plus.disabled=true;
      try {
        const {note:updated}=await api({action:'plus',id:note.id,env:note.env,on:!mine});
        pendingVotes.delete(note.id);
        replaceNote(updated,{plus_count:updated.plus_count,plus_mine:updated.plus_mine});renderInbox();
        if(!root.activeElement?.closest('.note-editor')) focusNoteAction(updated,'.plus');
      } catch(e){ pendingVotes.delete(note.id);renderInbox();say(e.message,'inbox'); }
    };
    vote.className='note-vote';vote.append(plus,count);
    if(fbId(note)){const id=document.createElement('span');id.className='fbid';id.textContent=fbId(note);head.append(id);}
    {const dev=nameTag(note,who);head.append(who,...(dev?[dev]:[]),time);}
    const openUrl=new URL(note.path,ORIGIN);openUrl.searchParams.set('feedback',note.id);
    if(openUrl.origin===new URL(ORIGIN).origin)place.href=openUrl.href;place.textContent='Open location';
    meta.className='note-meta';
    if(note.unread){const fresh=document.createElement('span');fresh.className='pill new dup';fresh.textContent=TEXT.isNew;meta.append(fresh);}
    pill.classList.add('dup');meta.append(pill);
    if(note.waiting&&stateOf(note)==='open'){const tag=document.createElement('span');tag.className='pill waiting dup';tag.textContent=TEXT.needsInfo;meta.append(tag);}
    if(note.env&&envs.length>1&&envFilter==='both'){const tag=document.createElement('span');tag.className='pill kind';tag.textContent=ENV_NAMES[note.env]||note.env;meta.append(tag);}
    if(note.category){const tag=document.createElement('span');tag.className='pill kind dup cat-'+note.category;tag.textContent=KINDS[note.category]||note.category;meta.append(tag);}
    meta.append(vote);
    if(note.source==='mod'){
      const tag=document.createElement('span');tag.className='pill kind';tag.textContent='Mod '+note.mod_version;
      meta.append(tag);
    }else meta.append(place);
    if(admin){const label=deviceLabel(note.target?.viewport);if(label){const tag=document.createElement('span');tag.className='pill kind';tag.textContent=label;meta.append(tag);}}
    url.className='note-url';url.textContent=note.url || ORIGIN + note.path;
    if(note.source==='mod'){
      const fight=note.target?.fight;
      url.textContent=fight?[fight.encounter,fight.turn?'Turn '+fight.turn:'',fight.lastCard?'Last card: '+fight.lastCard:''].filter(Boolean).join(' · '):'';
      url.hidden=!fight;
    }
    resolve.textContent=note.resolved?'Reopen':'Resolve';
    const send=async(fields,button)=>{
      button.disabled=true;
      try {
        const {note:updated}=await api({action:'resolve',id:note.id,env:note.env,...fields});
        replaceNote(updated);notes=notes.filter(matchesFilter);
        renderInbox();renderPrior();updateCount();
      } catch(e){ say(e.message,'inbox'); button.disabled=false; }
    };
    // Resolving asks for an optional close note and commit; reopening is one click, and the
    // resolution it undoes stays in the note's history.
    resolve.onclick=()=>{
      if(note.resolved) return send({resolved:false},resolve);
      const form=document.createElement('div'),outcome=document.createElement('select'),text=document.createElement('textarea'),
        commit=document.createElement('input'),twin=document.createElement('input'),
        row=document.createElement('div'),done=document.createElement('button'),cancel=document.createElement('button');
      form.className='close-form';
      for(const [value,label] of Object.entries(OUTCOMES)){const o=document.createElement('option');o.value=value;o.textContent=label;outcome.append(o);}
      outcome.setAttribute('aria-label','Outcome');
      text.maxLength=2000;text.setAttribute('aria-label','Close note');
      commit.maxLength=120;commit.placeholder='Commit URL';commit.setAttribute('aria-label','Commit URL');
      twin.maxLength=60;twin.placeholder='Duplicate of (note id)';twin.setAttribute('aria-label','Duplicate of');
      const fit=()=>{
        // Kudos has nothing to change: Done closes it with no note or commit.
        const kudos=note.category==='kudos';
        text.placeholder=outcome.value==='declined'?'Why not (required)':outcome.value==='done'&&!kudos?'What changed (required)':'Close note (optional)';
        commit.hidden=outcome.value!=='done'||kudos;twin.hidden=outcome.value!=='duplicate';
      };
      outcome.onchange=fit;fit();
      done.type=cancel.type='button';done.textContent='Mark resolved';cancel.textContent='Cancel';
      done.onclick=()=>send({resolved:true,outcome:outcome.value,close_note:text.value,resolved_in:commit.value,duplicate_of:twin.value.trim()},done);
      cancel.onclick=()=>{form.remove();resolve.hidden=false;};
      row.append(done,cancel);form.append(outcome,text,commit,twin,row);
      resolve.hidden=true;actions.after(form);text.focus();
    };
    // Backlog: still open, but we will take it on later. An optional reason; one click takes it back out.
    const later=document.createElement('button');
    later.textContent=note.backlog?'Move to open':'Backlog';later.hidden=!!note.resolved||!here||!admin;
    resolve.hidden=!here||!admin;
    later.title=note.backlog?'Take it out of the backlog':'We will take this on, but not now';
    const sendLater=async(on,reason,button)=>{
      button.disabled=true;
      try {
        const {note:updated}=await api({action:'backlog',id:note.id,env:note.env,on,reason});
        replaceNote(updated);notes=notes.filter(matchesFilter);
        renderInbox();renderPrior();updateCount();
      } catch(e){ say(e.message,'inbox'); button.disabled=false; }
    };
    later.onclick=()=>{
      if(note.backlog) return sendLater(false,'',later);
      const form=document.createElement('div'),why=document.createElement('input'),row=document.createElement('div'),
        go=document.createElement('button'),back=document.createElement('button');
      form.className='close-form';why.maxLength=500;why.placeholder='Why later (optional)';why.setAttribute('aria-label','Why later');
      go.type=back.type='button';go.textContent='Move to backlog';back.textContent='Cancel';
      go.onclick=()=>sendLater(true,why.value,go);back.onclick=()=>{form.remove();later.hidden=false;};
      row.append(go,back);form.append(why,row);later.hidden=true;actions.after(form);why.focus();
    };
    const copyOne=document.createElement('button');copyOne.type='button';copyOne.textContent='Copy details';
    copyOne.title='Copy just this note';
    copyOne.onclick=()=>copyNotes([note],copyOne,()=>{copyOne.textContent='Copy details';copyOne.disabled=false;},failed=>failed?"Copied this note; replies couldn't load (marked in the text).":'Copied this note.');
    actions.className='note-actions';
    article.append(head,comment);
    if(here&&String(note.author)===me) {
      const edit=document.createElement('button');
      edit.type='button';edit.className='edit-note';edit.textContent='Edit note';
      const showEditor=(draft,focus=false)=>{
        const form=document.createElement('form'),text=document.createElement('textarea'),row=document.createElement('div'),
          save=document.createElement('button'),cancel=document.createElement('button');
        form.className='close-form note-editor';
        text.value=draft.text;text.maxLength=4000;text.setAttribute('aria-label','Edit note text');
        text.oninput=()=>{draft.text=text.value;};
        save.type='submit';save.textContent='Save changes';
        cancel.type='button';cancel.textContent='Cancel';
        save.disabled=cancel.disabled=text.readOnly=draft.saving;
        cancel.onclick=()=>{editDrafts.delete(note.id);form.remove();comment.hidden=false;edit.hidden=false;edit.focus();};
        form.onsubmit=async event=>{
          event.preventDefault();
          if(draft.saving) return;
          if(!text.value.trim()){say('Add a comment first.','inbox');text.focus();return;}
          save.disabled=cancel.disabled=text.readOnly=draft.saving=true;
          try {
            const {note:updated}=await api({action:'edit',id:note.id,env:note.env,comment:draft.text});
            editDrafts.delete(note.id);
            replaceNote(updated,{comment:updated.comment});renderInbox();renderPrior();focusNoteAction(updated,'.edit-note');
            say('Changes saved.','inbox');
          } catch(e){
            draft.saving=false;
            renderInbox();focusNoteAction(note,'.note-editor textarea');say(e.message,'inbox');
          }
        };
        row.append(save,cancel);form.append(text,row);
        comment.hidden=true;edit.hidden=true;comment.after(form);
        if(focus) text.focus();
      };
      edit.onclick=()=>{
        const draft={text:note.comment,saving:false};
        editDrafts.set(note.id,draft);
        showEditor(draft,true);
      };
      actions.append(edit);
      const draft=editDrafts.get(note.id);
      if(draft) showEditor(draft);
    }
    // Replies: the toggle says how many; opening it lists them, and a signed-in player can answer.
    const thread=document.createElement('div'),toggle=document.createElement('button'),open=threadOpen(note);
    thread.className='note-replies';thread.hidden=!open;
    toggle.type='button';toggle.className='reply-toggle';toggle.textContent=replyLabel(note);
    toggle.setAttribute('aria-expanded',String(open));toggle.hidden=!here&&!note.reply_count;
    const showThread=()=>{renderThread(note,thread);ensureThread(note).then(()=>renderThread(note,thread)).catch(e=>say(e.message));};
    if(open){
      // Seeing the replies is reading the note: its New tag goes, as it does when the toggle opens them.
      thread._show=()=>{showThread();if(note.unread&&here) markSeenInPlace(note);};
      if(threadWatch) threadWatch.observe(thread);else{const show=thread._show;thread._show=null;show();}
    }
    toggle.onclick=()=>{
      if(threadOpen(note)){openThreads.delete(note.id);closedThreads.add(note.id);thread.hidden=true;toggle.setAttribute('aria-expanded','false');return;}
      closedThreads.delete(note.id);openThreads.add(note.id);thread.hidden=false;toggle.setAttribute('aria-expanded','true');showThread();
      if(note.unread&&here) markSeen(note);
    };
    actions.append(toggle,resolve,later,copyOne);
    article.append(meta,url);
    if(note.backlog){
      const line=document.createElement('p');line.className='note-resolution';
      line.textContent=['Backlog '+when(note.backlog.at),note.backlog.reason].filter(Boolean).join(' - ');
      article.append(line);
    }
    const appendCommit = (line, commit) => {
      if (!commit) return;
      line.append(' · commit ');
      // New notes hold the full GitHub commit URL (site or mod repo); old ones a bare site-repo hash.
      const parsed = /^https:\/\/github\.com\/johnstonjesse329\/(slay-my-stats(?:-mod)?)\/commit\/([0-9a-f]{7,40})$/i.exec(commit);
      const bare = /^[0-9a-f]{7,40}$/i.test(commit);
      if (parsed || bare) {
        const link = document.createElement('a');
        link.href = parsed ? commit : 'https://github.com/johnstonjesse329/slay-my-stats/commit/' + commit;
        link.textContent = parsed ? parsed[1] + '@' + parsed[2].slice(0, 7) : commit;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        line.append(link);
      } else line.append(String(commit));
    };
    if(note.resolved){
      const line=document.createElement('p');line.className='note-resolution';
      line.textContent=[(OUTCOMES[note.outcome]||'Resolved')+(note.resolved_by?' by '+author(note,'resolved_by'):'')+(note.resolved_at?' · '+when(note.resolved_at):''),
        note.close_note,note.duplicate_of&&'duplicate of '+note.duplicate_of].filter(Boolean).join(' · ');
      appendCommit(line,note.resolved_in);
      article.append(line);
    }
    for(const old of note.history||[]){
      const line=document.createElement('p');line.className='note-history';
      line.textContent='Earlier: resolved'+(old.resolved_at?' '+when(old.resolved_at):'')+(old.close_note?' ("'+old.close_note+'")':'')+
        (old.reopened_at?', reopened '+when(old.reopened_at):'');
      appendCommit(line,old.resolved_in);
      article.append(line);
    }
    article.append(actions,thread);
    return article;
  }
  function ensureThread(note) {
    if (replyCache.has(note.id)) return Promise.resolve();
    if (!threadLoads.has(note.id)) {
      const params = {id: note.id};
      if (!isHere(note)) params.env = note.env;
      threadLoads.set(note.id, api(null, params).then(data => {
        replyCache.set(note.id, data.replies || data.notes?.[0]?.replies || data.note?.replies || []);
      }).finally(() => threadLoads.delete(note.id)));
    }
    return threadLoads.get(note.id);
  }
  function renderThread(note, thread) {
    thread.replaceChildren();
    if (!replyCache.has(note.id)) return;
    for (const reply of replyCache.get(note.id)) thread.append(replyRow(note, reply, thread));
    if (isHere(note) && me) thread.append(replyForm(note, thread));
  }
  // A hidden reply reads "Hidden by the admin" to everyone else; the admin sees the real text, dimmed, with Unhide.
  function replyRow(note, reply, thread) {
    const row = document.createElement('div'), head = document.createElement('p'), who = document.createElement('span'),
      time = document.createElement('time'), text = document.createElement('p');
    row.className = 'reply' + (reply.hidden ? ' reply-hidden' : '');row.dataset.id = reply.id;
    head.className = 'note-head';who.className = 'note-who' + (nameOf(reply) ? '' : ' bare');setWho(who, reply);
    time.textContent = when(reply.created);
    const dev = nameTag(reply, who);
    head.append(who, ...(dev ? [dev] : []), time);
    text.className = 'note-comment';
    text.textContent = reply.hidden && !admin ? TEXT.hidden : reply.comment;
    row.append(head, text);
    if (reply.hidden && admin) { const tag = document.createElement('span'); tag.className = 'pill kind'; tag.textContent = TEXT.hidden; head.append(tag); }
    if (admin && reply.reports_open) { const tag = document.createElement('span'); tag.className = 'pill kind'; tag.textContent = TEXT.reportedN(reply.report_count || 1); head.append(tag); }
    const actions = document.createElement('div');
    actions.className = 'note-actions';
    if (admin && isHere(note)) {
      const button = document.createElement('button');
      button.type = 'button';button.textContent = reply.hidden ? TEXT.unhide : TEXT.hide;
      button.onclick = async () => {
        button.disabled = true;
        try {
          const {reply: updated} = await api({action: 'hide', reply: reply.id, env: note.env || writeEnv, hidden: !reply.hidden});
          replyCache.set(note.id, replyCache.get(note.id).map(item => item.id === updated.id ? {...item, ...updated} : item));
          renderThread(note, thread);
        } catch (e) { say(e.message); button.disabled = false; }
      };
      actions.append(button);
    }
    // Anyone signed in can report a reply that is not their own; once reported it stays Reported.
    if (!admin && isHere(note) && me && String(reply.author) !== me && !reply.hidden) {
      const flag = document.createElement('button');
      flag.type = 'button';flag.className = 'report-reply';flag.textContent = reply.reported ? TEXT.reported : TEXT.report;flag.disabled = !!reply.reported;
      flag.onclick = async () => {
        flag.disabled = true;
        try {
          const {reply: updated} = await api({action: 'report', reply: reply.id, env: note.env || writeEnv});
          replyCache.set(note.id, replyCache.get(note.id).map(item => item.id === reply.id ? {...item, ...updated, reported: true} : item));
          renderThread(note, thread);
        } catch (e) { say(e.message); flag.disabled = false; }
      };
      actions.append(flag);
    }
    if (actions.children.length) row.append(actions);
    return row;
  }
  function replyForm(note, thread) {
    const form = document.createElement('form'), text = document.createElement('textarea'), send = document.createElement('button'), problem = document.createElement('p');
    form.className = 'reply-form';problem.className = 'reply-error';problem.setAttribute('role', 'status');
    text.maxLength = 2000;text.placeholder = TEXT.placeholder;text.setAttribute('aria-label', TEXT.placeholder);
    text.value = replyDrafts.get(note.id) || '';text.oninput = () => replyDrafts.set(note.id, text.value);
    send.type = 'submit';send.textContent = TEXT.send;
    form.onsubmit = async event => {
      event.preventDefault();
      const comment = text.value.trim();
      if (!comment) { text.focus(); return; }
      send.disabled = text.readOnly = true;problem.textContent = '';
      try {
        const {note: updated, reply} = await api({action: 'reply', id: note.id, env: note.env || writeEnv, comment});
        replyDrafts.delete(note.id);
        replyCache.set(note.id, [...(replyCache.get(note.id) || []), reply]);
        replaceNote(updated, {reply_count: updated.reply_count, activity: updated.activity, following: updated.following});
        unreadChanged(0);
        renderInbox();
        $('notes').querySelector(`article[data-id="${CSS.escape(note.id)}"] .reply-form textarea`)?.focus();
      } catch (e) { problem.textContent = e.message; send.disabled = text.readOnly = false; }
    };
    form.append(text, send, problem);
    return form;
  }
  // Opening a note you had not read clears its New tag at once; the server is told in the background.
  async function markSeen(note) {
    replaceNote(note, {unread: false});
    unreadChanged(-1);
    renderInbox();
    focusNoteAction(note, '.reply-toggle');
    try { await api({action: 'seen', id: note.id, env: note.env || writeEnv}); } catch {}
  }

  // The same for replies that showed by themselves: nothing is drawn again (the row was just opened), the
  // New tags of that note are taken off where they stand.
  async function markSeenInPlace(note) {
    note.unread = false;
    replaceNote(note, {unread: false});
    unreadChanged(-1);
    const id = CSS.escape(note.id);
    $('notes').querySelectorAll(`details.row[data-id="${id}"] .pill.new, article[data-id="${id}"] .pill.new`).forEach(tag => tag.remove());
    try { await api({action: 'seen', id: note.id, env: note.env || writeEnv}); } catch {}
  }

  // Groups start collapsed; this holds the ones opened. focusId is a note to open and mark (Open location).
  const expanded=new Set();
  let focusId=null,triedSite=false;
  function syncToggleAll() {
    const keys=[...$('notes').querySelectorAll('details.bucket,details.row')];
    $('toggle-all').hidden=!keys.length;
    $('toggle-all').textContent=keys.length&&keys.every(d=>d.open)?'Collapse all':'Expand all';
  }
  // A row or group that opens puts its notes on screen: look at their waiting reply threads again.
  $('notes').addEventListener('toggle', e => {
    if (!threadWatch || !e.target.open) return;
    for (const thread of e.target.querySelectorAll('.note-replies')) if (thread._show) { threadWatch.unobserve(thread); threadWatch.observe(thread); }
  }, true);
  $('toggle-all').onclick=()=>{
    const all=[...$('notes').querySelectorAll('details.bucket,details.row')],open=!all.every(d=>d.open);
    for(const d of all) d.open=open;
  };
  // Search and author narrow the notes already loaded; Load more brings in older ones.
  let query='',filterAuthor='',sort=board?'activity':'newest';
  const isOpen=key=>expanded.has(key);  // panel groups and board rows both start closed
  const setOpen=(key,on)=>{if(on)expanded.add(key);else expanded.delete(key);};
  const shortDate=ts=>new Date(ts*1000).toLocaleDateString([],{month:'short',day:'numeric'});
  // Titles over the board's columns, on the same grid as the rows (hidden on phones, where rows wrap).
  function headRow() {
    const head=document.createElement('div'),C=TEXT.columns;head.className='row-head';head.setAttribute('aria-hidden','true');
    for(const [text,cls] of [['',''],[C.id,''],[C.status,''],[C.kind,''],[C.note,''],[C.author,'who'],['',''],[C.votes,'num'],[C.replies,'num'],[sort==='activity'?C.active:C.posted,'num']]){
      const cell=document.createElement('span');cell.className=cls;cell.textContent=text;head.append(cell);
    }
    return head;
  }
  // One line per note on the board; opening it shows the whole note.
  function noteRow(note) {
    const details=document.createElement('details'),summary=document.createElement('summary'),
      add=(cls,text)=>{const el=document.createElement('span');el.className=cls;el.textContent=text;return el;},
      gap=()=>add('row-gap','');  // keeps an empty column so the next cells stay lined up
    details.className='row';details.dataset.id=note.id;
    if(focusId===note.id) setOpen(note.id,true);
    details.open=isOpen(note.id);
    const id=fbId(note),waiting=note.waiting&&stateOf(note)==='open',text=add('row-text',note.comment.replace(/\s+/g,' '));
    summary.append(id?add('fbid',id):gap());
    // Needs info replaces Open in the status column.
    summary.append(waiting?add('pill waiting',TEXT.needsInfo):add('pill '+stateOf(note),note.resolved?(OUTCOMES[note.outcome]||'Resolved'):note.backlog?'Backlog':'Open'));
    summary.append(note.category?add('pill kind cat-'+note.category,KINDS[note.category]||note.category):gap());
    const who=add('note-who'+(nameOf(note)?'':' bare'),author(note));setWho(who,note);
    const dev=nameTag(note,who);
    const cell=document.createElement('span');cell.className='row-text-cell';
    if(note.unread) cell.append(add('pill new',TEXT.isNew));
    cell.append(text);
    summary.append(cell,who,dev||gap());
    summary.append(note.plus_count?add('row-votes','+'+note.plus_count):gap());
    summary.append(note.reply_count?add('row-replies',replyLabel(note)):gap());
    summary.append(add('row-date',shortDate(sort==='activity'?lastActive(note):note.created)));
    details.append(summary,noteArticle(note));
    details.addEventListener('toggle',()=>{if(!details.isConnected) return;setOpen(note.id,details.open);syncToggleAll();});
    return details;
  }
  const searchable=note=>[note.comment,note.close_note,note.target?.text,note.mod_version,note.target?.fight?.encounter,note.target?.fight?.lastCard,note.path,author(note),author(note,'resolved_by')].filter(Boolean).join(' ').toLowerCase();
  const shown=()=>status==='new'?notes:notes.filter(note=>(scope!=='mine'||matchesFilter(note))&&(!filterAuthor||author(note).toLowerCase().includes(filterAuthor))&&(!query||searchable(note).includes(query)));
  function renderInbox() {
    if(loading) return;
    const active=root.activeElement;
    const editing=active?.matches('.note-editor textarea')
      ? {id:active.closest('article').dataset.id,start:active.selectionStart,end:active.selectionEnd}
      : null;
    const authors=new Map();
    for(const note of notes) authors.set(String(note.author),author(note));
    // Author is typed (any part of a name); the list only suggests names already loaded.
    $('author-names').replaceChildren(...[...new Set(authors.values())].sort((a,b)=>a.localeCompare(b)).map(name=>new Option(name)));
    const visible=shown();
    const groups=board?(sort==='newest'?[...visible].sort((a,b)=>b.created-a.created||a.id.localeCompare(b.id)):buckets(visible).flatMap(b=>b.notes)):buckets(visible);
    // A row toggled just before this render has not fired its toggle event yet; keep what it shows.
    if(board) for(const row of $('notes').querySelectorAll('details.row')) setOpen(row.dataset.id,row.open);
    $('notes').replaceChildren();
    if(board&&groups.length) $('notes').append(headRow());
    if(board) for(const note of groups) $('notes').append(noteRow(note));
    else for(const bucket of groups) {
      const details=document.createElement('details'),summary=document.createElement('summary'),text=document.createElement('span'),
        label=document.createElement('span'),by=document.createElement('span'),snippet=document.createElement('span'),
        meta=document.createElement('span'),body=document.createElement('div');
      details.className='bucket'+(bucket.open?'':' resolved');
      if(focusId&&bucket.notes.some(n=>n.id===focusId)) setOpen(bucket.key,true);
      details.open=isOpen(bucket.key);
      label.className='bucket-label';label.textContent=bucket.label;
      const latest=bucket.notes[0];
      by.className='bucket-author';by.textContent=author(latest);
      snippet.className='bucket-snippet';snippet.textContent=latest.comment.replace(/\s+/g,' ');
      text.className='bucket-text';text.append(label,by,snippet);
      meta.className='bucket-meta';
      meta.textContent=sort==='votes'?`${voteTotal(latest)} · ${stateOf(latest)}`:`${bucket.kind} · ${bucket.notes.length} note${bucket.notes.length===1?'':'s'} · ${bucket.open} open`;
      if(bucket.notes.some(n=>n.unread)){const fresh=document.createElement('span');fresh.className='pill new';fresh.textContent=TEXT.isNew;meta.prepend(fresh);}
      summary.append(text,meta);
      body.className='bucket-body';
      for(const note of bucket.notes) body.append(noteArticle(note));
      details.append(summary,body);
      details.addEventListener('toggle',()=>{setOpen(bucket.key,details.open); syncToggleAll();});
      $('notes').append(details);
    }
    if(editing) {
      const editor=$('notes').querySelector(`article[data-id="${CSS.escape(editing.id)}"] .note-editor textarea`);
      editor?.focus({preventScroll:true});
      editor?.setSelectionRange(editing.start,editing.end);
    }
    syncToggleAll();
    if(focusId) {
      const el=$('notes').querySelector(`article[data-id="${CSS.escape(focusId)}"]`);
      if(el){el.classList.add('focused');el.scrollIntoView({block:'nearest'});focusId=null;}
      else if(board&&nextCursor){load(false);return;}
      else if(!nextCursor&&scope==='page'&&!triedSite){triedSite=true;scope='site';load(true);return;}
      else if(!nextCursor) focusId=null;
    }
    const open=visible.filter(note=>stateOf(note)==='open').length,backlogged=visible.filter(note=>stateOf(note)==='backlog').length;
    $('filter-status').value=status;$('sort').value=sort;$('filter-kind').value=filterKind;$('filter-source').value=filterSource;
    if(board){  // Phones fold the filters away; the button says how many are set.
      const set=(scope==='mine')+(status!=='open')+!!filterKind+!!filterSource+!!envFilter+!!filterAuthor;
      $('filters-count').textContent=set||'';$('filters-toggle').classList.toggle('active',!!set);$('filters-x').hidden=!set;
    }
    const places=new Set(visible.map(note=>bucketOf(note).key)).size;
    $('summary').innerHTML=`<b>${visible.length}</b> note${visible.length===1?'':'s'}${nextCursor?'+':''}${visible.length<notes.length?` of ${notes.length} loaded`:''} · ${open} open${backlogged?` · ${backlogged} backlog`:''}${board?'':` · ${places} ${places===1?'place':'places'}`}`;
    $('load-more').hidden=!nextCursor;
    copyLabel=visible.length?`Copy all notes (${visible.length}${nextCursor?' loaded':''})`:'Copy all notes';copyEnabled=!!visible.length;
    if(!copying) restoreCopyAll();
    const unfiltered=!filterKind&&!filterSource&&!query&&!filterAuthor;
    say(groups.length?'':unfiltered&&status==='all'?(scope==='page'?'No notes on this page yet.':'No notes yet.'):unfiltered&&status==='open'?'No open notes.':'No notes match.','inbox');
  }
  // Only the newest request may fill the list: two quick loads (tab then filter) must not both append.
  let loadId=0,loading=false,copying=false,copyLabel='Copy all notes',copyEnabled=false;
  async function load(reset=true) {
    const mine=++loadId;
    for(const [id,value] of [['scope-site','site'],['scope-page','page'],['scope-mine','mine']]) $(id)?.setAttribute('aria-pressed',String(scope===value));
    loading=true;
    let broke=false;
    $('load-more').disabled=true;
    if(reset){
      notes=[];nextCursor=null;replyCache.clear();$('summary').textContent='Loading…';say('','inbox');
      $('notes').replaceChildren();$('load-more').hidden=true;syncToggleAll();
    }
    try {
      if(status==='new'){  // by id, all statuses, no paging
        const data=await api(null,{unread:'1',notes:'1'});
        if(mine!==loadId) return;
        setUnread(data.unread);
        if(!(data.notes||[]).length&&autoNew){  // opened by the badge and nothing is unread after all: the usual view
          autoNew=false;setStatus('open');
        } else {
          notes=data.notes||[];nextCursor=null;loading=false;renderInbox();
          return;
        }
      }
      const params={scope,status};
      if(filterKind) params.category=filterKind;
      if(filterSource) params.source=filterSource;
      if(envFilter) params.env=envFilter;
      if(scope==='page') params.path=currentPath();
      // Rank every matching note, using the same bounded requests as the default inbox.
      const allPages=sort==='votes',found=[];
      let cursor=nextCursor;
      do {
        if(cursor) params.cursor=cursor;
        const data=await api(null,params);
        if(mine!==loadId) return;
        found.push(...data.notes);
        cursor=data.next||null;
      } while(allPages&&cursor);
      notes=notes.concat(found);nextCursor=cursor;loading=false;renderInbox();
    } catch(e){
      if(mine!==loadId) return;
      loading=false;
      if(reset) $('summary').textContent='';
      say(e.message);
      if(board&&signedOut){$('board-body').hidden=true;$('board-signed-out').hidden=false;}
      broke=!signedOut;
    } finally {
      if(mine===loadId) $('load-more').disabled=false;
      // The Feedback page's first list is in, or could not be had (site/speed.js records only the first).
      if(board&&mine===loadId) window.SmsSpeed?.[broke?'failed':'shown']('feedback');
    }
  }
  // Clipboard with a visible fallback: the text is shown in the list to select by hand.
  async function copyText(text,done) {
    try{await navigator.clipboard.writeText(text);say(done,'inbox');}
    catch{say('Clipboard unavailable. Select and copy below.','inbox');const pre=document.createElement('pre');pre.style.whiteSpace='pre-wrap';pre.textContent=text;$('notes').replaceChildren(pre);}
  }
  // Every note in the list, resolved or not, in a collapsed group or not. Replies load first (4 at a time).
  function restoreCopyAll(){$('copy').textContent=copyLabel;$('copy').disabled=!copyEnabled;}
  async function copyNotes(list,button,restore,doneText) {
    if(copying) return;
    copying=true;button.disabled=true;
    // Started inside the click so the browser still counts it as a user gesture (Safari drops it after an await).
    let giveText;const textPromise=new Promise(resolve=>{giveText=resolve;});
    let writing=null;
    if(window.ClipboardItem&&navigator.clipboard?.write){
      try{writing=navigator.clipboard.write([new ClipboardItem({'text/plain':textPromise.then(text=>new Blob([text],{type:'text/plain'}))})]);writing.catch(()=>{});}
      catch{writing=null;}
    }
    try {
      const pending=list.filter(note=>note.reply_count>0&&!replyCache.has(note.id)), failed=new Set();
      let finished=0,next=0;
      const progress=()=>{if(pending.length)button.textContent=`Loading replies (${finished}/${pending.length})…`;};
      progress();
      const worker=async()=>{
        while(next<pending.length){
          const note=pending[next++];
          try{await ensureThread(note);}catch{failed.add(note.id);}
          finished++;progress();
        }
      };
      await Promise.all(Array.from({length:Math.min(4,pending.length)},worker));
      const text=list.map(note=>report(note,failed.has(note.id)||(note.reply_count>0&&!replyCache.has(note.id))?'failed':replyCache.get(note.id)||[])).join('\n\n---\n\n');
      const message=doneText(failed.size);
      giveText(text);
      if(writing){
        try{await writing;say(message,'inbox');}catch{await copyText(text,message);}
      } else await copyText(text,message);
    } finally {
      copying=false;restore();
    }
  }
  $('copy').onclick=()=>{
    const list=shown(),count=list.length,more=nextCursor?' loaded so far (Load more for the rest)':'';
    copyNotes(list,$('copy'),restoreCopyAll,failed=>failed
      ?`Copied ${count} note${count===1?'':'s'}${more}; replies for ${failed} couldn't load (marked in the text).`
      :`Copied all ${notes.length} note${notes.length===1?'':'s'}${more}.`);
  };
  $('refresh').onclick=()=>load(true);
  $('load-more').onclick=()=>load(false);
  if($('scope-page')) $('scope-page').onclick=()=>{if(scope!=='page'){scope='page';load(true);}};
  if($('scope-mine')) $('scope-mine').onclick=()=>{if(scope!=='mine'){scope='mine';load(true);}};
  $('scope-site').onclick=()=>{if(scope!=='site'){scope='site';load(true);}};
  // The New for you view lists by recent activity whatever the sort was; leaving it puts the sort back.
  let sortBeforeNew=null,autoNew=false;  // autoNew: New for you was opened by the badge, not picked by the player
  function setStatus(value){
    if(value==='new'&&status!=='new'){sortBeforeNew=sort;sort='activity';}
    else if(value!=='new'&&status==='new'&&sortBeforeNew){sort=sortBeforeNew;sortBeforeNew=null;}
    status=value;
  }
  $('filter-status').onchange=e=>{autoNew=false;setStatus(e.target.value);load(true);};
  $('filter-kind').onchange=e=>{filterKind=e.target.value;load(true);};
  $('filter-source').onchange=e=>{filterSource=e.target.value;load(true);};
  $('filter-env').onchange=e=>{envFilter=e.target.value===writeEnv?'':e.target.value;load(true);};
  $('search').oninput=e=>{query=e.target.value.trim().toLowerCase();renderInbox();};
  $('filter-author').oninput=e=>{filterAuthor=e.target.value.trim().toLowerCase();renderInbox();};
  $('sort').onchange=e=>{sort=e.target.value;load(true);};
  if($('filters-toggle')) $('filters-toggle').onclick=e=>{const open=$('controls').classList.toggle('open');e.currentTarget.setAttribute('aria-expanded',open);};
  // The board's phone ✕: every filter in the panel back to its default. The search and the sort stay.
  if($('filters-x')) $('filters-x').onclick=()=>{
    autoNew=false;status='open';sortBeforeNew=null;scope='site';  // not setStatus: the sort stays as it is
    filterKind=filterSource=envFilter=filterAuthor='';$('filter-author').value='';
    syncEnvSelect();$('filters-x').hidden=true;$('filters-count').textContent='';$('filters-toggle').classList.remove('active');
    $('filters-toggle').focus({preventScroll:true});load(true);
  };
  // Phones: Escape closes the open panel and returns focus to its button, as on OP runs.
  if($('filters-toggle')) $('controls').addEventListener('keydown',e=>{
    const toggle=$('filters-toggle');
    if(e.key!=='Escape'||!$('controls').classList.contains('open')||!toggle.offsetParent) return;
    e.preventDefault();e.stopPropagation();
    $('controls').classList.remove('open');toggle.setAttribute('aria-expanded','false');toggle.focus({preventScroll:true});
  });
  inboxes.push({syncEnvSelect});
  if(envs.length) syncEnvSelect();
  return {load, say, syncEnvSelect, scope:()=>scope,
    showNew(){autoNew=true;setStatus('new');},
    leaveNew(){if(status==='new'){autoNew=false;setStatus('open');}},
    focusOn(id,toScope){status='all';scope=toScope;focusId=id;},
    setEnv(value){envFilter=value;syncEnvSelect();},
    showBothEnvs(){if(!envFilter){envFilter='both';syncEnvSelect();load(true);}}};
  }
  const inbox = makeInbox(root, false);
  // pageCache feeds the launcher badge and the composer's earlier notes; the
  // inbox owns its own paged list in `notes`.
  async function refreshPageNotes() {
    const path=currentPath(), found=(await api(null,{scope:'page',path})).notes;
    if(path!==currentPath()) return pageCache;  // navigated on while this was in flight
    pageCache=found; updateCount(); return pageCache;
  }
  // The site moves between tabs and runs by changing the hash, which is part of a note's path:
  // the badge has to follow, or it keeps counting the page you left.
  // An open inbox on "This page" follows too, so its list is never the page you left.
  addEventListener('hashchange',()=>{
    refreshPageNotes().then(()=>{ if(view==='compose') renderPrior(); }).catch(()=>{});
    if(!$('panel').hidden&&view==='inbox'&&inbox.scope()==='page') inbox.load(true);
  });
  // The launcher is a small pill docked on the right edge. Drag it up or down the edge (touch-action
  // is off on the tab alone, so scrolling the page is untouched); the spot is kept per browser.
  const DOCK_KEY = 'smst-feedback-dock', launcher = $('launcher');
  let dockAt = null;
  try { const v = parseFloat(localStorage.getItem(DOCK_KEY)); if (v >= 0 && v <= 1) dockAt = v; } catch {}
  function dockRange() {
    const h = launcher.offsetHeight || 100, low = 12, high = Math.max(low, innerHeight - h - 12);
    return {low, high};
  }
  function dockTo(ratio, save) {
    ratio = Math.max(0, Math.min(1, ratio));
    launcher.style.setProperty('--dock-r', ratio);  // CSS places it, so the window size can change under it
    dockAt = ratio;
    if (save) { try { localStorage.setItem(DOCK_KEY, String(ratio)); } catch {} }
  }
  const dockPx = () => launcher.getBoundingClientRect().top;
  const dockRatio = px => { const {low, high} = dockRange(); return high > low ? (px - low) / (high - low) : 0; };
  if (dockAt !== null) dockTo(dockAt, false);
  let dockMoved = false;
  launcher.addEventListener('pointerdown', e => {
    if (e.button) return;
    const startY = e.clientY, startTop = dockPx();
    dockMoved = false;
    launcher.setPointerCapture(e.pointerId);
    const move = ev => {
      if (!dockMoved && Math.abs(ev.clientY - startY) < 6) return;
      if (!dockMoved) launcher.classList.add('dragging');
      dockMoved = true;
      dockTo(dockRatio(startTop + ev.clientY - startY), false);
    };
    const done = ev => {
      launcher.removeEventListener('pointermove', move); launcher.removeEventListener('pointerup', done); launcher.removeEventListener('pointercancel', done);
      launcher.classList.remove('dragging');
      if (dockMoved) { dockTo(dockAt, true); setTimeout(() => { dockMoved = false; }, 0); }
    };
    launcher.addEventListener('pointermove', move); launcher.addEventListener('pointerup', done); launcher.addEventListener('pointercancel', done);
  });
  launcher.addEventListener('keydown', e => {
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
    e.preventDefault();
    dockTo(dockRatio(dockPx() + (e.key === 'ArrowUp' ? -24 : 24)), true);
  });
  launcher.onclick=()=>{if(dockMoved)return;if(signedOut){signIn();return;}if(unreadCount>0){inbox.showNew();view='inbox';}else inbox.leaveNew();openPanel();};
  // On a phone the launcher steps aside while the page scrolls (CSS only applies it there) and returns when the scrolling stops.
  let scrollIdle = 0;
  addEventListener('scroll', () => {
    launcher.classList.add('scrolling');
    clearTimeout(scrollIdle);
    scrollIdle = setTimeout(() => launcher.classList.remove('scrolling'), 400);
  }, {passive: true});
  $('close').onclick=closePanel;$('cancel').onclick=stop;
  $('tab-compose').onclick=()=>showView('compose');
  $('tab-inbox').onclick=()=>showView('inbox');
  $('pick').onclick=()=>{
    picking=true;
    oldTouchAction=document.documentElement.style.touchAction;
    document.documentElement.style.touchAction='none';
    $('panel').hidden=true;
    syncGrip();
    $('launcher').hidden=true;
    $('hint').hidden=false;
    $('cancel').focus();
  };
  $('page').onclick=()=>{target={kind:'page',viewport:viewportNow()};composer();$('target').textContent='Whole page';syncClear();$('comment').focus();};
  $('clear').onclick=resetNote;
  $('comment').addEventListener('input',syncClear);
  $('kinds').onclick=e=>{const b=e.target.closest('button');if(b)setKind(b.dataset.kind);};
  $('save').onclick=async()=>{
    if(!kind){say('Pick a type first: bug, feature request, improvement idea or kudos.');return;}
    if(!$('comment').value.trim()){say('Add a comment first.');$('comment').focus();return;}
    $('save').disabled=true;
    try{const url=new URL(pageUrl());await api({category:kind,comment:$('comment').value,path:url.pathname+url.search+url.hash,url:url.href,target});$('comment').value='';setKind('');syncClear();say('');view='inbox';closePanel();sentFlash();refreshPageNotes().then(renderPrior).catch(()=>{});}
    catch(e){say(e.message);}finally{$('save').disabled=false;}
  };
  // The panel closes on a successful send; the launcher says so for a moment.
  let flashTimer;
  function sentFlash() {
    const button=$('launcher'), label=$('launcher-label');
    label.textContent='Sent';button.classList.add('sent');
    clearTimeout(flashTimer);
    flashTimer=setTimeout(()=>{label.textContent='Feedback';button.classList.remove('sent');},2500);
  }
  const requested=new URLSearchParams(location.search).get('feedback');
  const onBoard=/^\/feedback\/?$/.test(location.pathname);
  if(requested&&!onBoard) {
    // Open location lands on the inbox with that note opened and marked, not on a blank new note.
    inbox.focusOn(requested,'page');view='inbox';
    openPanel();
    api(null,{id:requested}).then(data=>{
      const note=data.notes[0];if(!note){say('This note could not be found.','inbox');return;}
      if(note.env&&note.env!==writeEnv) inbox.showBothEnvs();
      let attempts=0;
      const timer=setInterval(()=>{
        let el;try{el=note.target.selector && document.querySelector(note.target.selector);}catch{}
        if(el){clearInterval(timer);if(note.target.kind==='region' && note.target.scroll && note.target.rect){window.scrollTo(note.target.scroll.x,note.target.scroll.y);rect(note.target.rect);}else{el.scrollIntoView({block:'center'});rect(el.getBoundingClientRect());}setTimeout(()=>mark.style.display='none',6000);}
        else if(++attempts>=30){clearInterval(timer);say('Original element unavailable. Use the saved text and viewport in Copy.','inbox');}
      },300);
    }).catch(e=>say(e.message));
  } else {
    // Show how much feedback is already waiting on this page, so it is found
    // before it is written again. A failure leaves the plain launcher.
    refreshPageNotes().catch(()=>{});
  }
  unreadReady = refreshUnread();
  // The Feedback page (site/pages/feedback.html; boot.js calls this once the page is in): the same inbox,
  // site-wide, in a shadow root of its own. /feedback?feedback=<id> opens on that note,
  // and so does /feedback#FB-<n> (also when the hash changes while the board is open).
  window.placeFeedbackBoard = container => {
    if (!container || container.firstChild) return;
    const host = document.createElement('div'), board = host.attachShadow({mode: 'open'});
    host.id = 'feedback-board-host';
    container.append(host);
    board.innerHTML = `<style>${STYLE}
      :host{display:block;min-width:0;font:var(--fs-sm)/1.45 system-ui;color:#f4f0e7}
      #board{padding:0}
      #controls{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin:0 0 10px}
      #controls #scope,#controls #filters,#controls #find{margin:0}
      #controls #filters{flex:0 1 auto}#controls #find{flex:1 1 260px}
      #controls #filters select,#controls #find select{flex:0 0 auto;width:auto}
      #controls #find input{flex:1 1 160px}#controls #filter-author{flex:0 1 150px;min-width:110px}
      #filters-toggle,#filters-x{display:none}
      /* Phones: the search and the shared Filters control (the look of .filters-ctl in dashboard.css, which
         does not reach into this shadow root) on one line; the button opens the scope and sort, then
         status, type and source, then author and environment. The empty flex items (#controls::before and
         ::after, #filters::after) are the line breaks. */
      @media(max-width:700px){
        #controls{gap:8px 6px}
        #controls #filters,#controls #find{display:contents}
        #controls:not(.open) #scope,#controls:not(.open) #filters > *,#controls:not(.open) #sort{display:none!important}
        #controls #search{flex:1 1 0!important;width:0;min-width:0;height:46px}
        #controls #filters-toggle,#controls #filters-x:not([hidden]){display:inline-flex;flex:none;align-items:center;justify-content:center;gap:8px;height:46px;margin:0;background:var(--panel);border:1px solid var(--line);border-radius:var(--r-ctl);color:var(--text);font-size:var(--fs-md);font-weight:600;white-space:nowrap}
        #controls #filters-toggle{padding:0 12px}
        #controls #filters-toggle[aria-expanded="true"]{background:var(--raise)}
        #controls #filters-toggle.active{box-shadow:inset 3px 0 0 var(--gold);border-radius:var(--r-ctl) 0 0 var(--r-ctl)}
        #controls #filters-x:not([hidden]){width:44px;padding:0;margin-left:-7px;border-radius:0 var(--r-ctl) var(--r-ctl) 0;font-weight:400}
        #filters-count{min-width:20px;height:20px;padding:0 5px;border-radius:10px;background:var(--gold);color:var(--bg-deep);font-size:var(--fs-xs);font-weight:700;line-height:20px;text-align:center}
        #filters-count:empty{display:none}
        #controls.open::before,#controls.open::after,#controls.open #filters::after{content:'';flex:0 0 100%;height:0;margin:-4px 0}
        #controls::before{order:1}#controls::after{order:3}#controls.open #filters::after{order:5}
        #controls #scope{order:2}#controls #scope button{padding-left:14px;padding-right:14px}
        #controls #sort{order:2;flex:1 0 130px!important;padding:4px 6px}
        #controls #filters > select{order:4;flex:1 0 auto!important;width:auto;max-width:100%;field-sizing:content;padding:4px 4px}
        #controls #filter-author{order:6;flex:1 1 0!important;width:0;min-width:60px;padding:4px 6px}
        #controls #filters > #filter-env{order:6;flex:0 0 auto!important;width:auto}
      }
      #board-body{container:notes-box/inline-size}
      #notes{border-top:1px solid #2a2740}
      #board-signed-out{padding:24px 0;text-align:center}
      #board-sign-in{background:var(--gold,#f1ce63);color:#0b0a17;border:1px solid var(--gold,#f1ce63);border-radius:6px;font-size:var(--fs-fig);font-weight:700;padding:14px 26px}
      #board-sign-in:hover{background:var(--gold-bright,#f6d97b);color:#0b0a17}
      #board button:not(#board-sign-in){box-sizing:border-box;min-height:40px}
      #board button[aria-pressed="true"],#board button[aria-selected="true"]{background:var(--raise,#302949);color:#fff;border-color:transparent}
      #board select,#board input{box-sizing:border-box;min-height:40px;border-radius:6px}
          </style>
    <div id="board"><div id="board-signed-out" hidden><button id="board-sign-in" type="button">${TEXT.signedOut}</button></div>
    <div id="board-body">${inboxHtml(true)}</div></div>`;
    board.getElementById('board-sign-in').onclick = signIn;
    const box = makeInbox(board, true), wanted = new URLSearchParams(location.search).get('feedback');
    // /feedback#FB-<n>: notes are listed newest first and numbered in order, so walk the pages
    // (every status, both envs this inbox can read) until the number is found or passed.
    const hashSeq = () => { const m = /^#FB-(\d+)$/i.exec(location.hash); return m ? Number(m[1]) : 0; };
    const openSeq = async seq => {
      let cursor = '';
      for (let pages = 0; pages < 100; pages++) {
        const params = {scope: 'site', status: 'all', env: 'both'};
        if (cursor) params.cursor = cursor;
        const data = await api(null, params);
        const hit = (data.notes || []).find(n => n.seq === seq);
        if (hit) return hit;
        const last = (data.notes || []).filter(n => Number.isInteger(n.seq)).map(n => n.seq);
        if (!data.next || (last.length && Math.min(...last) < seq)) return null;
        cursor = data.next;
      }
      return null;
    };
    const openHash = async () => {
      const seq = hashSeq();
      if (!seq) return;
      try {
        const note = await openSeq(seq);
        if (!note) { box.say('This note could not be found.'); return; }
        box.focusOn(note.id, 'site');
        if (note.env && note.env !== writeEnv) box.setEnv('both');
        box.load(true);
      } catch { /* the list below still loads */ }
    };
    addEventListener('hashchange', openHash);
    if (!wanted) {
      unreadReady.then(() => { if (unreadCount > 0 && !hashSeq()) box.showNew(); box.load(true); openHash(); });
      return;
    }
    box.focusOn(wanted, 'site');
    api(null, {id: wanted}).then(data => {
      const note = data.notes?.[0];
      if (!note) box.say('This note could not be found.');
      else if (note.env && note.env !== writeEnv) box.setEnv('both');
    }).catch(() => {}).finally(() => box.load(true));
  };
  // boot.js calls placeFeedbackBoard when the page's markup is in, but this script can load after that
  // (or before): whichever is later finds the other already there.
  if (onBoard) {
    const place = () => { const spot = document.getElementById('feedback-board'); if (!spot) return false; window.placeFeedbackBoard(spot); return true; };
    if (!place()) { const watch = new MutationObserver(() => { if (place()) watch.disconnect(); }); watch.observe(document.body, {childList: true, subtree: true}); }
  }
})();
