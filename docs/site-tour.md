# What the site does

A tour of the pages and features. Back to the [README](../README.md).

Your profile lives at `/u/<name>`, named after your Steam name, and anyone can
find it on the Players page.

**Home page:** "Runs worth a look" lists wins from the last 30 days: the newest OP runs, then record tables with a
switch for All runs, Solo or Multiplayer. The tables show Standard and Dread runs; when there are Daily, Blitz or
Custom wins, a second switch above the tables shows each of those on its own. On the OP runs page, and on a Players
search that finds nobody, a **Clear filters** button puts the search and filters back to their defaults.

**Hall of Fame:** `/hall-of-fame` lists the top 10 runs per record. Decks: biggest and smallest winning deck. Wins: fastest win, every win with no damage taken from the final boss (All runs, Solo or Multiplayer) and the players with an A10 win on every character. Fights (from fights the mod logged): most damage in a turn, biggest card hit, most Block, cards played and energy in a turn. It counts Standard and Dread wins, leaving out custom-run modifiers and auto-play mods, and is rebuilt nightly. A run with no logged figure (no mod, or an older mod) is left out of that record.

**Overview:** a sticky "Jump to" bar under the filter bar (like the run page's) scrolls to each section, and the one in view is marked; totals, the ascension tracker (each character's highest win, the game's Dread gem past A10; its header counts the characters with an A10 win and a Dread win, solo and multiplayer, and the longest A10 and Dread win streaks), then a table of each character's win rates and records. Right under the run statistics, "Wins and drafting help" shows, for each character with a run from a mod version that offers suggestions, three plots over its run number from its first to its last such run: the suggestions asked for in each run (a dot per run, 0 when none was asked; runs without the mod are left out; each character's plot scales to its own most-asked run) with a line of the average over its last 10 such runs from the tenth on (a run with a screen whose ask was not recorded keeps its dot, counting confirmed asks only, and stays out of the average), the win % of the last 20 runs, and a step line of the highest ascension won so far (A0 to A10; a character with a Dread win has the line step up to a level well above A10 that is labelled with the Dread gem; all of its history, before any filter; hover or tap a rise for the run it was first won on). Each plot's label carries its current value (the latest average, the latest 20-run win %, the highest ascension won). Each character's three plots open large together with the button beside its name.

![Overview tab of a player profile](../images/site-overview.png)

On phones, Events cards and the Overview's longer sections fold to summaries, with an Expand all button.

**Runs:** every run in a list, with its character, ascension, the party's character heads (one head when solo, and on a phone the word Solo or Multi, since four heads don't fit there), result, floor, reading and date; pick one to see its path, fights, its deck and relics floor by floor, and
its final deck, including any enchantment a card is carrying. The run's floor charts all share the
same floors, and dragging across any of them picks a span: a panel under that chart adds up what
changed in it — cards in, out and upgraded, relics gained and lost, the fights and damage, and where
the HP ended up — so a stretch that went wrong can be read as a whole instead of floor by floor. Esc
or a click clears it. Each deck is tagged with what it's built
around (Exhaust, Poison, Souls...) and the list filters on those tags. The final deck's **Explore
synergies** section groups its connections by archetype (Strength, Exhaust, Orbs, Osty, Shots...), each
group showing what feeds a payoff and what it pays off and the reason they connect. Cards open on tap;
relics show their art and rules text in place, since there is room beside the cards. Each run has its own
link (`/u/<name>#detail/<run timestamp>`, the address
bar or **Copy link** in the run's header), and opening one shows that run whatever filters you had saved.
A multiplayer run that the other players uploaded too names them on its **Party** line. Each name is a tab that
shows that player's copy of the run in place, with a link to it on their profile. Player buttons stay in view
while scrolling the floor charts. **Everyone** compares HP, damage and gold on shared charts. Each seat gets
a solid line in its own color, even when players chose the same character. Selecting an individual player
keeps their color on the HP, gold and damage charts. Per-turn damage charts show
historical win ranges. Desktop tooltips compare the party's fight values together and list card and relic changes
by player underneath. Deck composition, deck rarity and relic rarity get a
detailed panel per player. On phones, the **Breakdown** picker switches these panels together. Dragging across
a chart lists each player's card and relic changes over those floors.
Multiplayer damage done uses enemy HP loss from mod events that identify the attacking seat, averaged
over the fight's turns. A compatible log can supply any seats it recorded, and charts flag missing
coverage. Standard run files still supply damage taken for each available player's copy.
**Played with** above the list narrows it to the runs with the
players you pick (see [Co-op links](architecture.md#co-op-links)). A seed you played more than once numbers its attempts: a "#2" by
the character in the list, the start time in place of the date for attempts on the same day, and "Attempt 2 of 3" in
the run's header with links to the others.

![Runs tab showing a run's rating and Floor charts](../images/site-run-detail.png)

**Cards:** each character's most-picked, best win rate and most-bought card of each rarity, yours beside every player's, then pick and win rates for every card.

**Relics:** the same for relics.

**Partners:** `/u/<name>#partners` lists the groups you play in (2 or 3 other players seen together) and each single partner, by runs together with their wins and losses. A tile opens the team view (`#partners/<a>+<b>+<c>`, 1 to 3 other players; a single `#partners/<name>` link still works): the runs together, one column per player in a table of records (Hype and OP runs, biggest damage and block turn, most damage and block given to teammates in a turn, most debuffs and cards given in a fight, relics, elites, deck size, copies of one card, flawless boss kills) each linking to that player's run, a lineups table (characters per player, wins and losses), and each player's favorite multiplayer cards and synergies. A toggle limits it to games with exactly this group. A run counts only when every player's copy exists and their own links point back; a record says when it was recorded in fewer runs than the team played. `js/partners.js`; the matching and record math are tested by `tools/test_partners.py`.
![Cards tab with card pick rates](../images/site-card-stats.png)

The dashboard has five pages: Overview, Runs, Cards, Relics and Seeds. They cover win
rates by character, ascension and build, boss and elite results, card and relic picks, per-floor HP and damage,
and seed lookup, among your own runs or everyone's.

**What's new** (`/whats-new`) lists what's shipped on the site and the mod, newest first. Open older posts
by clicking their headings. Each post has its own
link (`/whats-new/<id>`). Anyone can read it. Signed in through Steam, you can react to a post with one
of six of the game's icons (Rest Site, Elite, Red Skull, Glass Eye, Unknown, Happy Flower), and a post that closes
feedback notes says how many players asked for it, with "You asked for this" for those who did. The site bar marks
What's new with a dot until that browser has opened it since the newest post. On narrow screens the dot shows on the bar's Menu button, which holds About, Feedback and What's new; Upload runs stays on the bar. On phones the menu also holds Players and OP runs above a divider, and ends with a GitHub link in place of the bar's GitHub icon. Posts are files in `site/whats-new/`
(see [its README](../site/whats-new/README.md)).

The filter bar is sticky on every page. Overview uses the same bar with only Modes, Build and Date
unlocked, so Daily and Blitz can be viewed apart from Standard and Dread; the other filters are greyed out
at their defaults and apply on the other pages. Overview keeps its own modes, builds and dates, and the
filters set on Runs, Cards, Relics and Seeds are restored when you leave it. Runs and Seeds open on every game mode, so a player who mostly plays Daily or Custom sees their own runs; Cards, Relics and Events open on Standard and Dread, the modes their all-players columns count, and each of the two groups keeps its own Modes ticks (`runModes` and `modes` in a saved filter). A run that isn't Standard carries its mode's tag (Daily, Blitz, Dread, Custom) in the run header. A run from a game that loaded a mod that can play for you carries "Play-assisting mod detected" in the run list (a circled "i") and the run header, stays on your profile and is left out of its personal bests and every site-wide figure. The summary line shows the
matching run count (and on Cards, Relics and Events the modes counted). Each filter that differs from the
built-in default (the ascension Split columns layout aside) gets a removable pill under it (with the bar closed, on desktop only) and highlights the bar; the Runs
list's own filters (archetypes, played with, act reached) show as pills too.
Clear filters, beside the pills
and on a list the filters have emptied (where it also clears that page's search and chips), puts the current page's
filters back to the defaults and keeps your saved default. A Runs list with nothing in it shows no run.
Reset filters also clears the saved default in
that browser. Saving All builds includes future patches; a saved build selection with
no builds in common with another profile falls back to all of that profile's builds.
The filter bar's Filter set dropdown pins Default above saved presets.
It selects a matching preset as controls change, otherwise prompting to choose a preset.
Named presets are stored in this browser; Save as default remembers the current
selection for future visits. Copy filter link includes the selections and takes precedence
over the recipient's saved default; opening a link does not overwrite that default.
On a phone, the closed bar is a Filters button (with a count of the filters on and a button that clears them) beside the run count and the filter names; the Cards, Relics and Runs filter rows, the Events act chips and the Seeds Clear all sit inside it. On Seeds the card and relic searches share a row and You / All players is a menu beside the heading. Clearing keeps your search, and long names end with "+N more". The OP runs page has the same button between its search and sort, over its character, Solo / Multi and mode controls. The Favorites switches on Cards and Relics become menus beside the heading.
