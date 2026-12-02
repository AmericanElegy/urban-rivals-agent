"""Self-play: generate training positions and compare planners.

`generate` deals random decks from the card catalog (two clans, two cards
each, so clan bonuses are live as in real decks), plays whole matches with the
rollout policy and records every round's position with the final result. Both
seats are recorded, so the data is balanced. CPU only; spread over cores.

`arena` plays deals from both seats between two valuation methods for the
planner (e.g. the trained model against rollouts) and reports the score.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import math
import os
import random
import time

from .engine import Player, State, resolve
from .planner import _final, rollout_move
from .value_model import WIDTH, features, mirrored


def card_pool():
    """Catalog cards grouped by clan (only clans with 2+ cards)."""
    from .vision import Catalog
    by_clan: dict[str, list] = {}
    for card, _day_only in Catalog().evolutions.values():
        by_clan.setdefault(card.clan, []).append(card)
    return {clan: cards for clan, cards in by_clan.items() if len(cards) >= 2}


def deal(rng: random.Random, pool) -> tuple:
    clans = rng.sample(sorted(pool), 2)
    return tuple(rng.sample(pool[clans[0]], 2) + rng.sample(pool[clans[1]], 2))


def play(rng: random.Random, state: State) -> tuple[list[State], float] | None:
    """One rollout-policy match; every pre-round position and side 0's result."""
    seen = []
    while not state.terminal:
        seen.append(state)
        for _ in range(8):
            try:
                state = resolve(state, rollout_move(rng, state, 0), rollout_move(rng, state, 1))
                break
            except ValueError:
                continue
        else:
            return None
    return seen, _final(state)


_POOL_CACHE = None


def _chunk(args):
    seed, games = args
    global _POOL_CACHE
    if _POOL_CACHE is None:
        _POOL_CACHE = card_pool()
    rng = random.Random(seed)
    xs, ys = [], []
    for _ in range(games):
        start = State((Player(deal(rng, _POOL_CACHE), 12, 12),
                       Player(deal(rng, _POOL_CACHE), 12, 12)),
                      leader=rng.randrange(2), day=rng.random() < .5)
        try:
            played = play(rng, start)
        except ValueError:
            continue
        if played is None:
            continue
        positions, result = played
        for s in positions:
            xs.append(features(s))
            ys.append(result)
            xs.append(features(mirrored(s)))
            ys.append(1 - result)
    # Compact float32 arrays: Python float lists would need ~10x the memory.
    import numpy as np
    return (np.asarray(xs, dtype=np.float32).reshape(-1, WIDTH),
            np.asarray(ys, dtype=np.float32))


def generate(games: int, out: str, workers: int | None = None, seed: int = 1) -> dict:
    import numpy as np
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    per = 500
    jobs = [(seed * 1_000_003 + i, min(per, games - i * per)) for i in range(math.ceil(games / per))]
    started = time.time()
    xs, ys = [], []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for chunk_x, chunk_y in pool.map(_chunk, jobs):
            xs.append(chunk_x)
            ys.append(chunk_y)
    x = np.concatenate(xs) if xs else np.zeros((0, WIDTH), np.float32)
    y = np.concatenate(ys) if ys else np.zeros(0, np.float32)
    np.savez_compressed(out, x=x, y=y)
    return {"games": games, "positions": int(len(y)), "seconds": round(time.time() - started, 1),
            "out": out}


def arena(deals: int = 50, seed: int = 7, candidate: str | None = None, promote: bool = True) -> dict:
    """Planner with the candidate model vs planner with rollouts, both seats per deal.

    The candidate is promoted to local/value_model.npz (what the bridge uses)
    only if it is not significantly worse than rollouts: it answers about ten
    times faster, so a tie is a win for live play.
    """
    import shutil
    from . import planner, value_model
    candidate = str(candidate or value_model.CANDIDATE_PATH)
    if value_model.load(candidate) is None:
        raise ValueError(f"No trained candidate model at {candidate}")
    rng = random.Random(seed)
    pool = card_pool()
    planner.enable_parallel()   # the rollout side uses every core, as in the bridge
    score = []
    saved = {k: os.environ.get(k) for k in ("UR_AGENT_VALUE", "UR_AGENT_VALUE_MODEL")}
    os.environ["UR_AGENT_VALUE_MODEL"] = candidate
    try:
        for _ in range(deals):
            hands = (deal(rng, pool), deal(rng, pool))
            leader = rng.randrange(2)
            for model_seat in (0, 1):
                state = State((Player(hands[0], 12, 12), Player(hands[1], 12, 12)),
                              leader=leader, day=True)
                try:
                    while not state.terminal:
                        moves = [None, None]
                        lead = state.leader
                        for side in (lead, 1 - lead):
                            observed = None if side == lead else moves[lead].card
                            os.environ["UR_AGENT_VALUE"] = "" if side == model_seat else "rollouts"
                            planner.plan.cache_clear()
                            p = planner.plan(state, side, observed)
                            moves[side] = rng.choices(p.moves, weights=p.probabilities)[0]
                        state = resolve(state, moves[0], moves[1])
                except ValueError:
                    continue
                result = _final(state)
                score.append(result if model_seat == 0 else 1 - result)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    n = len(score)
    mean = sum(score) / n if n else float("nan")
    sd = (sum((s - mean) ** 2 for s in score) / max(1, n - 1)) ** .5 if n else float("nan")
    ci = 1.96 * sd / max(1, n) ** .5
    promoted = bool(promote and n and mean + ci >= .5)
    if promoted:
        shutil.copyfile(candidate, value_model.DEFAULT_PATH)
    return {"games": n, "model_score": round(mean, 3), "ci95": round(ci, 3),
            "promoted": promoted, "live_model": str(value_model.DEFAULT_PATH) if promoted else None}
