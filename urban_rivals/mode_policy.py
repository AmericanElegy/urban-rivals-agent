"""Mode-aware strategy policy for Training, EFC, and Tourney matches."""
from __future__ import annotations

from dataclasses import dataclass
from .engine import Move, State, final_value, resolve
from .planner import plan

VALID_MODES = ("training", "efc", "tourney")


@dataclass(frozen=True)
class ModeConfig:
    mode: str
    iterations: int
    allow_fury: bool
    fury_min_pillz: int
    fury_prob_threshold: float


MODE_CONFIGS: dict[str, ModeConfig] = {
    "training": ModeConfig(
        mode="training",
        iterations=150,
        allow_fury=True,
        fury_min_pillz=0,
        fury_prob_threshold=0.25,
    ),
    "efc": ModeConfig(
        mode="efc",
        iterations=200,
        allow_fury=True,
        fury_min_pillz=1,
        fury_prob_threshold=0.35,
    ),
    "tourney": ModeConfig(
        mode="tourney",
        iterations=200,
        allow_fury=True,
        fury_min_pillz=0,
        fury_prob_threshold=0.20,
    ),
}


@dataclass(frozen=True)
class Recommendation:
    card_index: int
    card_name: str
    stars: int
    power: int
    damage: int
    pillz: int
    fury: bool
    win_prob: float
    value: float
    mode: str
    reason: str

    def to_dict(self) -> dict:
        return {
            "card_index": self.card_index,
            "card_name": self.card_name,
            "stars": self.stars,
            "power": self.power,
            "damage": self.damage,
            "pillz": self.pillz,
            "fury": self.fury,
            "win_prob": round(self.win_prob, 3),
            "value": round(self.value, 4),
            "mode": self.mode,
            "reason": self.reason,
        }


def round_outlook(state: State, side: int, move: Move, observed_card: int | None) -> str | None:
    """What this move does in this round alone, in words for the player: the
    win chance beside it is the match's (live, 26 Dec 2026: 78% on a bet of 0
    that could not win its round looked like a mistake). None when it depends
    on which card they answer with."""
    other = state.players[1 - side]
    cards = [observed_card] if observed_card is not None else [i for i in range(len(other.hand)) if i not in other.used]
    beaten = []
    for card in cards:
        for bid in range(other.pillz + 1):
            theirs = Move(card, bid, False)
            try:
                after = resolve(state, *((move, theirs) if side == 0 else (theirs, move)))
            except ValueError:
                return None
            beaten.append(after.players[side].last_won is True)
    if not any(beaten):
        return "expect to lose it, saving pillz" if move.pillz == 0 and not move.fury and state.round < 4 else "expect to lose it"
    if all(beaten):
        return "wins, whatever they bet"
    most = sum(beaten) - 1
    if len(cards) == 1 and all(beaten[:most + 1]):
        return "wins only if they bet 0" if most == 0 else f"wins if they bet {most} or less"
    return None


def best_last_bet(state: State, side: int, move: Move, observed_card: int | None, allow_fury: bool = True) -> Move:
    """In the last round, a bet that does at least as well as `move` against
    every reply and better against some; else `move`. Pillz left over are worth
    nothing then, but the solver calls two bets equal when they differ only
    against a reply it never expects (live, 26 Dec 2026: 5 + Fury advised
    where 7 + Fury also beat a bet of 4)."""
    me, other = state.players[side], state.players[1 - side]
    if len(me.hand) - len(me.used) != 1:
        return move

    def bets(player, card, fury=True):
        return [Move(card, n, f) for f in ((False, True) if fury else (False,)) for n in range(player.pillz - 3 * f + 1)]
    cards = [observed_card] if observed_card is not None else [i for i in range(len(other.hand)) if i not in other.used]
    replies = [m for card in cards for m in bets(other, card)]

    def results(mine):
        ends = (resolve(state, *((mine, t) if side == 0 else (t, mine))) for t in replies)
        return [final_value(e) if side == 0 else 1 - final_value(e) for e in ends]
    try:
        now = results(move)
        best, most = move, sum(now)
        for mine in bets(me, move.card, allow_fury):
            found = results(mine)
            if sum(found) > most and all(a >= b for a, b in zip(found, now)):
                best, most = mine, sum(found)
    except ValueError:              # a pairing the engine refuses
        return move
    return best


def recommend_move(
    state: State,
    side: int = 0,
    observed_card: int | None = None,
    mode: str = "training",
    allow_fury: bool | None = None,
) -> Recommendation:
    """Compute the best move for Training, EFC, or Tourney under a fast turn budget."""
    if mode not in MODE_CONFIGS:
        raise ValueError(f"Unsupported mode: {mode!r}; expected one of {VALID_MODES}")
    cfg = MODE_CONFIGS[mode]
    player = state.players[side]
    use_fury = cfg.allow_fury if allow_fury is None else allow_fury
    allow_fury_flag = use_fury and player.pillz >= 3

    # Whole-match planning: each outcome of this round is valued by the odds of
    # winning the match from there (rollouts through the rounds left).
    advice = plan(state, side, observed_card, allow_fury_flag)

    best_idx = max(range(len(advice.moves)), key=lambda i: advice.probabilities[i])
    best_move: Move = advice.moves[best_idx]
    best_prob = advice.probabilities[best_idx]

    # In EFC, avoid spending Fury on low-confidence splits when a non-fury move is close.
    if mode == "efc" and best_move.fury and best_prob < cfg.fury_prob_threshold:
        non_fury = [
            (i, m, advice.probabilities[i])
            for i, m in enumerate(advice.moves)
            if not m.fury and m.card == best_move.card
        ]
        if non_fury:
            alt_i, alt_m, alt_p = max(non_fury, key=lambda item: item[2])
            if alt_p >= best_prob * 0.7:
                best_move = alt_m
                best_prob = alt_p

    best_move = best_last_bet(state, side, best_move, observed_card, allow_fury_flag)

    card = player.hand[best_move.card]
    stars = card.stars or 1
    win_prob = advice.win_probability
    fury_label = " + Fury" if best_move.fury else ""
    reason = f"[{mode.upper()}] {card.name} ({stars}★) with {best_move.pillz} Pillz{fury_label}"

    return Recommendation(
        card_index=best_move.card,
        card_name=card.name,
        stars=stars,
        power=card.power,
        damage=card.damage,
        pillz=best_move.pillz,
        fury=best_move.fury,
        win_prob=win_prob,
        value=advice.win_probability,
        mode=mode,
        reason=reason,
    )
