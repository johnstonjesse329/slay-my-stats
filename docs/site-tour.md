# What the site does

A tour of the pages and features. Back to the [README](../README.md).

Your profile lives at `/u/<name>`, named after your Steam name, and anyone can
find it on the Players page.

**Home page:** "Newest OP runs" shows the latest OP wins as tiles (swipe sideways on a phone). "Standout wins from
the last 30 days" has record tables with a switch for All runs, Solo or Multiplayer. The tables show Standard and
Dread runs; when there are Daily, Blitz or Custom wins, a second switch beside it shows each of those on its own. On the OP runs page, and on a Players
search that finds nobody, a **Clear filters** button puts the search and filters back to their defaults.
On a phone, Prev and Next stay at the bottom of the screen while a paged list is on it.

**Hall of Fame:** `/hall-of-fame` lists the top 10 runs per record. Decks: biggest and smallest winning deck. Wins: fastest win and every win with no damage taken from the final boss. Fights (from fights the mod logged): most damage in a turn, biggest card hit, most Block, cards played and energy in a turn. Win streaks: the longest A10 and Dread win streaks, one streak per player for their solo runs and one for their multiplayer runs (losses reset it, streaks under 2 are left out). Last, the players with an A10 win on every character. Two controls, Players (All runs, Solo, Multiplayer) and Game mode (All, Standard, Dread), set every record table, the flawless list and the streaks. The A10 on every character list follows Players only: Solo and Multiplayer each ask for a win on every character in those runs alone. A Jump to bar links the five sections. The records count Standard and Dread wins, leaving out custom-run modifiers and auto-play mods; the streaks count runs with modifiers too, as the profile's ascension tracker does. Rebuilt nightly. A run with no logged figure (no mod, or an older mod) is left out of that record.

**Overview:** a sticky "Jump to" bar under the filter bar (like the run page's) scrolls to each section, and the one in view is marked; totals, the ascension tracker (each character's highest win, the game's Dread gem past A10; its header counts the characters with an A10 win and a Dread win, solo and multiplayer, and the longest A10 and Dread win streaks), then a table of each character's win rates and records, including the share of runs that died to the Act 1, Act 2 and final boss (a Boss win % table lower down has an Act 1 / Act 2 / Final switch). Right under the run statistics, "Wins and drafting help" shows, for each character with a run from a mod version that offers suggestions, three plots over its run number from its first to its last such run: the suggestions asked for in each run (a dot per run, 0 when none was asked; runs without the mod are left out; each character's plot scales to its own most-asked run) with a line of the average over its last 10 such runs from the tenth on (a run with a screen whose ask was not recorded keeps its dot, counting confirmed asks only, and stays out of the average), the win % of the last 20 runs, and a step line of the highest ascension won so far (A0 to A10; a character with a Dread win has the line step up to a level well above A10 that is labelled with the Dread gem; all of its history, before any filter; hover or tap a rise for the run it was first won on). Each plot's label carries its current value (the latest average, the latest 20-run win %, the highest ascension won). Each character's three plots open large together with the button beside its name.

![Overview tab of a player profile](../images/site-overview.png)

On phones, Events cards fold to summaries, with an Expand all button. The Overview's longer sections start open, and you can fold them. The ascension tracker is one row per character there: tap a row for the rest.

**Run records:** on a run whose mod sent its event log, the run page lists its largest numbers. Peak damage in a turn counts everything you caused (your own hits, your pet, Poison, Doom and the like), with a line under it saying what the turn was made of when it was not all your own hits.

**Runs:** every run in a list, with its character, ascension, the party's character heads (one head when solo, and on a phone the word Solo or Multi, since four heads don't fit there), result, floor, reading and date (on a phone, a line naming the open run stays on screen above the Jump to bar); pick one to see its path (a floor lists every card that joined your deck there, relic and event cards too), fights, its deck and relics floor by floor, and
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
**Played with** above the list (inside **Filters** on a phone) narrows it to the runs with the
players you pick (see [Co-op links](architecture.md#co-op-links)). A seed you played more than once numbers its attempts: a "#2" by
the character in the list, the start time in place of the date for attempts on the same day, and "Attempt 2 of 3" in
the run's header with links to the others.

A run and each of its acts are rated Hype, Mid or Rough against the average win on the same fights. In a lost
run, the fight you did not survive on the final floor counts only if it lowers the rating: its damage counts, and
its turns are read as the winners' own, so it earns nothing for speed. Dying never raises a rating. The act card
shows that fight's icon with a red cross, and hovering or tapping it says whether it counted. A fight you got
through counts like any other, even if an event killed you later or you abandoned after taking the rewards.

![Runs tab showing a run's rating and Floor charts](../images/site-run-detail.png)

**Cards:** each character's most-picked, best win rate and most-bought card of each rarity, yours beside every player's, then pick and win rates for every card. A Rewards / Shops switch picks which offers the table counts: card rewards from fights, events and Ancients, or shop cards you could afford, as buy rate and win rates bought and unbought. Cards and Relics work the same way: both tables open sorted by Offered and start with the same four figures (Offered, Pick rate, Win % picked, Win % skipped, which reads "never" when an item was never skipped), with You / All players side by side on windows wider than 900px and one at a time below that (the sort stays on the same figure; sorting all players' rates puts items with under 50 offers last). Sorting all players' rates puts cards with under 50 offers last. The favorites' Most picked counts rewards only. Tapping or hovering a card in the table also shows the game versions and number of runs behind its row.

**Relics:** the same favorites for relics, then a table with your runs beside all players'. After the four shared figures it adds Picked, Obtained and Win % obtained. Obtained is every time you got a relic during a run. Offered and picked only count the ones you had a choice on. A Rarity filter narrows the table. Phones and tablets show one of You / All players at a time.

**Partners:** `/u/<name>#partners` lists the groups you play in (2 or 3 other players seen together) and each single partner, by runs together with their wins and losses. A tile opens the team view (`#partners/<a>+<b>+<c>`, 1 to 3 other players; a single `#partners/<name>` link still works): the runs together, one column per player in a table of records (Hype and OP runs, biggest damage and block turn, most damage and block given to teammates in a turn, most debuffs and cards given in a fight, relics, elites, deck size, copies of one card, flawless boss kills, and each player's rock paper scissors rolls on multiplayer relics, won and lost, from runs whose mod logged the chests) each linking to that player's run (the roll counts link to none), a lineups table (characters per player, wins and losses), and each player's favorite multiplayer cards and synergies. A toggle limits it to games with exactly this group. A run counts only when every player's copy exists and their own links point back; one line under the table says Hype and OP only count rated runs and that turn, teammate and debuff records only count runs the mod tracked. `js/partners.js`; the matching and record math are tested by `tools/test_partners.py`.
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
On phones the controls sit in one row, and **Filters** opens the rest. Its number shows how many filters are on, and ✕ clears them but keeps the search. You / All players and the Favorites views on Cards and Relics are segmented switches, each on its own row, and the Players sort is a menu.
