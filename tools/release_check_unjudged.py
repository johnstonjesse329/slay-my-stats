"""The rows the release data check could not judge, classed by what the rule's code does with them.

  python tools/release_check_unjudged.py <full run log>            writes docs/release-check-unjudged.md
  python tools/release_check_unjudged.py <full run log> --entries  also rewrites the "unjudged" list in
      tools/release_data_check_accepted.json (only for an empty list: the baseline is written once)

A "cannot judge" row has nothing to compare it against. A "differs" or "unexplained" one gets an entry marked
"open": true, capped at the measured level. The ceilings are report only: the check counts every row not judged as
not proven, and lists those over a ceiling or with no entry without failing. One not in CLASSES is "unexplained". A ceiling is only ever lowered; raising one needs a "raised because" field."""
import argparse
import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = ROOT / "tools" / "release_data_check_accepted.json"
DOC = ROOT / "docs" / "release-check-unjudged.md"
CANNOT, DIFFERS, UNEXPLAINED = "cannot judge", "differs", "unexplained"
BASELINE = "Measured baseline from 2026-12-30 data, not individually reviewed."
LINE = re.compile(r"^(?:FAILED, )?not judged, [^,]+(?:, [^,]*?rows)?, "
                  r"(\w+): (.*): (\d+) of (\d+) rows \([\d.]+%\)$")

# (pattern the whole reason must match, class, why in plain words)
CLASSES = [(re.compile(pattern), kind, why) for pattern, kind, why in [
    ("no seats", CANNOT, "The log is an older format whose turns name no seat, so figures cannot be given to a player."),
    ("record left out of a run with an undone turn", CANNOT, "The site publishes no record here, so there is no figure to compare."),
    ("figure left out of a fight with an undone turn", CANNOT, "The site publishes no figure for this fight, so there is nothing to compare."),
    ("the peak turn is in a fight with an undone turn", CANNOT, "The log holds both the undone and the replayed turn, so no exact figure can be worked out."),
    ("no play in the log carries a play index", CANNOT, "The log is an older format with no play index."),
    ("the log is from before gained energy was recorded", CANNOT, "The log is an older format with no gained energy."),
    ("the log records no turn's opening energy", CANNOT, "The log has no opening energy for any turn."),
    ("a turn of the fight was taken back", CANNOT, "The log mixes the undone and the replayed turn, so it cannot say what happened."),
    ("the log stops before the fight ended", CANNOT, "The log is missing the end of the fight."),
    ("the log lacks the start of one of the fight's turns", CANNOT, "The log is missing the start of a turn."),
    ("a fight that could hold the record was cut off or had a turn taken back", CANNOT, "The log of a fight that could hold the record is incomplete. A figure outside the possible bounds still fails."),
    ("HP left an enemy with no hit behind it, so only bounds hold", CANNOT, "The log records no hit for some lost HP, so there is no exact figure. A figure outside the bounds still fails."),
    ("the fight's node has a blank record for this player", CANNOT, "The run file records nothing for this player on the fight."),
    ("a card has no floor it was added on", CANNOT, "The run file does not record the floor the card was added on."),
    ("the run was abandoned on a node the run file has no floor for", CANNOT, "The run file has no floor for the node the run was abandoned on; the rest of the route matched."),
    ("figures a missing run file could explain", CANNOT, "A run file is gone, so the exact figure cannot be counted. A figure outside what that run could add still fails."),
    (r"a multiplayer or Blitz shop records no (potion|relic) purchases( \(run, figure\))?", CANNOT, "The run file records no purchases of this kind for this shop."),
    (r"a multiplayer or Blitz shop lists cards as picked: the file cannot tell them from purchases( \(run, figure\))?", CANNOT, "The run file does not record which of these cards were bought."),
    (r"the run file does not say which of this shop's cards were paid for( \(run, figure\))?", CANNOT, "The run file does not record which cards were paid for."),
    ("an event's fixed relic offer is not in the run file", CANNOT, "The run file does not record this offer."),
    ("the Fake Merchant's shelf is not saved whole", CANNOT, "The run file does not save the whole shelf."),
    ("a potion was used or thrown away with no recorded gain", CANNOT, "The run file does not record how the potion was gained."),
    ("shelf relic with no known price", CANNOT, "Another mod's relic, whose price no source records."),
    ("OnUpgrade holds a statement the patterns cannot read", CANNOT, "The game source gives no readable value here."),
    ("a number that is not a literal in the source", CANNOT, "The game source holds no literal number here."),
    ("a price rule of an older build, which the source no longer holds", CANNOT, "The current game source no longer holds this rule."),
    ("a printed number that may be one the source works out", CANNOT, "The number is worked out by code, so the source holds no value for it."),
    ("a relic whose price the patterns cannot read", CANNOT, "The game source gives no readable price for this relic."),
    (r"made from v[\d.]+, while the source is v[\d.]+", CANNOT, "The data is from a game version whose source is not the one on hand."),
    ("no class of that name in the source", CANNOT, "The game source has no class of this name."),
    ("type is worked out by code", CANNOT, "The type is worked out by code, so the source holds no value for it."),
    ("a shop's verdict can rest on buys the row does not list", CANNOT, "The row does not list every buy. A verdict that can be proven wrong still fails."),
    ("the run file does not list what was taken on the (map_pick|rest|treasure) screen", CANNOT, "The run file records no choice to compare for this screen."),
    ("the run file holds no map coordinates, so the way taken is not compared", CANNOT, "The run file records no map coordinates."),
    ("published run with no run file for its player, left out", CANNOT, "There is no run file for this player's published run."),
    (r"seed entries of runs whose run file is gone|a month with a run whose run file is gone|a seed row whose run file is not here", CANNOT, "The run file is gone."),
    ("rows of left-out runs or unjudgeable logs, kept as published", CANNOT, "The run is left out or its log cannot be read, so there is no figure to recount."),
    ("runs whose held or hit the log cannot judge, not required in the list", CANNOT, "The log cannot give this figure."),
    (r"favorite card offers: the card entered a deck with no reward row picking it \(card\)", CANNOT, "The run file does not record whether this card was offered."),
    (r"card offers left out: the card entered the deck with no reward row picking it \(run, card\)", CANNOT, "The run file does not record whether this card was offered."),
    (r"a card entered the deck unflagged on a floor with a card reward \(run, figure\)", CANNOT, "The run file does not record whether the card came from the reward screen."),
    ("registry entry matches nothing published: .+", CANNOT, "Nothing published matches this entry, so there is no figure to compare."),

    ("the mod's recorded route is shorter than the act's floors", DIFFERS, "The mod's route and the run file's floors disagree."),
    ("a card flagged as picked that is not among the cards gained", DIFFERS, "The run file's picked flag and its gained cards disagree."),
    ("a multiplayer or Blitz shop lists a card as both gained and unsold", DIFFERS, "The run file's own lists conflict, and the published list is not compared."),
    ("the run file and the log disagree on how often the fight was met", DIFFERS, "The run file and the log disagree."),
    ("the two run files record part of the game differently", DIFFERS, "Two players' run files disagree."),
    (r"the published figure differs from the run file, which the rule on that field reports \(run, figure\)", DIFFERS, "The published figure differs from the run file."),
    ("the mod's choice is not among the run file's cards of the floor", DIFFERS, "The mod's log and the run file disagree."),
    ("energy rise, no other sign in the fight", DIFFERS, "A turn's energy does not balance."),
    ("the copies were saved at different moments: not two of one finished game", DIFFERS, "The two copies' end or clock differ."),

    ("the run file does not list what was taken on the (card_select|event|reward) screen", UNEXPLAINED, "The code gives this both when the run file has no list and when the mod's choice is not in the list it has."),
    (r"relic offers left out: shop, event and multiplayer chest floors \(run, relic\)", UNEXPLAINED, "Whole floors are skipped, including shop floors whose offers the run file may hold."),
    (r"run held Fur Coat: which fights it halved comes from the mod's log \(run\)", UNEXPLAINED, "The rule does not read the mod's log, which may hold the answer."),
    (r"\d+ (published fields|page figures) are not wholly compared .+", UNEXPLAINED, "No rule compares these yet, which is not the same as having nothing to compare against."),
]]


def classify(why: str) -> tuple:
    """(class, why it cannot be judged) of a reason as the check prints it."""
    return next(((kind, words) for pattern, kind, words in CLASSES if pattern.fullmatch(why)),
                (UNEXPLAINED, "Not traced in the code."))


def read_log(text: str) -> list:
    """[(rule, reason, rows, total rows)] of a run's output, biggest first."""
    found = []
    for line in text.splitlines():
        if line.startswith(("FAILED, not judged", "not judged, ")):
            m = LINE.match(line)
            if not m:
                raise ValueError(f"cannot read: {line}")
            found.append((m[1], m[2], int(m[3]), int(m[4])))
    return sorted(found, key=lambda x: (-x[2], x[0], x[1]))


def entry(rule: str, why: str, rows: int, total: int) -> dict:
    if rows < 50:
        limit = {"rows": rows + 10}
        words = f"Limit: at most {rows + 10} rows"
    else:
        now = rows / total
        share = math.floor(min(1, now + max(0.005, now / 4)) * 100000) / 100000
        limit = {"share": share}
        words = f"Limit: at most {share * 100:.3f}% of the rule's rows"
    reason = f"{classify(why)[1]} {words}; {rows} of {total} were measured. {BASELINE}"
    return {"rule": rule, "unjudged": why, **limit, "reason": reason}


OPEN_WHY = {DIFFERS: "compared and differs, not yet explained which side is right",
            UNEXPLAINED: "unexplained why it cannot be judged"}


def open_entry(rule: str, why: str, rows: int, total: int) -> dict:
    """The measured share plus 1% of itself; under 50 rows also the count plus 2, as one new row moves the share."""
    now = rows / total
    limit = {"rows": rows + 2} if rows < 50 else {}
    limit["share"] = math.ceil(min(1, now * 1.01) * 100000) / 100000
    reason = f"{OPEN_WHY[classify(why)[0]]} ({rows} of {total} rows measured 2026-12-30)"
    return {"rule": rule, "unjudged": why, "open": True, **limit, "reason": reason}


def raised(old: list, new: list) -> list:
    """The (rule, reason) whose ceiling is higher than in `old` with no new "raised because". An `old` with no
    entries at all is before the baseline."""
    before = {(e["rule"], e["unjudged"]): e for e in old}
    out = []
    for e in new:
        was = before.get((e["rule"], e["unjudged"]))
        higher = bool(old) if was is None else any(k not in was or e[k] > was[k] for k in ("rows", "share") if k in e)
        because = e.get("raised because")
        if higher and not (because and because != (was or {}).get("raised because")):
            out.append((e["rule"], e["unjudged"]))
    return out


def document(found: list) -> str:
    totals = {kind: sum(x[2] for x in found if classify(x[1])[0] == kind) for kind in (CANNOT, DIFFERS, UNEXPLAINED)}
    judged = {rule: total - sum(x[2] for x in found if x[0] == rule) for rule, _, _, total in found}
    lines = ["# Rows the release data check could not judge", "",
             "Made by `python tools/release_check_unjudged.py <full run log>`; do not edit by hand. Baseline from",
             "2026-12-30 data, not individually reviewed. Each row's ceiling is in",
             "`tools/release_data_check_accepted.json`. The ceilings are report only: a row not judged never fails",
             "the check, which counts all of them as not proven and lists those over a ceiling.", "",
             f"Judged rows (rules listed here only): {sum(judged.values())}. Cannot judge: {totals[CANNOT]}. "
             f"Differs: {totals[DIFFERS]}. Unexplained: {totals[UNEXPLAINED]}.", "",
             "| Rule | Reason | Rows | Total rows | Class | Why |", "| --- | --- | ---: | ---: | --- | --- |"]
    for rule, why, rows, total in found:
        kind, words = classify(why)
        cell = why.replace("|", "\\|")
        lines.append(f"| {rule} | `{cell}` | {rows} | {total} | {kind} | {words} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="List and class the rows not judged")
    ap.add_argument("log", type=Path)
    ap.add_argument("--entries", action="store_true")
    args = ap.parse_args()
    found = read_log(args.log.read_text(encoding="utf-8"))
    DOC.write_bytes(document(found).encode("utf-8"))
    for kind in (CANNOT, DIFFERS, UNEXPLAINED):
        mine = [x for x in found if classify(x[1])[0] == kind]
        print(f"{kind}: {len(mine)} reasons, {sum(x[2] for x in mine)} rows")
    if args.entries:
        text = ACCEPTED.read_text(encoding="utf-8")
        if json.loads(text)["unjudged"]:
            raise SystemExit('the "unjudged" list is not empty: lower entries by hand')
        body = ",\n".join("  " + json.dumps((entry if classify(x[1])[0] == CANNOT else open_entry)(*x)) for x in found)
        ACCEPTED.write_bytes(text.replace('"unjudged": []', f'"unjudged": [\n{body}\n ]').encode("utf-8"))


if __name__ == "__main__":
    main()
