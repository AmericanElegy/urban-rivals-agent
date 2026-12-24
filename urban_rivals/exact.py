"""Exact end-game solving: whole bid tables at once, backwards from round 4.

A round is a hidden-bid game: the leader shows a card, then both bid without
seeing the other's bid. Everything else is public, so a match can be solved
backwards, as Goofspiel is: round 4 exactly, then round 3 on the exact round-4
values, and so on. The planner used to stop after one round and ask a network
trained on noisy wins and losses; on real boards that network was 16 points off
in round 4 and cost about 5 points of win chance per round-3 move (23 Dec 2026).

What makes it fast: for two given cards the engine's ability logic is the same
for every bid (`engine.clash`), and only arithmetic depends on the numbers. So
each pair of cards is prepared once, and all bids of many boards that differ
only in life and pillz are resolved together in numpy. tests/test_exact.py
holds this to `engine.resolve`, board by board.

A *board* here is a State used as a template (cards, played cards, leader,
running effects); the life and pillz of many boards come as four arrays.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache, partial

import numpy as np

from .engine import (PERSISTENT, POST_ROUND, Move, Persistent, State, _apply,
                     _card_effects, clash, final_value, per_round, tie_value)

LIFE = {"life_left", "life_lost"}
PILLZ = {"pillz_left", "pillz_lost"}
ITERATIONS = 300


# ---------------------------------------------------------------- one clash --

def without(state: State, drop) -> State:
    """The same board with the effects `drop` picks taken off every card."""
    keep = lambda row: tuple(e for e in row if not drop(e))
    return replace(state, players=tuple(
        replace(p, hand=tuple(replace(c, ability=keep(c.ability), bonus=keep(c.bonus)) for c in p.hand))
        for p in state.players))


def guesses(state: State):
    """The board, then the stand-ins for a pairing the engine refuses (two
    Power Exchanges, a Day/Night ability without the clock, an unread card's
    clan): without the effects in question, then without any ability."""
    yield state
    clock = {"day", "night"}
    yield without(state, lambda e: (
        e.stat.startswith(("exchange_", "impose_")) or e.stat == "infiltrated"
        or (state.day is None and (e.condition in clock or clock & set(e.gates)))))
    yield without(state, lambda e: True)


def _meet(state, i, j, bid0, bid1):
    for board in guesses(state):
        try:
            return clash(board, Move(i, bid0), Move(j, bid1))
        except ValueError:
            continue
    raise ValueError("No reading of this pairing resolves")


def _sensitivity(state, i, j):
    """What this pairing's effects read besides the cards: Bet thresholds, and
    whether life or pillz enter a multiplier."""
    effects = []
    for side, card in ((0, i), (1, j)):
        try:
            _, _, ability, bonus = _card_effects(state, side, card)
            effects += ability + bonus
        except ValueError:
            c = state.players[side].hand[card]
            effects += c.ability + c.bonus
    used = {e.multiplier for e in effects}
    return (sorted({e.threshold for e in effects if e.condition in ("bet_over", "bet_under")}),
            bool(used & LIFE), bool(used & PILLZ))


def _modify(value, amount, low, high):
    """engine._modify for arrays; `amount` is a number or an array >= 0."""
    if np.ndim(amount) == 0 and amount < 0:
        return np.minimum(value, np.maximum(low, value + amount))
    return np.maximum(value, np.minimum(high, value + amount))


def _finish(met, state, life, pillz, bid, fury):
    """engine.resolve's second half for arrays of boards and bids (all 1-D and
    of one length). Yields (indices, life, pillz, winner, running effects)."""
    attack = [np.maximum(0, _apply_array(met.modifiers(i, "attack"), met.power[i] * (bid[i] + 1)))
              for i in range(2)]
    contest = [b + 1 for b in bid] if met.tune_out else attack
    # An equal contest goes to Tie-Break, then fewer stars, then the leader.
    rank = [(met.tie[i], -met.cards[i].stars, i == state.leader) for i in range(2)]
    first = contest[0] > contest[1] if rank[1] > rank[0] else contest[0] >= contest[1]
    winner = np.where(first, 0, 1)
    gates = {g for row in met.active for e in row if e.stat in POST_ROUND for g in e.gates}
    code = winner
    if "killshot" in gates:
        code = code + 2 * (attack[0] >= 2 * attack[1]) + 4 * (attack[1] >= 2 * attack[0])
    if "perfect" in gates:
        margin = np.where(first, contest[0] - contest[1], contest[1] - contest[0])
        need = 1 if met.tune_out else np.where(first, max(1, met.power[0]), max(1, met.power[1]))
        loses_tie = np.where(first, rank[1] > rank[0], rank[0] > rank[1])
        code = code + 8 * (margin < need + loses_tie)
    damage = [max(0, _apply(met.modifiers(i, "damage"), met.damage[i])) for i in range(2)]
    for c in np.flatnonzero(np.bincount(code)):
        at = np.flatnonzero(code == c)
        w = int(c) & 1
        yield (at, *_after(met, state, w, (bool(c & 2), bool(c & 4)), bool(c & 8),
                           [x[at] for x in life], [x[at] for x in pillz],
                           [b[at] for b in bid], [f[at] for f in fury], damage), w)


def _apply_array(effects, value):
    for e in effects:
        value = _modify(value, e.amount, e.minimum, e.maximum)
    return value


def _after(met, state, winner, killshot, perfect, life, pillz, bid, fury, damage):
    loser = 1 - winner
    active = [tuple(e for e in row if e.stat not in POST_ROUND or (
        ("killshot" not in e.gates or killshot[i])
        and ("perfect" not in e.gates or (perfect and i == winner)))) for i, row in enumerate(met.active)]
    pillz = [pillz[i] - bid[i] - 3 * fury[i] for i in range(2)]
    dealt = [damage[i] + 2 * fury[i] for i in range(2)]
    life = list(life)
    life[loser] = np.maximum(0, life[loser] - dealt[winner])

    def triggered(owner, e):
        return (owner != winner if e.condition == "defeat" else
                True if e.condition == "victory or defeat" else owner == winner)
    if any(e.stat == "life" and "reanimate" in e.gates and triggered(loser, e) for e in active[loser]):
        life[loser] = np.maximum(1, life[loser])
    knocked = [life[i] == 0 for i in range(2)]
    installs = []
    for owner in (loser, winner):
        for e in active[owner]:
            if e.stat not in POST_ROUND or not triggered(owner, e):
                continue
            targets = (0, 1) if e.both else (1 - owner,) if e.opponent else (owner,)
            if e.stat in PERSISTENT:
                kind = PERSISTENT[e.stat][0]
                installs += [(t, Persistent(e.stat, PERSISTENT[e.stat][1],
                                            e.amount if kind in {"life", "both"} else 0,
                                            e.amount if kind in {"pillz", "both"} else 0,
                                            e.minimum, e.maximum, owner)) for t in targets]
                continue
            for t in targets:
                if e.stat == "recover_pillz":
                    stake = bid[t] + 1 + 3 * fury[t]
                    pillz[t] = pillz[t] + np.maximum(e.minimum, stake * e.amount // e.divisor)
                    continue
                if e.stat == "ko":
                    life[t] = np.zeros_like(life[t])
                    knocked[t] = np.ones_like(knocked[t])
                    continue
                amount = e.amount * dealt[owner] if e.multiplier == "damage_dealt" else e.amount
                if e.stat == "life":
                    new = np.maximum(0, _modify(life[t], amount, e.minimum, e.maximum))
                    if e.amount > 0:
                        new = np.where(knocked[t], life[t], new)
                    life[t] = new
                else:
                    pillz[t] = np.maximum(0, _modify(pillz[t], amount, e.minimum, e.maximum))

    down, reborn = [x == 0 for x in life], [False, False]
    def tick(t, p):
        if p.life and "life" not in met.cancelled[p.owner]:
            if p.kind == "rebirth":
                reborn[t] = True
            else:
                new = np.maximum(0, _modify(life[t], p.life, p.minimum, p.maximum))
                life[t] = np.where(knocked[t], life[t], new) if p.life > 0 else new
        if p.pillz and "pillz" not in met.cancelled[p.owner]:
            pillz[t] = np.maximum(0, _modify(pillz[t], p.pillz, p.minimum, p.maximum))
    running = []
    for t, player in enumerate(state.players):
        slots = {p.slot: p for p in player.effects}
        new = {p.slot: p for target, p in installs if target == t}
        for slot in sorted(set(slots) | set(new)):
            fresh = new.get(slot)
            if fresh is not None and PERSISTENT[fresh.kind][2]:
                tick(t, fresh)
            elif slot in slots:
                tick(t, slots[slot])
            if fresh is not None:
                slots[slot] = fresh
        if reborn[t]:
            life[t] = np.where(down[t], 1, life[t])
        running.append(tuple(slots[s] for s in sorted(slots)))
    for t, e in per_round(state):
        new = np.maximum(0, _modify(pillz[t], e.amount, e.minimum, e.maximum))
        pillz[t] = np.where((life[0] > 0) & (life[1] > 0), new, pillz[t])
    return life, pillz, tuple(running)


def distinct(rows):
    """The different columns of small whole-number rows, and which one each
    column is. A lookup table instead of a sort (which took 40% of the time)."""
    sizes = [int(r.max()) + 1 for r in rows]
    key = np.zeros(len(rows[0]), np.int64)
    for r, size in zip(rows, sizes):
        key = key * size + r
    space = int(np.prod(sizes, dtype=np.int64))
    if space > 8_000_000:
        found, back = np.unique(key, return_inverse=True)
        back = back.ravel()
    else:
        seen = np.zeros(space, bool)
        seen[key] = True
        found = np.flatnonzero(seen)
        place = np.zeros(space, np.int32)
        place[found] = np.arange(len(found), dtype=np.int32)
        back = place[key]
    out = np.empty((len(rows), len(found)), np.int32)
    for k in range(len(rows) - 1, -1, -1):
        found, out[k] = np.divmod(found, sizes[k])
    return out, back


def outcomes(state, i, j, life, pillz, bid, fury):
    """Every result of card i against card j, for 1-D arrays of boards and bids.

    Yields (indices, life after, pillz after, next board's template)."""
    thresholds, on_life, on_pillz = _sensitivity(state, i, j)
    parts = [np.searchsorted(2 * np.array(thresholds), 2 * (b + 1), side="left") * 2
             + np.isin(b + 1, thresholds) for b in bid] if thresholds else []
    parts += list(life) if on_life else []
    parts += list(pillz) if on_pillz else []
    if parts:
        kinds, group = distinct(parts)
        # Sorting 16-bit numbers takes linear time.
        group = group.astype(np.uint16) if kinds.shape[1] < 65536 else group
        order = np.argsort(group, kind="stable")
        pieces = np.split(order, np.flatnonzero(np.diff(group[order])) + 1)
    else:
        pieces = [None]
    for piece in pieces:
        take = (lambda x: x) if piece is None else (lambda x, p=piece: x[p])
        L, P, B, F = ([take(x) for x in pair] for pair in (life, pillz, bid, fury))
        if not len(L[0]):
            continue
        board = state
        if on_life or on_pillz:
            board = replace(state, players=tuple(
                replace(p, life=int(L[s][0]), pillz=int(P[s][0]))
                for s, p in enumerate(state.players)))
        met = _meet(board, i, j, int(B[0][0]), int(B[1][0]))
        for at, l, z, running, won in _finish(met, state, L, P, B, F):
            after = State(tuple(replace(p, life=1, pillz=0, used=p.used + ((i, j)[s],),
                                        last_won=s == won, effects=running[s])
                                for s, p in enumerate(state.players)),
                          1 - state.leader, state.round + 1, state.day)
            yield (at if piece is None else piece[at]), l, z, after


# ------------------------------------------------------------- bidding games --

def bids(most: int):
    """(bid, fury) of every move with up to `most` pillz: plain, then Fury."""
    plain = np.arange(most + 1, dtype=np.int32)
    fury = np.arange(max(0, most - 2), dtype=np.int32)
    return (np.concatenate([plain, fury]),
            np.concatenate([np.zeros(len(plain), np.int32), np.ones(len(fury), np.int32)]))


def solve(matrix, row_ok, col_ok, iterations=ITERATIONS):
    """Zero-sum games in one batch: matrix [n, rows, cols] pays side 0.

    Returns (rows' mix, columns' mix, value, error), where the true value is
    within `error` of `value`. Regret matching+ with alternating updates."""
    m = matrix.astype(np.float32)
    n, rows, cols = m.shape
    ro, co = row_ok.astype(np.float32), col_ok.astype(np.float32)
    low = np.where(col_ok[:, None, :], m, 2).min(2)        # each row's worst case
    high = np.where(row_ok[:, :, None], m, -1).max(1)      # each column's
    low[~row_ok], high[~col_ok] = -1, 2
    r, c = low.argmax(1), high.argmin(1)
    every = np.arange(n)
    p, q = np.zeros((n, rows), np.float32), np.zeros((n, cols), np.float32)
    p[every, r] = 1
    q[every, c] = 1
    bottom, top = low[every, r], high[every, c]
    todo = np.flatnonzero(top - bottom > 1e-6)             # no pure answer
    if len(todo):
        a, ro, co = m[todo], ro[todo], co[todo]
        a = a * ro[:, :, None] * co[:, None, :]
        at = a.transpose(0, 2, 1)
        reg_p, reg_q = np.zeros_like(ro), np.zeros_like(co)
        sum_p, sum_q = np.zeros_like(ro), np.zeros_like(co)

        def mix(reg, ok):
            total = reg.sum(1, keepdims=True)
            return np.where(total > 0, reg / np.maximum(total, 1e-12), ok / ok.sum(1, keepdims=True))
        y = mix(reg_q, co)
        for t in range(1, iterations + 1):
            x = mix(reg_p, ro)
            gain = np.matmul(a, y[:, :, None])[:, :, 0]
            reg_p = np.maximum(0, reg_p + (gain - (x * gain).sum(1, keepdims=True)) * ro)
            x = mix(reg_p, ro)
            loss = np.matmul(at, x[:, :, None])[:, :, 0]
            reg_q = np.maximum(0, reg_q + ((y * loss).sum(1, keepdims=True) - loss) * co)
            y = mix(reg_q, co)
            sum_p += t * t * x
            sum_q += t * t * y
        x = sum_p / sum_p.sum(1, keepdims=True)
        y = sum_q / sum_q.sum(1, keepdims=True)
        bottom[todo] = np.where(co > 0, np.matmul(at, x[:, :, None])[:, :, 0], 2).min(1)
        top[todo] = np.where(ro > 0, np.matmul(a, y[:, :, None])[:, :, 0], -1).max(1)
        p[todo], q[todo] = x, y
    return p, q, (bottom + top) / 2, (top - bottom) / 2


def finished(life, level=.5):
    """Side 0's result once a match is over; `level` is that of equal lives
    (engine.tie_value)."""
    return (life[0] > life[1]) + level * (life[0] == life[1])


def one_by_one(leaf, jobs):
    return (leaf(*job) for job in jobs)


def tables(state, life, pillz, leaf, cards=None, spread=one_by_one):
    """Side 0's win chance for every card and bid of this round.

    Returns {(i, j): array [boards, side 0's bids, side 1's bids]}; bids a
    board can't pay are junk there and masked by solve(). `spread(leaf, jobs)`
    values the next round's boards (the planner uses it to share them out over
    the processor's cores)."""
    n = len(life[0])
    level = tie_value(state)
    moves = [bids(int(z.max())) for z in pillz]
    shape = (n, len(moves[0][0]), len(moves[1][0]))
    ok = [(b + 3 * f)[None] <= z[:, None] for (b, f), z in zip(moves, pillz)]
    index = np.flatnonzero(ok[0][:, :, None] & ok[1][:, None, :])
    rest, c = np.divmod(index, shape[2])
    k, r = np.divmod(rest, shape[1])
    flat = ([x.take(k) for x in (*life, *pillz)]
            + [moves[0][0].take(r), moves[1][0].take(c), moves[0][1].take(r), moves[1][1].take(c)])
    left = [[c for c in range(len(p.hand)) if c not in p.used] for p in state.players]
    out, waiting = {}, {}
    for i in left[0]:
        for j in left[1]:
            if cards is not None and (i, j) not in cards:
                continue
            table = np.zeros(n * shape[1] * shape[2], np.float32)
            out[i, j] = table.reshape(shape)
            for at, l, z, after in outcomes(state, i, j, flat[:2], flat[2:4], flat[4:6], flat[6:]):
                over = after.round > len(state.players[0].hand)
                done = np.ones(len(at), bool) if over else (l[0] == 0) | (l[1] == 0)
                table[index[at[done]]] = finished(l, level)[done]
                if not done.all():
                    go = ~done
                    waiting.setdefault(after, []).append(
                        (table, index[at[go]], np.stack([l[0][go], l[1][go], z[0][go], z[1][go]])))
    jobs, backs = [], []
    for after, parts in waiting.items():
        # Each different (life, life, pillz, pillz) is valued once.
        u, back = distinct(np.concatenate([p[2] for p in parts], 1))
        jobs.append((after, [u[0], u[1]], [u[2], u[3]]))
        backs.append((parts, back))
    for (parts, back), found in zip(backs, spread(leaf, jobs)):
        value, start = np.asarray(found, np.float32)[back], 0
        for table, where, block in parts:
            table[where] = value[start:start + block.shape[1]]
            start += block.shape[1]
    return out, moves


def games(state, tabs, moves, pillz):
    """The round's bidding games: one per card the leader may show.

    Yields (card, matrix, rows ok, cols ok, side 0's moves, side 1's moves)."""
    ok = [(b + 3 * f)[None] <= z[:, None] for (b, f), z in zip(moves, pillz)]
    named = [[(int(b), bool(f)) for b, f in zip(*m)] for m in moves]
    lead = state.leader
    for card in sorted({k[lead] for k in tabs}):
        answers = sorted(k for k in tabs if k[lead] == card)
        matrix = np.concatenate([tabs[k] for k in answers], axis=2 if lead == 0 else 1)
        many = [ok[0], ok[1]]
        many[1 - lead] = np.concatenate([ok[1 - lead]] * len(answers), 1)
        sides = [[(card, *m) for m in named[lead]],
                 [(k[1 - lead], *m) for k in answers for m in named[1 - lead]]]
        yield card, matrix, many[0], many[1], sides[lead], sides[1 - lead]


@dataclass(frozen=True)
class Habit:
    """Side 1 bids like real players do with probability `share` each round,
    and perfectly otherwise (a restricted Nash response).

    Perfect play alone calls every move of a lost board equal and expects no
    mistakes. This finds the move people most often answer badly, while the
    perfect share keeps it from being easy to beat. `bids` is human_policy's
    table: chance of each share-of-pillz bin by rounds left, leading or not."""
    share: float
    bids: tuple
    fury: float

    @classmethod
    def from_policy(cls, policy, share):
        return cls(share, tuple(sorted((k, tuple(v)) for k, v in policy["bids"].items())), policy["fury"])


@lru_cache(maxsize=512)
def _habit_table(habit, most, rounds_left, leads):
    """[pillz in hand 0..most, move in bids(most)] -> chance a person makes it."""
    from .human_policy import bid_probs
    amount, fury = bids(most)
    model = {"bids": dict(habit.bids)}
    out = np.zeros((most + 1, len(amount)), np.float32)
    for have in range(most + 1):
        if rounds_left == 1:            # the last round: everything goes in
            f = min(1, 3 * habit.fury) if have >= 3 else 0
            out[have, have] = 1 - f
            if f:
                out[have, most + 1 + have - 3] = f
            continue
        for k, chance in enumerate(bid_probs(model, have, rounds_left, leads)):
            f = habit.fury if have - k >= 3 else 0
            out[have, k] = chance * (1 - f)
            if f:
                out[have, most + 1 + k] = chance * f
    return out


def played(state, tabs, moves, pillz, habit=None, iterations=ITERATIONS):
    """Solve this round's games: [(card shown, side 0's mix, side 1's mix,
    value, error, side 0's moves, side 1's moves)], one per card."""
    out = []
    for card, matrix, rows, cols, mine, theirs in games(state, tabs, moves, pillz):
        if habit is not None and habit.share:
            left = len(state.players[1].hand) - len(state.players[1].used)
            table = _habit_table(habit, int(pillz[1].max()), left, state.leader == 1)[pillz[1]]
            answers = matrix.shape[2] // table.shape[1]
            usual = np.tile(table, (1, answers)) / answers
            against = np.einsum("nrc,nc->nr", np.where(cols[:, None, :], matrix, 0), usual)
            matrix = (1 - habit.share) * matrix + habit.share * against[:, :, None]
        p, q, v, err = solve(matrix, rows, cols, iterations)
        out.append((card, p, q, v, err, mine, theirs))
    return out


def lead_value(state, solved, habit=None):
    """The board's value once each card the leader may show is solved."""
    each = np.stack([g[3] for g in solved])
    if state.leader == 0:
        return each.max(0)
    share = habit.share if habit is not None else 0
    return (1 - share) * each.min(0) + share * each.mean(0)


def value(state, life, pillz, leaf=None, habit=None, iterations=ITERATIONS, chunk=400_000):
    """Side 0's win chance on each board, both sides playing perfectly (or
    side 1 with a Habit).

    `leaf(template, life, pillz)` values the boards of the next round; by
    default they are solved too, all the way to round 4."""
    leaf = leaf or partial(value, habit=habit, iterations=iterations)
    life, pillz = [np.asarray(x, np.int32) for x in life], [np.asarray(x, np.int32) for x in pillz]
    n = len(life[0])
    moves = [len(bids(int(z.max()))[0]) for z in pillz]
    step = max(1, chunk // (moves[0] * moves[1]))
    if n > step:
        # Boards with alike pillz together keep each table small.
        order = np.lexsort((pillz[1], pillz[0]))
        out = np.zeros(n, np.float32)
        for k in range(0, n, step):
            at = order[k:k + step]
            out[at] = value(state, [x[at] for x in life], [x[at] for x in pillz], leaf, habit, iterations, chunk)
        return out
    tabs, moves = tables(state, life, pillz, leaf)
    return lead_value(state, played(state, tabs, moves, pillz, habit, iterations), habit)


def win_chance(state: State, habit=None) -> float:
    """Side 0's win chance on one board, solved to the end."""
    a, b = state.players
    if state.terminal:
        return final_value(state)
    return float(value(state, [[a.life], [b.life]], [[a.pillz], [b.pillz]], habit=habit)[0])
