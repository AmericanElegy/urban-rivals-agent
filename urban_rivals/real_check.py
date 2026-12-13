"""How the Advisor's choices compare with what real players did in the videos.

For every recorded round the engine replays (replays=True), rebuild the board,
ask the planner what it would play for each side (the responder sees the
lead card, as in the game), and compare with the real move:
  - card agreement (against the chance of agreeing at random),
  - how far its average bid is from the real bid,
  - whether rounds and matches went better when the real card was its pick.
The planner uses whatever value model is loaded (UR_AGENT_VALUE_MODEL),
so two models can be compared on the same real rounds.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from .engine import Player, State
from .recorder import row_effects
from .vision import Catalog, RecognitionError


def _cards(hand, day, catalog):
    return tuple(catalog.identify(c["name"], day, (c["power"], c["damage"], c["stars"])) for c in hand)


def row_state(row, which, hands, start=None, last_won=None):
    """The board "before" or "after" a recorded round. start: the match's
    round 1 "before" (abilities count the life and pillz lost since then)."""
    used = [tuple(u) for u in row["used"]]
    if which == "after":
        used = [u + (row["played"][i],) for i, u in enumerate(used)]
    won = last_won or [r.get("last_won") for r in row[which]]
    return State(tuple(Player(hands[i], r["life"], r["pillz"], used[i], won[i], row_effects(r),
                              start[i]["life"] if start else None, start[i]["pillz"] if start else None)
                       for i, r in enumerate(row[which])),
                 0 if row["we_led"] else 1, row["round"] + (which == "after"), row["day"])


def starts(rows):
    """{match: what both players began round 1 with}"""
    return {r["match"]: r["before"] for r in rows if r.get("type", "round") == "round" and r["round"] == 1}


def boards(rows, catalog=None):
    """(row, State) for each replayed round whose cards the catalog knows."""
    catalog = catalog or Catalog(allow_star_fallback=True)
    last_won = {}
    begin = starts(rows)
    out = []
    for row in sorted(rows, key=lambda r: (r["match"], r["round"])):
        key = row["match"]
        won = last_won.get(key, (None, None)) if row["round"] > 1 else (None, None)
        last_won[key] = tuple(a.get("last_won") for a in row["after"])
        if row.get("replays") is not True:
            continue
        try:
            hands = [_cards(h, row["day"], catalog) for h in row["hands"]]
            state = row_state(row, "before", hands, begin.get(key), won)
        except (RecognitionError, ValueError, KeyError):
            continue
        out.append((row, state))
    return out


def advisor_view(state, side, observed):
    """(card probabilities, expected bid, best card) of the planner for `side`."""
    from . import planner
    p = planner.plan(state, side, observed)
    cards = defaultdict(float)
    bid = 0.0
    for move, prob in zip(p.moves, p.probabilities):
        cards[move.card] += prob
        bid += prob * move.pillz
    return dict(cards), bid, max(cards, key=cards.get)


def check(rows, results=None) -> dict:
    results = results or {}
    total = defaultdict(lambda: [0, 0.0, 0.0, 0.0])     # n, agree, chance, |bid error|
    rounds = {True: [0, 0], False: [0, 0]}              # agreed? -> [rounds, won]
    per_match = defaultdict(lambda: [0, 0])              # side-0 [moves, agreed]
    skipped = 0
    for row, state in boards(rows):
        lead = state.leader
        for side in (lead, 1 - lead):
            observed = None if side == lead else row["played"][lead]
            try:
                cards, bid, best = advisor_view(state, side, observed)
            except ValueError:
                skipped += 1
                continue
            real = row["played"][side]
            agreed = real == best
            left = len(state.players[side].hand) - len(state.players[side].used)
            for key in ("all", f"round {row['round']}", "leader" if side == lead else "responder"):
                t = total[key]
                t[0] += 1; t[1] += agreed; t[2] += 1 / left; t[3] += abs(bid - row["pillz"][side])
            if row.get("winner") in (0, 1):
                rounds[agreed][0] += 1
                rounds[agreed][1] += row["winner"] == side
            if side == 0:
                per_match[row["match"]][0] += 1
                per_match[row["match"]][1] += agreed
    summary = {k: {"moves": n, "card_agreement": round(a / n, 3), "random_agreement": round(c / n, 3),
                   "mean_bid_gap": round(b / n, 2)} for k, (n, a, c, b) in sorted(total.items())}
    rate = lambda v: round(v[1] / v[0], 3) if v[0] else None
    out = {"by": summary, "skipped_moves": skipped,
           "round_win_when_card_agreed": {"rounds": rounds[True][0], "won": rate(rounds[True])},
           "round_win_when_card_differed": {"rounds": rounds[False][0], "won": rate(rounds[False])}}
    split = defaultdict(lambda: [0, 0])
    for match, (n, a) in per_match.items():
        res = results.get(match)
        if res not in ("victory", "defeat") or not n:
            continue
        group = "mostly agreed" if a / n >= .5 else "mostly differed"
        split[group][0] += 1
        split[group][1] += res == "victory"
    out["video_player_match_wins"] = {g: {"matches": v[0], "won": rate(v)} for g, v in split.items()}
    return out


def load(path):
    rows, results = [], {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") == "round":
            rows.append(entry)
        elif entry.get("type") == "result":
            results[entry["match"]] = entry.get("result")
    return rows, results
