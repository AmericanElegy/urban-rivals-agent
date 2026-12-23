"""How a deck does against the hands real opponents brought, and which card to change.

Two measures, because neither is enough alone:
  - the round 1 win chance. With the round-1 network installed it is the
    solver's (`rank`). On 1,138 recorded matches it rates a matchup well (best
    fifth won 89%, worst 58%), but that comes from the opponent's hand and how
    the two meet: our own hand's strength counted for only .37 (+-.34) of what
    it claims, and whole decks' ratings did not follow their records at all
    (r = .03, 77 decks). The old value model is no better there, and still does
    the card and clan tables. The best of many tries is partly luck;
  - whole matches, the Advisor playing both seats, old deck and changed deck
    dealt the same cards against opponents the search never saw. Only a swap
    that also wins here is worth suggesting.
50% means as strong as the average deck the recorded players met.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from itertools import combinations
import math
import os
import random
import re
import zlib

from .decks import EFC_STARS, SIZE, first_hands, from_hands
from .engine import Card, Player, State
from .star_catalog import StarCatalog

LIFE, PILLZ = 14, 12
HANDS = list(combinations(range(SIZE), 4))


def parse_deck(text: str, catalog: StarCatalog) -> list[Card]:
    """Cards from "X-0DUS 4, Dr Sheleto 2, ..." (name, then stars)."""
    cards = []
    for part in re.split(r"[,\n;]", text):
        part = part.strip()
        if not part:
            continue
        found = re.fullmatch(r"(.+?)\s+(\d)\s*(?:\*|stars?)?", part)
        if not found:
            raise ValueError(f"Write each card as name and stars, like 'X-0DUS 4': {part!r}")
        name, stars = found[1], int(found[2])
        levels = [e for e in catalog.evolutions(name) if e.level == stars]
        if not levels:
            have = sorted({e.level for e in catalog.evolutions(name)})
            raise ValueError(f"No {name} with {stars} stars" + (f" (it has {have})" if have else ": unknown card"))
        cards.append(levels[-1].card)
    check_deck(cards)
    return cards


def check_deck(cards) -> None:
    if len(cards) != SIZE or len({c.name for c in cards}) != SIZE:
        raise ValueError(f"A deck is {SIZE} different cards; this has {len({c.name for c in cards})}")


def live_deck(rows: list[dict], catalog: StarCatalog) -> tuple[list[Card], int] | None:
    """The deck of the player's latest live matches, and the matches it was seen in."""
    hands = first_hands(rows, live=True).get("", [])
    decks = from_hands("", hands) if hands else []
    if not decks:
        return None
    last = hands[-1][0]
    deck = next(d for d in decks if last in d.matches)
    if not deck.complete:
        # Too few matches with the new deck: the last one seen in full.
        full = [d for d in decks if d.complete]
        if not full:
            return None
        deck = full[-1]
    return parse_deck(", ".join(f"{n} {s}" for n, (s, _) in deck.cards.items()), catalog), len(deck.matches)


def opponents(rows: list[dict], catalog: StarCatalog) -> list[tuple[Card, ...]]:
    """One hand per recorded EFC opponent whose four cards are all understood."""
    seen, out = set(), []
    for row in rows:
        if row.get("type") != "round" or row["match"] in seen or "Tournament" in (row.get("source") or ""):
            continue
        seen.add(row["match"])
        hand = row["hands"][1]
        evos = [catalog.resolve(c["name"], c["stars"], c["power"], c["damage"]) for c in hand]
        if len(evos) == 4 and len({c["name"] for c in hand}) == 4 and all(
                e and (e.power, e.damage) == (c["power"], c["damage"]) and e.ability_parsed and e.bonus_parsed
                for e, c in zip(evos, hand)):
            out.append(tuple(e.card for e in evos))
    return out


def split(hands: list, share: int = 3) -> tuple[list, list]:
    """Opponents to search with, and opponents kept back for the matches."""
    key = lambda h: zlib.crc32(" ".join(sorted(f"{c.name}{c.stars}" for c in h)).encode()) % share == 0
    return [h for h in hands if not key(h)], [h for h in hands if key(h)]


class Scorer:
    """The value model's round 1 win chance for many pairs of hands at once."""

    def __init__(self, model, foes: list):
        import numpy as np
        from .value_model import CARD_WIDTH, GLOBAL_WIDTH, _player_cards
        self.np, self.model, self.cards_of = np, model, _player_cards
        half = 4 * CARD_WIDTH
        w, b = model.layers[0]
        scale = np.where(model.constant, 0, 1 / model.std)
        self._w = [(w * scale[:, None])[part] for part in (
            slice(0, GLOBAL_WIDTH), slice(GLOBAL_WIDTH, GLOBAL_WIDTH + half), slice(GLOBAL_WIDTH + half, None))]
        rest = b - (model.mean * scale) @ w
        from .value_model import features
        hand = foes[0]
        self._start = []
        for leader in (0, 1):
            for day in (False, True):
                state = State(tuple(Player(hand, LIFE, PILLZ, start_life=LIFE, start_pillz=PILLZ) for _ in range(2)),
                              leader=leader, day=day)
                top = np.asarray(features(state)[:GLOBAL_WIDTH], dtype=np.float32)
                self._start.append(top @ self._w[0] + rest)
        self._foes = np.asarray([self._cards(h) for h in foes], dtype=np.float32) @ self._w[2]

    def _cards(self, hand):
        return self.cards_of(Player(tuple(hand), LIFE, PILLZ))

    def hands(self, hands: list):
        """Win chance of each hand (rows) against each opponent (columns)."""
        np = self.np
        mine = np.asarray([self._cards(h) for h in hands], dtype=np.float32) @ self._w[1]
        base = mine[:, None, :] + self._foes[None, :, :]
        total = np.zeros(base.shape[:2], dtype=np.float32)
        for start in self._start:
            x = np.maximum(base + start, 0).reshape(-1, base.shape[2])
            for i, (w, b) in enumerate(self.model.layers[1:], 1):
                x = x @ w + b
                if i < len(self.model.layers) - 1:
                    x = np.maximum(x, 0)
            total += (1 / (1 + np.exp(-np.clip(x[:, 0], -30, 30)))).reshape(total.shape)
        return total / len(self._start)

    def deck(self, cards: list):
        return self.hands([[cards[i] for i in h] for h in HANDS])


def card_worth(table, cards) -> list[tuple[Card, float]]:
    """Each card, and how much better hands with it are than hands without it."""
    by_hand = table.mean(axis=1)
    out = []
    for i, card in enumerate(cards):
        has = [i in h for h in HANDS]
        out.append((card, float(by_hand[has].mean() - by_hand[[not x for x in has]].mean())))
    return sorted(out, key=lambda x: x[1])


def by_clan(table, foes, at_least: int = 15) -> list[tuple[str, int, float]]:
    """Win chance against hands with at least two cards of each clan."""
    chance = table.mean(axis=0)
    out = []
    for clan in sorted({c.clan for h in foes for c in h}):
        has = [sum(c.clan == clan for c in h) >= 2 for h in foes]
        if clan != "Oculus" and sum(has) >= at_least:
            out.append((clan, sum(has), float(chance[has].mean())))
    return sorted(out, key=lambda x: x[2])


def played_cards(rows: list[dict], catalog: StarCatalog, at_least: int = 2) -> list[Card]:
    """Card levels that real players brought in at least `at_least` matches."""
    seen: dict[tuple, set] = {}
    for row in rows:
        if row.get("type") == "round" and "Tournament" not in (row.get("source") or ""):
            for side, hand in enumerate(row["hands"]):
                for c in hand:
                    seen.setdefault((c["name"], c["stars"]), set()).add(row["match"])
    out = []
    for (name, stars), matches in sorted(seen.items()):
        evo = next((e for e in reversed(catalog.evolutions(name)) if e.level == stars and e.name == name), None)
        if evo and len(matches) >= at_least and evo.ability_parsed and evo.bonus_parsed:
            out.append(evo.card)
    return out


def options(cards: list, pool: list[Card], cap: int = EFC_STARS) -> list[tuple[int, Card]]:
    """Single changes that keep the deck's clans and the star cap: (position, new card)."""
    clans, names = {c.clan for c in cards} | {"Oculus"}, {c.name for c in cards}
    leaders = any(c.clan == "Leader" for c in cards)
    total = sum(c.stars for c in cards)
    # Same total, or fill up a deck that is below the cap.
    return [(i, new) for i, old in enumerate(cards) for new in pool
            if new.name not in names and new.clan in clans and not (new.clan == "Leader" and leaders)
            and old.stars <= new.stars <= old.stars + cap - total]


def varied(found: list[tuple], top: int) -> list[tuple]:
    """The best (gain, position, new card): one idea per card added and two per
    card removed, so the list isn't one swap five times."""
    out, added, removed = [], set(), Counter()
    for gain, i, new in sorted(found, key=lambda x: (-x[0], x[2].name)):
        if gain <= 0 or len(out) == top:
            break
        if new.name not in added and removed[i] < 2:
            out.append((gain, i, new))
            added.add(new.name)
            removed[i] += 1
    return out


def solved_swaps(cards: list, pool: list[Card], foes: list, top: int = 5, workers: int | None = None,
                 deals: tuple[int, int] = (60, 240)) -> list[tuple]:
    """Best single changes by `rank`: every one on a few deals, then the best
    20 on other deals, so a lucky first look doesn't count."""
    with_swap = lambda found: [cards[:i] + [new] + cards[i + 1:] for i, new in found]
    found = options(cards, pool)
    for k, (n, keep) in enumerate(zip(deals, (20, len(found)))):
        if not found:
            return []
        gains = rank([cards] + with_swap(found), foes, n, seed=31 + k, workers=workers)[1:]
        best = sorted(zip(gains, found), key=lambda x: -x[0]["gain"])[:keep]
        found = [f for _, f in best]
    return varied([(g["gain"], i, new) for g, (i, new) in best], top)


def swaps(scorer: Scorer, cards: list, pool: list[Card], cap: int = EFC_STARS, top: int = 5) -> list[tuple]:
    """Best single changes by the old value model: (gain, position, new card)."""
    table = scorer.deck(cards)
    base = float(table.mean())
    found = []
    for i, new in options(cards, pool, cap):
        deck = cards[:i] + [new] + cards[i + 1:]
        others = [h for h in HANDS if i in h]
        same = float(table[[i not in h for h in HANDS]].mean())
        score = (float(scorer.hands([[deck[k] for k in h] for h in others]).mean()) + same) / 2
        found.append((score - base, i, new))
    return varied(found, top)


def _match(rng: random.Random, state: State) -> float:
    from .selfplay import _final, planned_move
    from .engine import resolve
    while not state.terminal:
        lead = state.leader
        moves = [None, None]
        moves[lead] = planned_move(rng, state, lead, None)
        moves[1 - lead] = planned_move(rng, state, 1 - lead, moves[lead].card)
        state = resolve(state, moves[0], moves[1])
    return _final(state)


def _deal(args):
    """The same deal for every deck: same places in the deck, same opponent."""
    seed, decks, foes = args
    rng = random.Random(seed)
    spots, foe = rng.sample(range(SIZE), 4), rng.choice(foes)
    leader, day = rng.randrange(2), rng.random() < .5
    changed: dict[tuple, float | None] = {}
    out = []
    for deck in decks:
        hand = tuple(deck[i] for i in spots)
        if hand not in changed:     # decks that differ in a card not dealt play the same match
            try:
                changed[hand] = _match(random.Random(seed + 1), State(
                    (Player(hand, LIFE, PILLZ, start_life=LIFE, start_pillz=PILLZ),
                     Player(foe, LIFE, PILLZ, start_life=LIFE, start_pillz=PILLZ)), leader=leader, day=day))
            except ValueError:
                changed[hand] = None
        out.append(changed[hand])
    return None if None in out else out


def play(decks: list, foes: list, deals: int = 400, seed: int = 5, workers: int | None = None) -> list[dict]:
    """Whole matches with every deck on the same deals. The first deck is the
    yardstick: `gain` and its 95% interval are over the paired differences."""
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    jobs = [(seed * 1_000_003 + i, decks, foes) for i in range(deals)]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        rows = [r for r in pool.map(_deal, jobs, chunksize=2) if r is not None]
    n = len(rows)

    def spread(values):
        mean = sum(values) / n
        return mean, 1.96 * (sum((v - mean) ** 2 for v in values) / max(1, n - 1) / n) ** .5

    out = []
    for k in range(len(decks)):
        won, ci = spread([r[k] for r in rows]) if n else (math.nan, math.nan)
        gain, gain_ci = spread([r[k] - r[0] for r in rows]) if n else (math.nan, math.nan)
        out.append({"deals": n, "won": won, "ci95": ci, "gain": gain, "gain_ci95": gain_ci})
    return out


def _chance(args):
    """Side 0's round 1 win chance for one deal: rounds 2-4 as the round-1
    network learned them, round 1 solved over them."""
    hand, foe, leader, day = args
    from . import exact, round_two
    from .planner import _habit
    state = State((Player(hand, LIFE, PILLZ, start_life=LIFE, start_pillz=PILLZ),
                   Player(foe, LIFE, PILLZ, start_life=LIFE, start_pillz=PILLZ)), leader=leader, day=day)
    try:
        return float(exact.value(state, [[LIFE], [LIFE]], [[PILLZ], [PILLZ]], leaf=round_two.load().value,
                                 habit=_habit(), iterations=40)[0])
    except ValueError:
        return None


def rank(decks: list, foes: list, deals: int = 150, seed: int = 9, workers: int | None = None) -> list[dict]:
    """Decks by the solver's round 1 win chance, all on the same deals.

    About 0.1 s a deal on 10 cores, so far cheaper than `play`. Not proven on
    real records (see the top of this file): a reason to try a deck, not to call
    it better. The chance counts on an opponent who sometimes bids like a person,
    so an average deck scores above 50%: compare decks with each other. `gain` is
    against the first deck."""
    from . import round_two
    if round_two.load() is None:
        raise ValueError("No round-1 network: run this from the main folder, where local/round_two_model.npz is")
    rng = random.Random(seed)
    drawn = [(rng.sample(range(SIZE), 4), rng.choice(foes), rng.randrange(2), rng.random() < .5) for _ in range(deals)]
    jobs = [(tuple(deck[i] for i in spots), *rest) for deck in decks for spots, *rest in drawn]
    unique = list(dict.fromkeys(jobs))      # decks alike but for one card share half their deals
    with ProcessPoolExecutor(max_workers=workers or max(1, (os.cpu_count() or 2) - 1)) as pool:
        known = dict(zip(unique, pool.map(_chance, unique, chunksize=4)))
    table = [[known[j] for j in jobs[k * deals:(k + 1) * deals]] for k in range(len(decks))]
    good = [i for i in range(deals) if all(row[i] is not None for row in table)]
    if not good:
        raise ValueError("No deal could be valued")

    def spread(values):
        n, mean = len(values), sum(values) / len(values)
        return mean, 1.96 * (sum((v - mean) ** 2 for v in values) / max(1, n - 1) / n) ** .5

    out = []
    for row in table:
        chance, ci = spread([row[i] for i in good])
        gain, gain_ci = spread([row[i] - table[0][i] for i in good])
        out.append({"deals": len(good), "chance": chance, "ci95": ci, "gain": gain, "gain_ci95": gain_ci})
    return out


def check(rows: list[dict], text: str | None = None, deals: int = 400, workers: int | None = None,
          log=print) -> str:
    """The report, as Markdown."""
    from . import round_two, value_model
    catalog = StarCatalog()
    model = value_model.load()
    if model is None:
        raise ValueError("No value model: run this from the main folder, where local/value_model.npz is")
    if text:
        deck, seen = parse_deck(text, catalog), None
    else:
        found = live_deck(rows, catalog)
        if found is None:
            raise ValueError("No full deck in the live matches yet: give it as \"Name stars, Name stars, ...\"")
        deck, seen = found
    unread = [c.name for c in deck if not all(
        (e.ability_parsed and e.bonus_parsed) for e in catalog.evolutions(c.name) if e.card == c)]
    search, fresh = split(opponents(rows, catalog))
    log(f"{len(search)} opponents to search with, {len(fresh)} kept back for the matches")
    scorer = Scorer(model, search)
    table = scorer.deck(deck)
    pool = played_cards(rows, catalog)
    ideas = solved_swaps(deck, pool, search, workers=workers) if round_two.load() else swaps(scorer, deck, pool)
    changed = [deck[:i] + [new] + deck[i + 1:] for _, i, new in ideas]
    log(f"{len(ideas)} swaps to try in {deals} matches each")
    played = play([deck] + changed, fresh, deals, workers=workers)

    lines = ["# Deck check", ""]
    stars = sum(c.stars for c in deck)
    lines += [", ".join(f"{c.name} {c.stars}" for c in deck) + f" ({stars} stars"
              + (f", seen in {seen} live matches" if seen else "") + ")", ""]
    if unread:
        lines += [f"**The Advisor can't read the ability of {', '.join(unread)}**, so it counts as a card without one.", ""]
    lines += [f"**Strength: {played[0]['won']:.0%} (± {played[0]['ci95']:.0%})** over {played[0]['deals']} matches, with "
              "the Advisor playing both sides against real opponents' hands. 50% is the average deck they brought.", "",
              "**These are the Advisor's own estimates, not proof.** In recorded matches they judged matchups well, but "
              "a hand's own strength showed only about a third of the effect they claim, and deck ratings did not follow "
              "real win records.", ""]
    lines += ["## Cards, weakest first", "", "| card | stars | hands with it, against hands without it |", "|---|---|---|"]
    lines += [f"| {c.name} | {c.stars} | {100 * w:+.1f} points |" for c, w in card_worth(table, deck)]
    clans = by_clan(table, search)
    lines += ["", "## Clans", "", "| opponent | hands | your chance in round 1 |", "|---|---|---|"]
    shown = clans if len(clans) <= 10 else clans[:5] + clans[-5:]
    lines += [f"| {clan} | {n} | {p:.0%} |" for clan, n, p in shown]
    lines += ["", "## Swaps", ""]
    if not ideas:
        lines += ["No single swap looked better."]
    else:
        lines += ["| out | in | round 1 estimate | matches played | verdict |", "|---|---|---|---|---|"]
        for (gain, i, new), p in zip(ideas, played[1:]):
            verdict = ("better" if p["gain"] - p["gain_ci95"] > 0 else "worse" if p["gain"] + p["gain_ci95"] < 0
                       else "no clear difference")
            lines += [f"| {deck[i].name} {deck[i].stars} | {new.name} {new.stars} | {100 * gain:+.1f} points | "
                      f"{100 * p['gain']:+.1f} points (± {100 * p['gain_ci95']:.1f}) | {verdict} |"]
        lines += ["", "Cards you may not own are included. Only cards real players brought are tried."]
    return "\n".join(lines) + "\n"
