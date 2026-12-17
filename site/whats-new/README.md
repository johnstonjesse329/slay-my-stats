# What's new posts

Each `.html` file here is one post on the [What's new](/whats-new) page, newest first. Name it
`<YYYY-MM-DD>-<id>.html`: the date is the one the page shows, and the id is the post's own link,
`slay-my-stats.com/whats-new/<id>` (lowercase letters, digits and dashes, at most 60 characters,
used once). Keep the id once a post is up: its reactions are stored under it.

The wording is the owner's: draft or suggest edits if asked, trim and organize freely, but keep their
voice and don't invent detail.

Start the file with a comment that names the post, then write plain HTML, as for a site page
(`site/pages/README.md`): `<p>`, `<ul>`, `<a href>`, `<img src>`.

Save screenshots as WebP under `screenshots/` and prefix their names with the post ID.
The build publishes them at `/<filename>.webp`. Set the image dimensions and alt text in the post.

```html
<!--
title: Drag across a run's charts to add up a stretch
fixes: FB-12, FB-31
-->
<p>Pick a span on any floor chart and a panel adds up what changed in it.</p>
```

Declare what each screenshot shows, one header line per screenshot, so it can't go stale unnoticed:
`screenshot: partners-pair.webp shows js/partners.js` (several sources comma-separated; `shows external`
for a game screenshot). `python tools/check_whatsnew_shots.py` fails when a source has a newer commit than
the screenshot, or a screenshot has no line; see the script for `ok-through <sha>`.

`title` is required. `fixes` is optional: the feedback notes this post closes. The post then says
"You asked for this" (with how many other players asked) to players who filed or +1'd one; the
page no longer prints a request count. Every `fixes` number must appear in the body as `FB-<n>`
(the credit, below), unless an optional `own: FB-43, FB-46` header lists it as the maintainer's
own note; the build stops otherwise.

Use an optional `time: HH:MM` to put a post ahead of earlier posts from the same date. The page
still displays the date alone.

The page's own heading and intro are `site/pages/whats-new.html`; the posts go where it says
`<!-- posts -->`. `python build_site.py` stops with a message if a file name or header is wrong.
Preview with `python tools/serve_site.py` and open `http://localhost:8000/whats-new`. Reactions
need the live site: they're stored in DynamoDB (`infra/lambda/ingest/reactions.py`).

A new post changes `index.html` too (the site bar's new-post dot), so it reaches everyone with
the next deploy.

## Crediting players

When an item came from a player, say so on that item, not in the post's header: wrap it in
`<span class="credit">Inspired by Atkins.</span>`. If the player's feedback note exists, add it as a link
(`<span class="credit">Inspired by Atkins (<a href="/feedback#FB-12">FB-12</a>).</span>`); if it was given
outside the site, just credit the player, no link. Keep it informal.
Don't state who reacted to a post is public; the Who reacted list speaks for itself.
