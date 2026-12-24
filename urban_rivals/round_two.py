"""The network that values a board at the start of round 2, for round-1 plans.

Rounds 2-4 are solved exactly (exact.py); round 1 leads to a few thousand
different round-2 boards, about 20-30 seconds of solving on every core, too slow
for a live turn. So those boards are solved in advance on dealt hands and a
network learns the answers. Unlike value_model, trained on who happened to win
a self-play match, every example here is the solved win chance itself.

    python -m urban_rivals.round_two generate --hours 8 --workers 10
    python -m urban_rivals.round_two train

The solved boards are stored as States, so the inputs below can change without
solving anything again. Inputs come from the engine: for every pair of cards
left, their stats after all abilities and what a win or loss does.

A change of the rules (engine.ENGINE_REVISION) does make the answers old: both
commands refuse a folder solved under other rules. Start a new one (--folder).
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import os
from pathlib import Path
import pickle
import random
import time
import zlib

import numpy as np

from . import exact
from .engine import ENGINE_REVISION, State, _apply

FOLDER = Path("local") / "round-two"
DEFAULT_PATH = Path("local") / "round_two_model.npz"
LIVES, PILLZ = 26, 21
VERSION = 2


# ------------------------------------------------------------------- inputs --

def _contexts(state, i, j):
    """The pairing now, and next round after a win or a loss (the lead passes)."""
    nominal = [replace(p, life=10, pillz=10) for p in state.players]
    yield replace(state, players=tuple(nominal))
    if state.round >= len(nominal[0].hand):
        return
    spare = [next(c for c in range(len(p.hand)) if c not in p.used and c != card)
             for p, card in zip(nominal, (i, j))]
    for won in (True, False):
        yield State(tuple(replace(p, used=p.used + (spare[s],), last_won=won == (s == 0))
                          for s, p in enumerate(nominal)), 1 - state.leader, state.round + 1, state.day)


def _pair(state, i, j):
    """What the engine says about card i against card j (see _contexts)."""
    ten, three, zero = np.array([10], np.int32), np.array([3], np.int32), np.array([0], np.int32)
    out = []
    for board in _contexts(state, i, j):
        met = exact._meet(board, i, j, 3, 3)
        attack = [_apply(met.modifiers(s, "attack"), met.power[s] * 4) for s in range(2)]
        damage = [max(0, _apply(met.modifiers(s, "damage"), met.damage[s])) for s in range(2)]
        out += [met.power[0] / 10, met.power[1] / 10, (attack[0] - 4 * met.power[0]) / 10,
                (attack[1] - 4 * met.power[1]) / 10, damage[0] / 10, damage[1] / 10,
                float(met.tune_out), float(met.tie[0]) - float(met.tie[1]),
                (met.cards[1].stars - met.cards[0].stars) / 5]
        for winner in (0, 1):
            for big in (False, True):       # an ordinary win, then a Killshot/Perfect one
                life, pillz, running = exact._after(
                    met, board, winner, (big and winner == 0, big and winner == 1), big,
                    [ten, ten], [ten, ten], [three, three], [zero, zero], damage)
                out += [(int(x[0]) - 10) / 10 for x in life] + [(int(x[0]) - 7) / 10 for x in pillz]
                for effects in running:
                    out += [sum(e.life for e in effects) / 5, sum(e.pillz for e in effects) / 5]
    return out


def template_inputs(state, swapped=False):
    """(inputs of the board itself, inputs of each pair [mine, theirs, :]).
    swapped: a training board seen from the other seat (see _inputs_of)."""
    board = [float(swapped), float(state.leader == 0), .5 if state.day is None else float(state.day)]
    for p in state.players:
        board += [.5 if p.last_won is None else float(p.last_won),
                  sum(e.life for e in p.effects) / 5, sum(e.pillz for e in p.effects) / 5,
                  max([e.minimum for e in p.effects if e.life < 0], default=0) / 10,
                  max([e.maximum for e in p.effects if e.life > 0], default=0) / 20]
    left = [[c for c in range(len(p.hand)) if c not in p.used] for p in state.players]
    pairs = [[_pair(state, i, j) for j in left[1]] for i in left[0]]
    return np.array(board, np.float32), np.array(pairs, np.float32)


def board_inputs(life, pillz, xp=np):
    """Life and pillz as numbers and as one switch per value (one pill or one
    life often decides a match, which plain numbers hide from a network)."""
    a, b, x, y = (*life, *pillz)
    plain = [a / 20, b / 20, x / 12, y / 12, (a - b) / 20, (x - y) / 12]
    if xp is np:
        eye = lambda v, n: np.eye(n, dtype=np.float32)[np.minimum(v, n - 1)]
        return np.concatenate([np.stack(plain, 1).astype(np.float32),
                               eye(a, LIVES), eye(b, LIVES), eye(x, PILLZ), eye(y, PILLZ)], 1)
    import torch
    eye = lambda v, n: torch.nn.functional.one_hot(v.clamp(max=n - 1), n).float()
    return torch.cat([torch.stack([v.float() for v in plain], 1),
                      eye(a, LIVES), eye(b, LIVES), eye(x, PILLZ), eye(y, PILLZ)], 1)


# -------------------------------------------------------------------- model --

class RoundTwoModel:
    """The trained network in numpy: a `leaf` for exact.tables in round 1."""

    def __init__(self, path):
        data = np.load(path)
        if int(data["version"]) != VERSION:
            raise ValueError("Round-2 model has other inputs")
        self.w = {k: data[k] for k in data.files}
        self.share = float(data["share"])
        self._known = {}

    def _run(self, name, x):
        k = 0
        while f"{name}{k}w" in self.w:
            x = x @ self.w[f"{name}{k}w"] + self.w[f"{name}{k}b"]
            k += 1
            if f"{name}{k}w" in self.w or name != "head":
                x = np.maximum(x, 0)
        return x

    def embed(self, state):
        key = replace(state, players=tuple(replace(p, life=1, pillz=0) for p in state.players))
        if key not in self._known:
            if len(self._known) > 20_000:
                self._known.clear()
            board, pairs = template_inputs(state)
            h = self._run("pair", (pairs - self.w["mean"]) / self.w["std"])
            pool = lambda x, axis: np.concatenate([x.mean(axis), x.max(axis), x.min(axis)], -1)
            self._known[key] = np.concatenate(
                [board, pool(self._run("mine", pool(h, 1)), 0), pool(self._run("theirs", pool(h, 0)), 0)])
        return self._known[key]

    def value(self, state, life, pillz):
        x = board_inputs([np.asarray(v) for v in life], [np.asarray(v) for v in pillz])
        x = np.concatenate([np.broadcast_to(self.embed(state), (len(x), len(self.embed(state)))), x], 1)
        return 1 / (1 + np.exp(-np.clip(self._run("head", x)[:, 0], -30, 30)))


_LOADED: dict = {}


def load(path=None):
    """The installed round-2 model, or None (UR_AGENT_ROUND_TWO picks another file)."""
    target = Path(path or os.environ.get("UR_AGENT_ROUND_TWO") or DEFAULT_PATH)
    key = (str(target), target.stat().st_mtime if target.exists() else None)
    if key not in _LOADED:
        try:
            _LOADED[key] = RoundTwoModel(target) if target.exists() else None
        except (ValueError, KeyError, OSError):
            _LOADED[key] = None
    return _LOADED[key]


# --------------------------------------------------------------------- data --

def _low_priority():
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        me = ctypes.c_void_p(k.GetCurrentProcess())
        if k.GetPriorityClass(me) != 0x40:          # idle already (yield_to_play.py): stay there
            k.SetPriorityClass(me, 0x4000)          # below normal


def reachable(state, i, j):
    """Every round-2 board after card i meets card j, by template:
    [(template, life, pillz)], matches already over left out."""
    moves = [exact.bids(p.pillz) for p in state.players]
    r, c = (g.ravel() for g in np.meshgrid(*(np.arange(len(m[0])) for m in moves), indexing="ij"))
    bid, fury = [moves[0][0][r], moves[1][0][c]], [moves[0][1][r], moves[1][1][c]]
    full = [[np.full(len(r), getattr(p, name), np.int32) for p in state.players] for name in ("life", "pillz")]
    found = {}
    for _, life, pillz, after in exact.outcomes(state, i, j, *full, bid, fury):
        found.setdefault(after, []).append(np.stack([*life, *pillz]))
    out = []
    for after, parts in found.items():
        u = np.unique(np.concatenate(parts, 1), axis=1).astype(np.int32)
        u = u[:, (u[0] > 0) & (u[1] > 0)]
        if u.shape[1]:
            out.append((after, u[:2], u[2:]))
    return out


BOARDS = 10


def solve_batch(args):
    """`count` dealt hands, one random pairing and result each, solved exactly
    at BOARDS of its lives and pillz. New hands teach most: 8 boards a hand did
    nearly as well as all 180 (7.0 points off against 6.6), at a third the cost."""
    seed, count, test, share = args
    from . import human_policy
    from .selfplay import hand_pool
    policy = human_policy.load()
    habit = exact.Habit.from_policy(policy, share) if share else None
    rng = random.Random(seed)
    out = []
    while len(out) < count:
        start = State(hand_pool().deal(rng, test=test), leader=rng.randrange(2), day=rng.random() < .5)
        try:
            boards = reachable(start, rng.randrange(4), rng.randrange(4))
            if not boards:
                continue
            after, life, pillz = rng.choice(boards)
            pick = sorted(rng.sample(range(life.shape[1]), min(BOARDS, life.shape[1])))
            life, pillz = life[:, pick], pillz[:, pick]
            value = exact.value(after, life, pillz, habit=habit, iterations=40)
        except ValueError:
            continue
        out.append((after, np.concatenate([life, pillz]).astype(np.int8), value.astype(np.float32)))
    return out


def solved(path):
    """A file of solved boards, if today's rules made it."""
    data = pickle.loads(Path(path).read_bytes())
    if data.get("rules") != ENGINE_REVISION:
        raise ValueError(f"{path} was solved under other rules ({data.get('rules', 'before v4')}, "
                         f"now {ENGINE_REVISION}); use a new --folder")
    return data


def generate(hours, workers=10, folder=FOLDER, share=.25, per_file=1600, test_files=2, log=print):
    """Solve boards until the time is up. Files are complete or absent, so a
    stopped run carries on where it was. test-*: hands never trained on."""
    from concurrent.futures import ProcessPoolExecutor
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for path in folder.glob("t*-*.pkl"):
        solved(path)
    until = time.time() + hours * 3600
    small = 5
    with ProcessPoolExecutor(workers, initializer=_low_priority) as pool:
        for k in range(100_000):
            # Every tenth file is a test file until there are enough.
            test = k % 10 == 0 and k // 10 < test_files
            path = folder / f"{'test' if test else 'train'}-{k:05d}.pkl"
            if path.exists():
                continue
            if time.time() > until:
                break
            began = time.time()
            jobs = [(zlib.crc32(f"{k}/{b}".encode()), small, test, share) for b in range(per_file // small)]
            rows = [x for part in pool.map(solve_batch, jobs) for x in part]
            partial = path.with_suffix(".part")
            partial.write_bytes(pickle.dumps({"rules": ENGINE_REVISION, "share": share, "rows": rows}))
            partial.replace(path)
            log(f"{time.strftime('%H:%M')} {path.name}: {len(rows)} situations, "
                f"{sum(len(r[2]) for r in rows)} boards, {time.time() - began:.0f}s", flush=True)


def _inputs_of(path):
    """One data file as arrays, kept beside it (…-v<VERSION>-<rules>.npz). Training
    boards are there twice, the second time from the other seat with 1 - value
    and a flag: only the opponent is taken to bid like a person, so the two
    are not quite opposite."""
    from .value_model import mirrored
    path = Path(path)
    kept = path.with_name(f"{path.stem}-v{VERSION}-{ENGINE_REVISION}.npz")
    if not kept.exists():
        data = solved(path)
        rows = [(r[0], r[1], r[2], False) for r in data["rows"]]
        if path.name.startswith("train"):
            rows += [(mirrored(t), res[[1, 0, 3, 2]], 1 - v, True) for t, res, v, _ in rows]
        made = [template_inputs(r[0], r[3]) for r in rows]
        np.savez(kept, board=np.stack([m[0] for m in made]), pairs=np.stack([m[1] for m in made]),
                 of=np.repeat(np.arange(len(made)), [len(r[2]) for r in rows]),
                 res=np.concatenate([r[1] for r in rows], 1), value=np.concatenate([r[2] for r in rows]),
                 share=data["share"])
    with np.load(kept) as d:
        return {k: d[k] for k in d.files}


# ----------------------------------------------------------------- training --

def _network(board_width, pair_width, size=128, head=512, dropout=.1):
    from torch import nn
    import torch

    def stack(*widths, last=True):
        layers = []
        for k, (a, b) in enumerate(zip(widths, widths[1:])):
            layers.append(nn.Linear(a, b))
            if last or k < len(widths) - 2:
                layers += [nn.ReLU(), nn.Dropout(dropout)]
        return nn.Sequential(*layers)

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.pair = stack(pair_width, size, size)
            self.mine = stack(3 * size, size)
            self.theirs = stack(3 * size, size)
            extra = 6 + 2 * LIVES + 2 * PILLZ
            self.head = stack(board_width + 6 * size + extra, head, head, head // 2, 1, last=False)

        def forward(self, board, pairs, of, res):
            pool = lambda x, d: torch.cat([x.mean(d), x.amax(d), x.amin(d)], -1)
            h = self.pair(pairs)
            t = torch.cat([board, pool(self.mine(pool(h, 2)), 1), pool(self.theirs(pool(h, 1)), 1)], 1)
            return self.head(torch.cat([t[of], board_inputs(res[:2], res[2:], torch)], 1)).squeeze(1)
    return Net()


def train(folder=FOLDER, out=DEFAULT_PATH, epochs=40, lr=1.5e-3, situations=192, workers=8, log=print):
    """Fit the network to the solved boards; the epoch closest to the test
    hands' answers is kept. Error is in win-chance points (0-1)."""
    from concurrent.futures import ProcessPoolExecutor
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    files = sorted(Path(folder).glob("t*-*.pkl"))
    with ProcessPoolExecutor(workers, initializer=_low_priority) as pool:
        loaded = list(pool.map(_inputs_of, files))
    share = {float(d["share"]) for d in loaded}
    if len(share) != 1:
        raise ValueError("The data mixes different human shares")

    def join(name):
        parts = [d for f, d in zip(files, loaded) if f.name.startswith(name)]
        if not parts:
            raise ValueError(f"No {name} files in {folder}")
        shift = np.cumsum([0] + [len(d["board"]) for d in parts])
        return {"board": np.concatenate([d["board"] for d in parts]), "pairs": np.concatenate([d["pairs"] for d in parts]),
                "of": np.concatenate([d["of"] + s for d, s in zip(parts, shift)]),
                "res": np.concatenate([d["res"] for d in parts], 1), "value": np.concatenate([d["value"] for d in parts])}
    sets = {name: join(name) for name in ("train", "test")}
    flat = sets["train"]["pairs"].reshape(-1, sets["train"]["pairs"].shape[-1])
    mean, std = flat.mean(0), flat.std(0)
    std = np.where(std < 1e-4, 1, std)
    put = lambda d: {"board": torch.from_numpy(d["board"]).to(device),
                     "pairs": torch.from_numpy((d["pairs"] - mean) / std).float().to(device),
                     "res": torch.from_numpy(d["res"].astype(np.int64)).to(device),
                     "value": torch.from_numpy(d["value"]).to(device),
                     "start": np.concatenate([[0], np.cumsum(np.bincount(d["of"], minlength=len(d["board"])))])}
    data = {k: put(v) for k, v in sets.items()}
    net = _network(data["train"]["board"].shape[1], flat.shape[1]).to(device)
    n = len(data["train"]["board"])
    steps = epochs * max(1, n // situations)
    opt = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=1e-3)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, lr, total_steps=steps + 1, pct_start=.1)

    def loss_fn(out, y, of):        # every situation counts alike, however many boards it has
        each = torch.nn.functional.binary_cross_entropy_with_logits(out, y, reduction="none")
        return (each / torch.bincount(of)[of]).sum() / (of[-1] + 1)
    rng = np.random.default_rng(0)

    def batch(d, pick):
        start = d["start"]
        of = np.repeat(np.arange(len(pick)), start[pick + 1] - start[pick])
        rows = np.concatenate([np.arange(start[p], start[p + 1]) for p in pick])
        rows = torch.from_numpy(rows).to(device)
        where = torch.from_numpy(pick).to(device)
        return (d["board"][where], d["pairs"][where], torch.from_numpy(of).to(device), d["res"][:, rows]), d["value"][rows]

    def errors(d):
        net.eval()
        with torch.no_grad():
            off = [(torch.sigmoid(net(*x)) - y).abs() for x, y in
                   (batch(d, p) for p in np.array_split(np.arange(len(d["board"])), max(1, len(d["board"]) // 200)))]
        return float(torch.cat(off).mean())
    best, history, began = None, [], time.time()
    for epoch in range(1, epochs + 1):
        net.train()
        order = rng.permutation(n)
        for k in range(0, n - situations + 1, situations):
            x, y = batch(data["train"], order[k:k + situations])
            opt.zero_grad()
            loss_fn(net(*x), y, x[2]).backward()
            opt.step()
            sched.step()
        test = errors(data["test"])
        history.append(test)
        if best is None or test < best[0]:
            best = (test, epoch, {k: v.detach().cpu().clone() for k, v in net.state_dict().items()})
        if epoch % 5 == 0 or epoch == epochs:
            log(f"epoch {epoch}: off by {100 * test:.2f} points on new hands "
                f"({100 * errors(data['train']):.2f} on trained ones)", flush=True)
    weights = {}
    for name in ("pair", "mine", "theirs", "head"):
        ids = sorted({int(k.split(".")[1]) for k in best[2] if k.startswith(name + ".")})
        for k, layer in enumerate(ids):
            weights[f"{name}{k}w"] = best[2][f"{name}.{layer}.weight"].numpy().T
            weights[f"{name}{k}b"] = best[2][f"{name}.{layer}.bias"].numpy()
    np.savez(out, mean=mean, std=std, version=VERSION, share=share.pop(), **weights)
    return {"situations": n, "boards": len(sets["train"]["value"]), "test_situations": len(data["test"]["board"]),
            "off_by": round(best[0], 4), "epoch": best[1], "seconds": round(time.time() - began), "out": str(out)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--hours", type=float, default=8)
    g.add_argument("--workers", type=int, default=10)
    g.add_argument("--share", type=float, default=.25)
    g.add_argument("--folder", default=str(FOLDER))
    g.add_argument("--per-file", type=int, default=400)
    t = sub.add_parser("train")
    t.add_argument("--folder", default=str(FOLDER))
    t.add_argument("--out", default=str(DEFAULT_PATH))
    t.add_argument("--epochs", type=int, default=40)
    a = ap.parse_args()
    if a.command == "generate":
        generate(a.hours, a.workers, a.folder, a.share, a.per_file)
    else:
        print(train(a.folder, a.out, a.epochs))


if __name__ == "__main__":
    for _name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(_name, "1")
    main()
