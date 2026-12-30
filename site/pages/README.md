# Site pages

Each `.html` file here is a page on the site, at the address of its file name: `about.html` is
`slay-my-stats.com/about`. Write plain HTML: `<h1>` for the title (it also becomes the browser tab's title),
`<h2>` for sections, `<p>` for paragraphs, `<a href="...">` for links. Add `target="_blank"` only to a link to another
site; links within this one open in the same tab.

To list a page in the site bar, make its first line `<!-- nav: Label -->`. Pages without it are still there,
just not linked from the bar.

The bar has two groups. Pages marked `<!-- nav: Label; group: browse -->` (Players, OP runs) sit at the left, after the
site name; every other page sits at the right, with Upload runs last. On narrow screens (1000px and under) the
right-hand pages except Upload runs fold into a "Menu" button, which carries the What's new dot.

File names: lowercase letters, digits and dashes only, and not a name the site already uses (`u`, `users`,
`api`, or an art folder like `thumbs`). The build stops with a message if one isn't allowed.

The home page's hero, the band at the top above the site stats, is `site/home-intro.html`: plain HTML again, with its
own classes (`players.css`). Every other page's `<h1>` is shown in the slim band above the page (the page itself
starts after it), so write the title once, as the `<h1>`.

Tips (`tips.html`) is a data page: its tips, and each source video's upload date and game build under `videos`, an optional per-tip lifecycle (`status` active/outdated/retired, `statusReason`, `supersededBy`, `reviewedBuild`, `mechanics`; retired tips and all reasons never reach the page), are `site/tips/tips.json` (checked on every build by `build_site.tips_data()`, tested by `infra/tests/test_tips.py`), drawn by `site/tips.js`, with every word of its own in that file's `TEXT`.

Preview: `python tools/serve_site.py`, then open `http://localhost:8000/about`. Edits, and new pages, show
up when you refresh. On the live site a new page also changes the CloudFront setup, which the push asks you
to confirm.
