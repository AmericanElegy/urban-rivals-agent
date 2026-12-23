"""Self-play: generate training positions and compare planners.

`generate` deals hands like the ones real players brought (see HandPool),
plays whole matches with the rollout policy and records every round's position
with the final result. Both seats are recorded, so the data is balanced. CPU
only; spread over cores.

`arena` plays deals from both seats between two valuation methods for the
planner (e.g. the trained model against rollouts) and reports the score.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import math
import os
from pathlib import Path
import random
import time
import zlib

from .engine import Move, Player, State, resolve
from .planner import _final, rollout_move
from .value_model import WIDTH, features, mirrored


MATCHES = Path("local") / "matches.jsonl"
HELD_OUT = 5      # one real match in five is kept for duels, never trained on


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


class HandPool:
    """Hands and starting life for practice matches.

    Until 13 Dec 2026 every hand was two cards of each of two clans, all at
    full stars, and every match began at 12 life. Only 15% of the hands in
    recorded matches look like that (33% are one clan, 30% three and one), 84%
    hold a card below full stars, and most matches begin at 14.

    So half the hands are real ones, 30% are real ones with one or two cards
    swapped for another of the same clan, and 20% are random cards in a real
    hand's clan shape. Without recorded matches: the old random hands.
    `test` deals only held-out real hands, for duels."""

    def __init__(self, matches: str | Path | None = None):
        from .recorder import load_rounds
        from .star_catalog import StarCatalog
        self.random = card_pool()
        self.hands = {False: [], True: []}
        self.lives = [12]
        path = Path(matches or os.environ.get("UR_AGENT_MATCHES") or MATCHES)
        rows = load_rounds(path) if path.exists() else []
        if not rows:
            return
        catalog = StarCatalog()
        self.by_clan: dict[str, list] = {}
        for name in sorted(catalog._by_name):
            for evo in catalog._by_name[name]:
                # Nobody brings a five-star card at one star.
                if evo.ability_parsed and evo.bonus_parsed and evo.level >= evo.max_level - 2:
                    self.by_clan.setdefault(evo.clan, []).append(evo.card)
        seen, lives = set(), []
        for row in rows:
            if row["match"] in seen:
                continue
            seen.add(row["match"])
            # By match, so a match's two hands stay together on one side.
            held = zlib.crc32(row["match"].encode()) % HELD_OUT == 0
            if row["round"] == 1:
                lives += [r["life"] for r in row["before"] if r["life"] in (12, 14)]
            for hand in row["hands"]:
                evos = [catalog.resolve(c["name"], c["stars"], c["power"], c["damage"]) for c in hand]
                if all(e and (e.power, e.damage) == (c["power"], c["damage"]) and e.ability_parsed and e.bonus_parsed
                       for e, c in zip(evos, hand)):
                    self.hands[held].append(tuple(e.card for e in evos))
        # A streamer's deck comes back for dozens of matches: each different
        # hand counts once, and no test hand is also trained on.
        key = lambda hand: tuple(sorted((c.name, c.stars) for c in hand))
        test = {key(h): h for h in self.hands[True]}
        train = {key(h): h for h in self.hands[False] if key(h) not in test}
        self.hands = {False: [train[k] for k in sorted(train)], True: [test[k] for k in sorted(test)]}
        self.lives = lives or [12]

    def _hand(self, rng: random.Random, test: bool) -> tuple:
        if not self.hands[test]:
            return deal(rng, self.random)
        hand = list(rng.choice(self.hands[test]))
        kind = rng.random()
        if test or kind < .5:
            return tuple(hand)
        for i in (range(4) if kind >= .8 else rng.sample(range(4), rng.choice((1, 2)))):
            names = {c.name for j, c in enumerate(hand) if j != i}
            options = [c for c in self.by_clan.get(hand[i].clan, ()) if c.name not in names]
            if options:
                hand[i] = rng.choice(options)
        if kind >= .8:      # the same clan shape with other clans
            clans = sorted({c.clan for c in hand})
            swap = dict(zip(clans, rng.sample([c for c, v in sorted(self.by_clan.items()) if len(v) >= 8], len(clans))))
            out = []
            for c in hand:
                out.append(rng.choice([x for x in self.by_clan[swap[c.clan]] if x.name not in {y.name for y in out}]))
            hand = out
        rng.shuffle(hand)
        return tuple(hand)

    def deal(self, rng: random.Random, test: bool = False) -> tuple[Player, Player]:
        life = rng.choice(self.lives)
        return tuple(Player(self._hand(rng, test), life, 12, start_life=life, start_pillz=12) for _ in range(2))


def hand_pool() -> HandPool:
    """This process's pool (reading the matches takes a few seconds)."""
    global _POOL_CACHE
    if _POOL_CACHE is None:
        _POOL_CACHE = HandPool()
    return _POOL_CACHE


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


def planned_move(rng: random.Random, state: State, side: int, observed: int | None) -> Move:
    """A move drawn from the planner's mixed strategy (valued by the loaded model)."""
    from . import planner
    p = planner.plan(state, side, observed)
    return rng.choices(p.moves, weights=p.probabilities)[0]


def play_planned(rng: random.Random, state: State) -> tuple[list[State], float]:
    """One match with the planner on both seats: the leader plays, then the
    responder answers having seen the lead card, as in the game."""
    seen = []
    while not state.terminal:
        seen.append(state)
        lead = state.leader
        moves = [None, None]
        moves[lead] = planned_move(rng, state, lead, None)
        moves[1 - lead] = planned_move(rng, state, 1 - lead, moves[lead].card)
        state = resolve(state, moves[0], moves[1])
    return seen, _final(state)


_POOL_CACHE = None
_HUMAN = []
HUMAN = "human"   # in place of a model path: the opponent fitted on real players' moves


def _human_policy_path():
    """UR_AGENT_HUMAN_POLICY (inherited by worker processes) overrides the default file."""
    from . import human_policy
    return Path(os.environ.get("UR_AGENT_HUMAN_POLICY") or human_policy.DEFAULT_PATH)


def human_move(rng: random.Random, state: State, side: int) -> Move:
    """A move drawn from the human policy fitted on the videos (local/human_policy.json)."""
    if not _HUMAN:
        from . import human_policy
        model = human_policy.load(_human_policy_path())
        if model is None:
            raise FileNotFoundError("No human policy: run `python -m urban_rivals human-policy`")
        _HUMAN.append(model)
    from .human_policy import sample
    return sample(_HUMAN[0], rng, state, side)


def play_vs_human(rng: random.Random, state: State, model_seat: int) -> tuple[list[State], float]:
    """One match: the planner (loaded model) on `model_seat`, the human-style
    opponent on the other. The responder sees the lead card, as in the game."""
    seen = []
    while not state.terminal:
        seen.append(state)
        lead = state.leader
        moves = [None, None]
        for side in (lead, 1 - lead):
            if side == model_seat:
                moves[side] = planned_move(rng, state, side, None if side == lead else moves[lead].card)
            else:
                moves[side] = human_move(rng, state, side)
        state = resolve(state, moves[0], moves[1])
    return seen, _final(state)


def _use_model(model: str) -> None:
    """Point this process's planner at one value model (never rollouts).

    "network:<path>" plays one round deep with that model, as before 23 Dec
    2026; a bare path also solves rounds 2-4 exactly. "habit=<share>:<path>"
    sets how much of the opponent is assumed to bid like a person.
    "round2=<file>;<any of these>" plays round 1 with that round_two.py file
    ("round2=none;..." without one)."""
    from . import planner, value_model
    os.environ["UR_AGENT_SOLVER"] = "exact"
    os.environ.pop("UR_AGENT_HABIT", None)
    os.environ.pop("UR_AGENT_ROUND_TWO", None)
    if model.startswith("round2="):
        os.environ["UR_AGENT_ROUND_TWO"], model = model[7:].split(";", 1)
        if os.environ["UR_AGENT_ROUND_TWO"] != "none" and not os.path.exists(os.environ["UR_AGENT_ROUND_TWO"]):
            raise ValueError("No round-2 model at " + os.environ["UR_AGENT_ROUND_TWO"])
    if model.startswith("network:"):
        model = model.split(":", 1)[1]
        os.environ["UR_AGENT_SOLVER"] = "network"
    elif model.startswith("habit="):
        share, model = model[6:].split(":", 1)
        os.environ["UR_AGENT_HABIT"] = share
    os.environ.pop("UR_AGENT_VALUE", None)
    os.environ["UR_AGENT_VALUE_MODEL"] = model
    planner.plan.cache_clear()
    if value_model.load(model) is None:
        raise ValueError(f"No value model at {model}")


def _chunk(args):
    seed, games, model, opponent = (*args, None, None)[:4]
    pool = hand_pool()
    if model is not None:
        _use_model(model)
    rng = random.Random(seed)
    xs, ys = [], []
    for _ in range(games):
        start = State(pool.deal(rng), leader=rng.randrange(2), day=rng.random() < .5)
        model_seat = rng.randrange(2)
        try:
            if model is None:
                played = play(rng, start)
            elif opponent == HUMAN:
                played = play_vs_human(rng, start, model_seat)
            else:
                played = play_planned(rng, start)
        except ValueError:
            continue
        if played is None:
            continue
        positions, result = played
        if opponent == HUMAN:
            # Only the model's seat: the values it learns assume a human-style
            # opponent, which a mirrored row would put on its own side.
            for s in positions:
                xs.append(features(s if model_seat == 0 else mirrored(s)))
                ys.append(result if model_seat == 0 else 1 - result)
            continue
        for s in positions:
            xs.append(features(s))
            ys.append(result)
            xs.append(features(mirrored(s)))
            ys.append(1 - result)
    # Compact float32 arrays: Python float lists would need ~10x the memory.
    import numpy as np
    return (np.asarray(xs, dtype=np.float32).reshape(-1, WIDTH),
            np.asarray(ys, dtype=np.float32))


def generate(games: int, out: str, workers: int | None = None, seed: int = 1,
             model: str | None = None, opponent: str | None = None) -> dict:
    """Self-play positions. With `model`, both seats play the planner valued by
    that model instead of the simple rollout policy, so the recorded results
    reflect stronger play (one round of model-improves-model training)."""
    import numpy as np
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    per = 500 if model is None else 50
    jobs = [(seed * 1_000_003 + i, min(per, games - i * per), model, opponent)
            for i in range(math.ceil(games / per))]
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
    pool = hand_pool()
    planner.enable_parallel()   # the rollout side uses every core, as in the bridge
    score = []
    saved = {k: os.environ.get(k) for k in ("UR_AGENT_VALUE", "UR_AGENT_VALUE_MODEL")}
    os.environ["UR_AGENT_VALUE_MODEL"] = candidate
    try:
        for _ in range(deals):
            players = pool.deal(rng, test=True)
            leader = rng.randrange(2)
            for model_seat in (0, 1):
                state = State(players, leader=leader, day=True)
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


def _duel_deal(args):
    """One deal played twice, each model on each seat; returns model A's two scores."""
    seed, a, b = args
    pool = hand_pool()
    rng = random.Random(seed)
    players = pool.deal(rng, test=True)
    leader, day = rng.randrange(2), rng.random() < .5
    scores = []
    for a_seat in (0, 1):
        state = State(players, leader=leader, day=day)
        try:
            while not state.terminal:
                lead = state.leader
                moves = [None, None]
                for side in (lead, 1 - lead):
                    player = a if side == a_seat else b
                    if player == HUMAN:
                        moves[side] = human_move(rng, state, side)
                        continue
                    _use_model(player)
                    moves[side] = planned_move(rng, state, side, None if side == lead else moves[lead].card)
                state = resolve(state, moves[0], moves[1])
        except ValueError:
            return None
        result = _final(state)
        scores.append(result if a_seat == 0 else 1 - result)
    return scores


def duel(a: str, b: str, deals: int = 300, seed: int = 21, workers: int | None = None) -> dict:
    """Model A against model B on the same deals from both seats (paired).

    The score is A's average; the 95% interval is over deals, so the luck of
    the deal cancels between the two seats."""
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    started = time.time()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pairs = [s for s in pool.map(_duel_deal, [(seed * 7919 + i, a, b) for i in range(deals)],
                                     chunksize=4) if s is not None]
    means = [sum(s) / 2 for s in pairs]
    n = len(means)
    if not n:       # a wrong model path fails every deal alike
        raise ValueError(f"No deal could be played: check both models ({a}, {b})")
    mean = sum(means) / n
    sd = (sum((m - mean) ** 2 for m in means) / max(1, n - 1)) ** .5
    return {"deals": n, "score_a": round(mean, 3), "ci95": round(1.96 * sd / max(1, n) ** .5, 3),
            "seconds": round(time.time() - started, 1), "a": a, "b": b}


def should_promote(opponent: str, result: dict, vs_first=None, vs_human=None,
                   old_vs_human=None) -> bool:
    """Whether a candidate replaces the live model.

    A statistical tie is not enough. Self-play: the candidate must beat the
    model it replaces with the whole 95% interval above 50%. Human opponent:
    it must do better against the human-style opponent than the old model did
    and not be clearly worse head-to-head. Either way it must not lose to the
    run's first model (the fixed yardstick), when that was measured.
    """
    score, ci = result["score_a"], result.get("ci95") or 0.0
    if vs_first is not None and vs_first < .5:
        return False
    if opponent == "self":
        return score - ci > .5
    return vs_human is not None and old_vs_human is not None and         vs_human > old_vs_human and score + ci >= .5


def improve(generations: int = 3, games: int = 25_000, shards: int = 5, workers: int | None = None,
            epochs: int = 8, deals: int = 300, folder: str = "local", seed: int = 101, log=print,
            keep: int = 1, opponent: str = "self") -> list:
    """Model-improves-model training.

    Each generation the live model plays `games` new matches (in `shards`
    files), either against itself (opponent="self") or against the
    human-style opponent fitted on the videos (opponent="human"). A new model
    trains on those games plus the previous `keep` generations' games, then is
    tested on the same deals from both seats against:
      - the model it would replace (head-to-head),
      - the first model of the run (value_model-gen0, a fixed yardstick),
      - the human-style opponent (as is the model it would replace).
    It replaces the live model only if should_promote() says it clearly
    improved. The previous live model is kept as value_model-gen<N>.npz.
    """
    import shutil
    from . import value_model
    from .train_value import train
    if opponent not in ("self", HUMAN):
        raise ValueError("opponent must be 'self' or 'human'")
    root = Path(folder)
    live = root / value_model.DEFAULT_PATH.name
    prefix = "selfplay" if opponent == "self" else "vshuman"
    history = []
    for g in range(1, generations + 1):
        start = time.time()
        if (root / f"value_model-gen{g}.npz").exists():   # promoted in an earlier, stopped run
            log(f"gen {g} already done; skipping")
            continue
        frozen = root / f"value_model-gen{g - 1}.npz"
        if not frozen.exists():
            shutil.copyfile(live, frozen)
        data = root / f"{prefix}-gen{g}"
        data.mkdir(parents=True, exist_ok=True)
        per = math.ceil(games / shards)
        for k in range(1, shards + 1):
            shard = data / f"shard-{k:02d}.npz"
            if not shard.exists():   # a stopped run resumes at the next shard
                generate(per, str(shard), workers, seed * 1000 + g * 100 + k, model=str(frozen),
                         opponent=None if opponent == "self" else HUMAN)
            log(f"gen {g} shard {k}/{shards} {time.strftime('%H:%M')}")
        # Earlier generations' games (either kind) are kept for training; the
        # newest folder comes last so validation is on the newest games.
        older = [root / f"{kind}-gen{j}" for j in range(max(1, g - keep), g)
                 for kind in ("selfplay", "vshuman") if (root / f"{kind}-gen{j}").is_dir()]
        candidate = root / f"value_model-gen{g}-candidate.npz"
        trained = train([str(f) for f in older] + [str(data)], str(candidate), epochs)
        log(f"gen {g} trained on {len(older) + 1} folders: best val {trained.get('best')}")
        test_seed = seed + g
        result = duel(str(candidate), str(frozen), deals, test_seed, workers)
        yardstick = root / "value_model-gen0.npz"
        vs_first = (duel(str(candidate), str(yardstick), deals, test_seed, workers)["score_a"]
                    if g > 1 and yardstick.exists() else None)
        vs_human = old_vs_human = None
        if opponent == HUMAN or _human_policy_path().exists():   # optional yardstick in self-play
            vs_human = duel(str(candidate), HUMAN, deals, test_seed, workers)["score_a"]
            old_vs_human = duel(str(frozen), HUMAN, deals, test_seed, workers)["score_a"]
        promoted = should_promote(opponent, result, vs_first, vs_human, old_vs_human)
        if promoted:
            shutil.copyfile(candidate, live)
            shutil.copyfile(candidate, root / f"value_model-gen{g}.npz")
        record = {"generation": g, "opponent": opponent, **result, "vs_first_model": vs_first,
                  "vs_human_style": vs_human, "old_model_vs_human_style": old_vs_human,
                  "promoted": promoted, "minutes": round((time.time() - start) / 60, 1)}
        log(record)
        history.append(record)
        if not promoted:
            break   # the next generation would replay the same model
    return history
