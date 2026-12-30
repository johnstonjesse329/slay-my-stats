# Rows the release data check could not judge

Made by `python tools/release_check_unjudged.py <full run log>`; do not edit by hand. Baseline from
2026-12-30 data, not individually reviewed. Each row's ceiling is in
`tools/release_data_check_accepted.json`. The ceilings are report only: a row not judged never fails
the check, which counts all of them as not proven and lists those over a ceiling.

Judged rows (rules listed here only): 6596030. Cannot judge: 115949. Differs: 538. Unexplained: 207344.

| Rule | Reason | Rows | Total rows | Class | Why |
| --- | --- | ---: | ---: | --- | --- |
| page_tables | `relic offers left out: shop, event and multiplayer chest floors (run, relic)` | 205696 | 3860476 | unexplained | Whole floors are skipped, including shop floors whose offers the run file may hold. |
| page_tables | `card offers left out: the card entered the deck with no reward row picking it (run, card)` | 70172 | 3860476 | cannot judge | The run file does not record whether this card was offered. |
| offers | `an event's fixed relic offer is not in the run file` | 13379 | 23747 | cannot judge | The run file does not record this offer. |
| page_run | `a card entered the deck unflagged on a floor with a card reward (run, figure)` | 6226 | 761578 | cannot judge | The run file does not record whether the card came from the reward screen. |
| help_taken | `the run file does not list what was taken on the map_pick screen` | 4044 | 7851 | cannot judge | The run file records no choice to compare for this screen. |
| log_damage | `HP left an enemy with no hit behind it, so only bounds hold` | 2204 | 5446 | cannot judge | The log records no hit for some lost HP, so there is no exact figure. A figure outside the bounds still fails. |
| log_damage | `a turn of the fight was taken back` | 2097 | 5446 | cannot judge | The log mixes the undone and the replayed turn, so it cannot say what happened. |
| log_plays | `a turn of the fight was taken back` | 2097 | 3929 | cannot judge | The log mixes the undone and the replayed turn, so it cannot say what happened. |
| log_taken | `a turn of the fight was taken back` | 2097 | 3919 | cannot judge | The log mixes the undone and the replayed turn, so it cannot say what happened. |
| log_support | `a turn of the fight was taken back` | 1921 | 2255 | cannot judge | The log mixes the undone and the replayed turn, so it cannot say what happened. |
| party_seats | `a multiplayer or Blitz shop records no relic purchases` | 1896 | 5150 | cannot judge | The run file records no purchases of this kind for this shop. |
| party_seats | `a multiplayer or Blitz shop records no potion purchases` | 1255 | 5150 | cannot judge | The run file records no purchases of this kind for this shop. |
| help_taken | `the run file holds no map coordinates, so the way taken is not compared` | 1101 | 7851 | cannot judge | The run file records no map coordinates. |
| help_taken | `a shop's verdict can rest on buys the row does not list` | 981 | 7851 | cannot judge | The row does not list every buy. A verdict that can be proven wrong still fails. |
| page_run | `a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases (run, figure)` | 684 | 761578 | cannot judge | The run file does not record which of these cards were bought. |
| help_taken | `the run file does not list what was taken on the event screen` | 676 | 7851 | unexplained | The code gives this both when the run file has no list and when the mod's choice is not in the list it has. |
| act_totals | `figures a missing run file could explain` | 624 | 648904 | cannot judge | A run file is gone, so the exact figure cannot be counted. A figure outside what that run could add still fails. |
| cards_in_turn | `no play in the log carries a play index` | 474 | 1998 | cannot judge | The log is an older format with no play index. |
| energy_in_turn | `the log is from before gained energy was recorded` | 471 | 1998 | cannot judge | The log is an older format with no gained energy. |
| floor_items | `a multiplayer or Blitz shop records no relic purchases` | 437 | 24102 | cannot judge | The run file records no purchases of this kind for this shop. |
| page_run | `a multiplayer or Blitz shop records no relic purchases (run, figure)` | 437 | 761578 | cannot judge | The run file records no purchases of this kind for this shop. |
| help_taken | `the run file does not list what was taken on the card_select screen` | 426 | 7851 | unexplained | The code gives this both when the run file has no list and when the mod's choice is not in the list it has. |
| page_run | `a multiplayer or Blitz shop records no potion purchases (run, figure)` | 394 | 761578 | cannot judge | The run file records no purchases of this kind for this shop. |
| card_since | `figures a missing run file could explain` | 392 | 120949 | cannot judge | A run file is gone, so the exact figure cannot be counted. A figure outside what that run could add still fails. |
| floor_items | `a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases` | 342 | 24102 | cannot judge | The run file does not record which of these cards were bought. |
| help_taken | `the run file does not list what was taken on the reward screen` | 290 | 7851 | unexplained | The code gives this both when the run file has no list and when the mod's choice is not in the list it has. |
| party_copies | `the two run files record part of the game differently` | 264 | 689 | differs | Two players' run files disagree. |
| page_ratings | `run held Fur Coat: which fights it halved comes from the mod's log (run)` | 254 | 51759 | unexplained | The rule does not read the mod's log, which may hold the answer. |
| event_totals | `figures a missing run file could explain` | 226 | 226055 | cannot judge | A run file is gone, so the exact figure cannot be counted. A figure outside what that run could add still fails. |
| floor_items | `a multiplayer or Blitz shop records no potion purchases` | 197 | 24102 | cannot judge | The run file records no purchases of this kind for this shop. |
| help_taken | `the run file does not list what was taken on the treasure screen` | 159 | 7851 | cannot judge | The run file records no choice to compare for this screen. |
| block_in_turn | `no seats` | 157 | 1993 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| cards_in_turn | `no seats` | 157 | 1998 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| energy_balance | `no seats` | 157 | 1543 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| energy_in_turn | `no seats` | 157 | 1998 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| log_records | `no seats` | 157 | 2083 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| peak_damage | `no seats` | 157 | 1995 | cannot judge | The log is an older format whose turns name no seat, so figures cannot be given to a player. |
| log_records | `a fight that could hold the record was cut off or had a turn taken back` | 123 | 2083 | cannot judge | The log of a fight that could hold the record is incomplete. A figure outside the possible bounds still fails. |
| page_partners | `favorite card offers: the card entered a deck with no reward row picking it (card)` | 119 | 9046 | cannot judge | The run file does not record whether this card was offered. |
| page_run | `the published figure differs from the run file, which the rule on that field reports (run, figure)` | 79 | 761578 | differs | The published figure differs from the run file. |
| log_plays | `the log lacks the start of one of the fight's turns` | 74 | 3929 | cannot judge | The log is missing the start of a turn. |
| party_seats | `a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases` | 41 | 5150 | cannot judge | The run file does not record which of these cards were bought. |
| act_maps | `the run was abandoned on a node the run file has no floor for` | 28 | 1923 | cannot judge | The run file has no floor for the node the run was abandoned on; the rest of the route matched. |
| floor_items | `a multiplayer or Blitz shop lists a card as both gained and unsold` | 28 | 24102 | differs | The run file's own lists conflict, and the published list is not compared. |
| log_damage | `the run file and the log disagree on how often the fight was met` | 28 | 5446 | differs | The run file and the log disagree. |
| log_plays | `the run file and the log disagree on how often the fight was met` | 28 | 3929 | differs | The run file and the log disagree. |
| log_taken | `the run file and the log disagree on how often the fight was met` | 28 | 3919 | differs | The run file and the log disagree. |
| offers | `a multiplayer or Blitz shop lists a card as both gained and unsold` | 28 | 23747 | differs | The run file's own lists conflict, and the published list is not compared. |
| fight_result | `the fight's node has a blank record for this player` | 27 | 22741 | cannot judge | The run file records nothing for this player on the fight. |
| fight_rows | `the fight's node has a blank record for this player` | 27 | 23736 | cannot judge | The run file records nothing for this player on the fight. |
| energy_gained | `figure left out of a fight with an undone turn` | 25 | 1387 | cannot judge | The site publishes no figure for this fight, so there is nothing to compare. |
| log_support | `the run file and the log disagree on how often the fight was met` | 25 | 2255 | differs | The run file and the log disagree. |
| block_in_turn | `record left out of a run with an undone turn` | 18 | 1993 | cannot judge | The site publishes no record here, so there is no figure to compare. |
| energy_balance | `energy rise, no other sign in the fight` | 18 | 1543 | differs | A turn's energy does not balance. |
| peak_damage | `the peak turn is in a fight with an undone turn` | 17 | 1995 | cannot judge | The log holds both the undone and the replayed turn, so no exact figure can be worked out. |
| game_values | `a number that is not a literal in the source` | 16 | 21342 | cannot judge | The game source holds no literal number here. |
| relics_afford | `shelf relic with no known price` | 16 | 19800 | cannot judge | Another mod's relic, whose price no source records. |
| offers | `the Fake Merchant's shelf is not saved whole` | 12 | 23747 | cannot judge | The run file does not save the whole shelf. |
| help_taken | `the run file does not list what was taken on the rest screen` | 10 | 7851 | cannot judge | The run file records no choice to compare for this screen. |
| log_damage | `the log stops before the fight ended` | 10 | 5446 | cannot judge | The log is missing the end of the fight. |
| log_plays | `the log stops before the fight ended` | 10 | 3929 | cannot judge | The log is missing the end of the fight. |
| log_taken | `the log stops before the fight ended` | 10 | 3919 | cannot judge | The log is missing the end of the fight. |
| showcase | `runs whose held or hit the log cannot judge, not required in the list` | 10 | 750 | cannot judge | The log cannot give this figure. |
| player_list | `figures a missing run file could explain` | 6 | 969 | cannot judge | A run file is gone, so the exact figure cannot be counted. A figure outside what that run could add still fails. |
| cards_in_turn | `record left out of a run with an undone turn` | 5 | 1998 | cannot judge | The site publishes no record here, so there is no figure to compare. |
| deck_history | `a card has no floor it was added on` | 5 | 23736 | cannot judge | The run file does not record the floor the card was added on. |
| fight_rows | `a card has no floor it was added on` | 5 | 23736 | cannot judge | The run file does not record the floor the card was added on. |
| page_overview | `published run with no run file for its player, left out` | 5 | 705487 | cannot judge | There is no run file for this player's published run. |
| page_ratings | `published run with no run file for its player, left out` | 5 | 51759 | cannot judge | There is no run file for this player's published run. |
| page_run | `published run with no run file for its player, left out` | 5 | 761578 | cannot judge | There is no run file for this player's published run. |
| page_tables | `published run with no run file for its player, left out` | 5 | 3860476 | cannot judge | There is no run file for this player's published run. |
| party_seats | `a multiplayer or Blitz shop lists a card as both gained and unsold` | 5 | 5150 | differs | The run file's own lists conflict, and the published list is not compared. |
| player_files | `a seed row whose run file is not here` | 5 | 27771 | cannot judge | The run file is gone. |
| potions_held | `a potion was used or thrown away with no recorded gain` | 5 | 22741 | cannot judge | The run file does not record how the potion was gained. |
| seed_file | `seed entries of runs whose run file is gone` | 5 | 259088 | cannot judge | The run file is gone. |
| page_run | `the run file does not say which of this shop's cards were paid for (run, figure)` | 4 | 761578 | cannot judge | The run file does not record which cards were paid for. |
| showcase | `rows of left-out runs or unjudgeable logs, kept as published` | 4 | 750 | cannot judge | The run is left out or its log cannot be read, so there is no figure to recount. |
| game_values | `no class of that name in the source` | 3 | 21342 | cannot judge | The game source has no class of this name. |
| player_files | `a month with a run whose run file is gone` | 3 | 27771 | cannot judge | The run file is gone. |
| act_maps | `the mod's recorded route is shorter than the act's floors` | 2 | 1923 | differs | The mod's route and the run file's floors disagree. |
| energy_in_turn | `the log records no turn's opening energy` | 2 | 1998 | cannot judge | The log has no opening energy for any turn. |
| floor_items | `the run file does not say which of this shop's cards were paid for` | 2 | 24102 | cannot judge | The run file does not record which cards were paid for. |
| game_values | `OnUpgrade holds a statement the patterns cannot read` | 2 | 21342 | cannot judge | The game source gives no readable value here. |
| game_values | `a price rule of an older build, which the source no longer holds` | 2 | 21342 | cannot judge | The current game source no longer holds this rule. |
| game_values | `type is worked out by code` | 2 | 21342 | cannot judge | The type is worked out by code, so the source holds no value for it. |
| help_taken | `the mod's choice is not among the run file's cards of the floor` | 2 | 7851 | differs | The mod's log and the run file disagree. |
| log_support | `the log stops before the fight ended` | 2 | 2255 | cannot judge | The log is missing the end of the fight. |
| party_copies | `the copies were saved at different moments: not two of one finished game` | 2 | 689 | differs | The two copies' end or clock differ. |
| party_seats | `the run file does not say which of this shop's cards were paid for` | 2 | 5150 | cannot judge | The run file does not record which cards were paid for. |
| card_rows | `a card flagged as picked that is not among the cards gained` | 1 | 19630 | differs | The run file's picked flag and its gained cards disagree. |
| energy_in_turn | `record left out of a run with an undone turn` | 1 | 1998 | cannot judge | The site publishes no record here, so there is no figure to compare. |
| field_coverage | `15 page figures are not wholly compared (registry.json, figures)` | 1 | 1295 | unexplained | No rule compares these yet, which is not the same as having nothing to compare against. |
| field_coverage | `5 published fields are not wholly compared (registry.json, open)` | 1 | 1295 | unexplained | No rule compares these yet, which is not the same as having nothing to compare against. |
| field_coverage | `registry entry matches nothing published: mod/advice:hungry.*.enough` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/advice:needs.{block,damage,draw,stars}[]` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/advice:numbers.*` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/advice:solves.v` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/advice:{v,rev,multiTarget[]}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:card.{base,trees[][][]}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:cards.*[]` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:gate.*.{pick,skip}[]` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:prior.tables.{p_card,p_card_act,p_card_fit}.*[]` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:prior.{base,m}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:skip.{base,trees[][][]}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:sure.{pick,skip}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:tierRight.*.*[]` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:tiers.likely` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/picks:{bar,basic,built,minScreens,rare,runs,v}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: mod/synergy:v` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: run:relicRolls[].{floor,got[]}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| field_coverage | `registry entry matches nothing published: run:relicRolls[].{round,blitz,votes[],rolls[].relic,rolls[].who[]}` | 1 | 1295 | cannot judge | Nothing published matches this entry, so there is no figure to compare. |
| game_values | `a printed number that may be one the source works out` | 1 | 21342 | cannot judge | The number is worked out by code, so the source holds no value for it. |
| game_values | `a relic whose price the patterns cannot read` | 1 | 21342 | cannot judge | The game source gives no readable price for this relic. |
| game_values | `made from v0.114.0, while the source is v0.115.0` | 1 | 21342 | cannot judge | The data is from a game version whose source is not the one on hand. |
| offers | `the run file does not say which of this shop's cards were paid for` | 1 | 23747 | cannot judge | The run file does not record which cards were paid for. |
