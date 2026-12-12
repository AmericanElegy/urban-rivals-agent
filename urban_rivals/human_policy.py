"""Rollout policy fitted to how real players move (recorded round rows).

planner.rollout_move stands in for "how players usually play" when the planner
plays a match out: a random card and a bid paced over the rounds left. This
module fits the same three choices to recorded rounds instead:

- which card: by its power rank among the cards still in hand;
- how many pillz: as a share of the pillz in hand, by rounds left and by
  whether the player leads or follows;
- Fury: how often, by rounds left.

Counts are smoothed toward the pooled counts (and those toward uniform), so a
few hundred rows give a usable policy without trusting thin cells. Whether it
is better is measured, not assumed: `compare` scores both policies by how
likely they find the moves real players made in rows kept out of fitting.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

from .engine import Move, State

DEFAULT_PATH = Path("local") / "human_policy.json"
SHARES = (0.0, .2, .4, .6, .8, 1.0)     # bid-share bin edges: 0 | (0,.2] | ... | (.8,1]
N_BINS = len(SHARES)
SMOOTH = 4.0                            # pseudo-counts pulled toward the parent distribution


def share_bin(bid: int, have: int) -> int:
    """0 for no bid, else 1..5 by the share of pillz in hand."""
    if bid <= 0 or have <= 0:
        return 0
    share = bid / have
    return next(i for i in range(1, N_BINS) if share <= SHARES[i] + 1e-9)


def bin_bids(have: int, b: int) -> list[int]:
    """Integer bids (0..have) that fall in bin b."""
    return [k for k in range(have + 1) if share_bin(k, have) == b]


def _power(card) -> int:
    return card.power if hasattr(card, "power") else card["power"]


def power_ranks(hand, cards) -> list[int]:
    """Rank (0 = highest power) of each available card; ties share a rank."""
    powers = sorted({_power(hand[i]) for i in cards}, reverse=True)
    return [powers.index(_power(hand[i])) for i in cards]


def _smooth(counts, parent):
    total = sum(counts)
    return [(c + SMOOTH * p) / (total + SMOOTH) for c, p in zip(counts, parent)]


def _norm(counts):
    total = sum(counts)
    return [c / total for c in counts] if total else [1 / len(counts)] * len(counts)


def _examples(rows, sides=(1,)):
    """(rounds_left, leads, cards_left_ranks, played_rank, bid_bin, fury) per known move."""
    out = []
    for r in rows:
        if r.get("type") != "round":
            continue
        for side in sides:
            bid = r["pillz"][side]
            if bid is None:
                continue
            hand = r["hands"][side]
            rounds_left = 5 - r["round"]
            leads = r["we_led"] if side == 0 else not r["we_led"]
            have = r["before"][side]["pillz"]
            if have is None or bid > have:
                continue                # one of the two was misread
            # Older rows do not list the cards already played; their card
            # choice is only known in round 1, when none are.
            used = r.get("used", [[], []] if r["round"] == 1 else None)
            cards, rank = None, None
            if used is not None:
                cards = [i for i in range(len(hand)) if i not in used[side]]
                if r["played"][side] in cards:
                    rank = power_ranks(hand, cards)[cards.index(r["played"][side])]
            out.append({"rounds_left": rounds_left, "leads": leads, "have": have,
                        "hand": hand, "cards": cards, "played": r["played"][side], "rank": rank,
                        "bin": share_bin(bid, have), "bid": bid, "fury": r["fury"][side]})
    return out


def fit(rows, sides=(1,)) -> dict:
    """Smoothed tables from round rows (opponents by default)."""
    ex = [e for e in _examples(rows, sides) if e["rounds_left"] > 1]
    pooled_bins = _norm([sum(e["bin"] == b for e in ex) + 1 for b in range(N_BINS)])
    bids = {}
    for rl in (2, 3, 4):
        by_rl = [e for e in ex if e["rounds_left"] == rl]
        rl_dist = _smooth([sum(e["bin"] == b for e in by_rl) for b in range(N_BINS)], pooled_bins)
        for leads in (True, False):
            cell = [e for e in by_rl if e["leads"] == leads]
            bids[f"{rl}{'L' if leads else 'F'}"] = _smooth([sum(e["bin"] == b for e in cell) for b in range(N_BINS)], rl_dist)
    ranks = {}
    ranked = [e for e in ex if e["rank"] is not None]
    pooled_rank = _norm([sum(e["rank"] == k for e in ranked) + 1 for k in range(4)])
    for rl in (2, 3, 4):
        cell = [e for e in ranked if e["rounds_left"] == rl]
        ranks[str(rl)] = _smooth([sum(e["rank"] == k for e in cell) for k in range(4)], pooled_rank)
    known = [e for e in _examples(rows, sides) if e["fury"] is not None]
    fury_rate = (sum(bool(e["fury"]) for e in known) + 1) / (len(known) + 10)   # prior ~10%
    return {"version": 1, "rows": len(ex), "bids": bids, "ranks": ranks, "fury": fury_rate}


def save(model: dict, path=DEFAULT_PATH) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(model, indent=1), encoding="utf-8")


def load(path=DEFAULT_PATH) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def bids_only(model: dict) -> dict:
    """The model with its card table dropped: cards are then chosen as
    rollout_move does (uniformly), for when only the bids beat the default."""
    return dict(model, ranks=None)


def card_probs(model, hand, cards, rounds_left) -> list[float]:
    """Probability of each available card under the rank table (uniform
    when the model has none)."""
    if model.get("ranks") is None:
        return [1 / len(cards)] * len(cards)
    table = model["ranks"].get(str(rounds_left)) or [.25] * 4
    ranks = power_ranks(hand, cards)
    weights = []
    for rank in ranks:
        tied = ranks.count(rank)
        weights.append(table[min(rank, 3)] / tied)
    return _norm(weights)


def bid_probs(model, have, rounds_left, leads) -> list[float]:
    """Probability of each bid 0..have (spread evenly inside a share bin)."""
    table = model["bids"].get(f"{rounds_left}{'L' if leads else 'F'}") or [1 / N_BINS] * N_BINS
    probs = [0.0] * (have + 1)
    for b in range(N_BINS):
        ks = bin_bids(have, b)
        for k in ks:
            probs[k] += table[b] / len(ks)
    return _norm(probs)


def sample(model, rng: random.Random, state: State, side: int) -> Move:
    """A move drawn from the fitted policy (replaces planner.rollout_move)."""
    p = state.players[side]
    cards = [i for i in range(len(p.hand)) if i not in p.used]
    rounds_left = len(cards)
    card = rng.choices(cards, weights=card_probs(model, p.hand, cards, rounds_left))[0]
    if rounds_left == 1:
        fury = p.pillz >= 3 and rng.random() < model["fury"] * 3
        return Move(card, p.pillz - 3 * fury, fury)
    leads = state.leader == side
    pillz = rng.choices(range(p.pillz + 1), weights=bid_probs(model, p.pillz, rounds_left, leads))[0]
    fury = p.pillz - pillz >= 3 and rng.random() < model["fury"]
    return Move(card, pillz, fury)


# --- Evaluation: how likely does each policy find what real players did? ----

def baseline_bid_probs(have, rounds_left) -> list[float]:
    """planner.rollout_move's bid: round(uniform(0, 2*pace)) capped at have."""
    pace = have / rounds_left
    probs = [0.0] * (have + 1)
    if pace == 0:
        probs[0] = 1.0
        return probs
    hi = 2 * pace
    for k in range(have + 1):
        lo_edge, hi_edge = max(0.0, k - .5), min(hi, k + .5)
        if hi_edge > lo_edge:
            probs[k] += (hi_edge - lo_edge) / hi
    # Draws that round above `have` are capped to it.
    if hi > have + .5:
        probs[have] += (hi - (have + .5)) / hi
    return probs


def log_likelihood(rows, model=None, sides=(1,)) -> dict:
    """Mean log-probability per move of card and bid (rounds with 2+ cards
    left), under `model`, or under planner.rollout_move when model is None."""
    card_ll, bid_ll, n, n_card = 0.0, 0.0, 0, 0
    for e in _examples(rows, sides):
        rl = e["rounds_left"]
        if rl < 2 or rl > 4:
            continue
        if e["rank"] is not None:
            # The baseline picks uniformly among the cards left.
            pc = (1 / len(e["cards"]) if model is None else
                  card_probs(model, e["hand"], e["cards"], rl)[e["cards"].index(e["played"])])
            card_ll += math.log(max(pc, 1e-6))
            n_card += 1
        probs = baseline_bid_probs(e["have"], rl) if model is None else bid_probs(model, e["have"], rl, e["leads"])
        pb = probs[e["bid"]] if e["bid"] < len(probs) else 0.0
        bid_ll += math.log(max(pb, 1e-6))
        n += 1
    return {"moves": n, "card_moves": n_card,
            "card": card_ll / n_card if n_card else float("nan"),
            "bid": bid_ll / n if n else float("nan")}


def compare(rows, holdout=.25, seed=3, sides=(1,)) -> dict:
    """Fit on most matches, score both policies on the held-out matches."""
    matches = sorted({r["match"] for r in rows if r.get("type") == "round"})
    random.Random(seed).shuffle(matches)
    test = set(matches[:max(1, int(len(matches) * holdout))])
    train_rows = [r for r in rows if r.get("match") not in test]
    test_rows = [r for r in rows if r.get("match") in test]
    model = fit(train_rows, sides)
    return {"train_matches": len(matches) - len(test), "test_matches": len(test),
            "human": log_likelihood(test_rows, model, sides),
            "rollout": log_likelihood(test_rows, None, sides), "model": model}
