"""The card reward screens of a run, for the pick model's training (infra/lambda/pick_model).

A port of the mod's replay rebuild (slay-my-stats-mod Probe/Replay.cs `Screens`): walk the run's
floors backwards from the final deck, undoing each floor's changes, so the deck on arriving at each
combat reward screen is known. A run whose log doesn't undo cleanly back to a starter deck is dropped
(None), since the decks in between can't be trusted. Keep the two in step: tests compare them."""

REWARD_FLOORS = {"monster", "elite", "boss"}
BASIC = 1  # the card table's rarity code for Basic (tools/pick_model/cards.py RARITIES)

# Each character trains only on runs since its last big card change: (major, minor, patch) of the
# first build that counts. Update this on a balance patch that reworks a character's cards.
CURRENT_BALANCE = {"FOOL": (0, 114, 0)}
DEFAULT_BALANCE = (0, 111, 0)


def _version(build):
    try:
        return tuple(int(part) for part in str(build).lstrip("vV").split("."))
    except ValueError:
        return None


def current(character, build) -> bool:
    """Whether a run of this build is since the character's last big card change."""
    version = _version(build)
    return version is not None and version >= CURRENT_BALANCE.get(character, DEFAULT_BALANCE)


def _card(card):
    return [card["id"], card.get("current_upgrade_level") or 0]


def run_screens(raw, cards):
    """The run's reward screens, or None: not a solo standard run, or the log doesn't undo to a
    starter deck. `cards` is the card table's `cards` map (rarity at index 1)."""
    players = raw.get("players") or []
    if len(players) != 1 or raw.get("game_mode", "standard") != "standard":
        return None
    player = players[0]
    deck = [_card(c) for c in player["deck"]]
    final_size = len(deck)
    points = []
    for act, floors in enumerate(raw["map_point_history"], 1):
        for point in floors:
            points.append((act, len(points) + 1, point))

    lost = False

    def take(card_id, level=None):
        nonlocal lost
        at = next((i for i, c in enumerate(deck) if c[0] == card_id and c[1] == level), -1) if level is not None else -1
        if at < 0:
            at = next((i for i, c in enumerate(deck) if c[0] == card_id), -1)
        if at < 0:
            lost = True
        else:
            del deck[at]

    def level_by(card_id, by):
        nonlocal lost
        at = next((i for i, c in enumerate(deck) if c[0] == card_id and (c[1] > 0 if by < 0 else True)), -1)
        if at < 0:
            lost = True
        else:
            deck[at][1] += by

    screens = []
    for act, floor, point in reversed(points):
        stats = (point.get("player_stats") or [None])[0]
        if not isinstance(stats, dict):
            continue
        for card_id in stats.get("downgraded_cards") or []:
            level_by(card_id, 1)
        for card_id in stats.get("upgraded_cards") or []:
            level_by(card_id, -1)
        for change in stats.get("cards_transformed") or []:
            final = _card(change["final_card"])
            take(final[0], final[1])
            deck.append(_card(change["original_card"]))
        for card in stats.get("cards_removed") or []:
            deck.append(_card(card))
        for card in stats.get("cards_gained") or []:
            gained = _card(card)
            take(gained[0], gained[1] if card.get("current_upgrade_level") is not None else None)
        choices = stats.get("card_choices")
        if not choices or (point.get("map_point_type") or "") not in REWARD_FLOORS:
            continue
        screens.append({"act": act, "floor": floor, "deck": [list(c) for c in deck],
                        "offered": [[*_card(c["card"]), bool(c["was_picked"])] for c in choices]})

    if lost or sum(1 for c in deck if (cards.get(c[0]) or [0, 0])[1] != BASIC) > 2:
        return None
    screens.reverse()
    return {"character": str(player["character"]).split(".")[-1], "ascension": raw.get("ascension") or 0,
            "build": raw.get("build_id"), "won": bool(raw.get("win")), "deck_size": final_size,
            "screens": screens}
