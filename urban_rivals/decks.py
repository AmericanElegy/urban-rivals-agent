"""The decks behind the recorded hands.

A match shows four cards of an eight-card deck, so a deck is what the hands of
consecutive matches add up to. Hands are put together while they fit in eight
cards (and, in EFC, 25 stars); a card that no longer fits starts a new version.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

SIZE = 8
EFC_STARS = 25


@dataclass
class Deck:
    source: str
    cards: dict[str, tuple[int, str]] = field(default_factory=dict)   # name -> (stars, clan)
    matches: list[str] = field(default_factory=list)
    hands: list[frozenset] = field(default_factory=list)

    @property
    def stars(self) -> int:
        return sum(s for s, _ in self.cards.values())

    @property
    def complete(self) -> bool:
        return len(self.cards) == SIZE

    @property
    def clans(self) -> list[tuple[str, int]]:
        return Counter(c for _, c in self.cards.values()).most_common()


def _usual_stars(hands: list[list[dict]]) -> dict[str, tuple[int, str]]:
    """Each card's star level and clan in one video: what most matches showed."""
    seen: dict[str, Counter] = {}
    for hand in hands:
        for c in hand:
            seen.setdefault(c["name"], Counter())[(c["stars"], c.get("clan") or "")] += 1
    return {n: v.most_common(1)[0][0] for n, v in seen.items()}


def from_hands(source: str, hands: list[tuple[str, list[dict]]], cap: int | None = EFC_STARS) -> list[Deck]:
    """Decks of one player, from (match id, hand) in the order played."""
    usual = _usual_stars([h for _, h in hands])
    decks: list[Deck] = []

    def fits(cards: set) -> bool:
        return len(cards) <= SIZE and (cap is None or sum(usual[n][0] for n in cards) <= cap)

    def whole(cards: set) -> bool:
        return cap is not None and len(cards) == SIZE and sum(usual[n][0] for n in cards) == cap

    sets: list[set] = []

    def join(rule) -> None:
        while True:
            pair = next(((i, j) for i in range(len(sets)) for j in range(i + 1, len(sets))
                         if sets[i] & sets[j] and rule(sets[i] | sets[j])), None)
            if pair is None:
                return
            sets[pair[0]] |= sets.pop(pair[1])

    for _, hand in hands:
        names = {c["name"] for c in hand}
        # The deck it shares most cards with; the latest one when equal.
        options = [(len(names & s), i) for i, s in enumerate(sets) if names & s and fits(names | s)]
        if options:
            sets[max(options)[1]] |= names
        else:
            sets.append(set(names))
        # Two pieces that make a full deck exactly are that deck; waiting lets
        # a card of the next version into one of them.
        join(whole)
    # A deck seen in pieces: join pieces that fit in one deck.
    join(fits)
    decks = [Deck(source, {n: usual[n] for n in sorted(s, key=lambda n: (usual[n][1], n))}) for s in sets]
    # A hand that two versions share belongs to the one being played then.
    current = None
    for match, hand in hands:
        names = {c["name"] for c in hand}
        options = [d for d in decks if names <= set(d.cards)]
        if current not in options:
            current = options[0]
        current.matches.append(match)
        current.hands.append(frozenset(names))
    return decks


def first_hands(rows: list[dict], live: bool | None = None, modes: tuple | None = None) -> dict[str, list]:
    """The player's hand of every recorded match, by video ("" is live play),
    in the order played."""
    seen: dict[str, tuple] = {}
    for row in rows:
        if row.get("type", "round") != "round" or row["match"] in seen:
            continue
        source = row.get("source") or ""
        if live is not None and live == bool(source):
            continue
        if modes is not None and row.get("mode") not in modes:
            continue
        when = row.get("t") if source else row.get("time")
        seen[row["match"]] = (source, when or 0, row["hands"][0])
    by: dict[str, list] = {}
    for match, (source, when, hand) in seen.items():
        by.setdefault(source, []).append((when, match, hand))
    return {s: [(m, h) for _, m, h in sorted(v, key=lambda x: x[:2])] for s, v in sorted(by.items())}
