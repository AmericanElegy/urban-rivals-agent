"""Learned win-probability model for the planner.

The planner values each outcome of the current round by the chance of winning
the match from there. Rollouts estimate that by playing the rest out at random
a few dozen times: slow and noisy. This module instead encodes a position as a
fixed-length vector and asks a small neural network trained on millions of
self-play positions (see selfplay.py and train_value.py). Training uses the GPU
through PyTorch; running the model needs only numpy, so the bridge stays light.

Every feature is computed from the engine's own card data, so cards the model
never saw in training are still described by their stats and effects.
"""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from .engine import PERSISTENT, Card, State, effective_clans

FEATURE_VERSION = 1
DEFAULT_PATH = Path("local") / "value_model.npz"
CANDIDATE_PATH = Path("local") / "value_model-candidate.npz"

_STATS = ("power", "damage", "attack", "life", "pillz")
_FLAGS = (
    ("stop_ability",), ("stop_bonus",),
    ("protect_power", "protect_damage", "protect_attack", "protect_ability", "protect_bonus"),
    ("cancel_power", "cancel_damage", "cancel_attack", "cancel_life", "cancel_pillz"),
    ("copy_ability", "copy_bonus", "copy_power", "copy_damage"),
    ("exchange_power", "exchange_damage", "impose_power", "impose_damage"),
    ("tune_out",), ("ko",), ("recover_pillz",),
)
EFFECT_WIDTH = 2 * len(_STATS) + 2 + len(_FLAGS) + 2
CARD_WIDTH = 4 + 2 * EFFECT_WIDTH + 1
GLOBAL_WIDTH = 15
WIDTH = GLOBAL_WIDTH + 2 * 4 * CARD_WIDTH


def _effect_print(effects) -> list[float]:
    """Summary of a card's ability or bonus.

    Unconditional effects count fully; conditional or scaled ones count half,
    since they apply only some of the time.
    """
    own = dict.fromkeys(_STATS, 0.0)
    opp = dict.fromkeys(_STATS, 0.0)
    lasting_life = lasting_pillz = 0.0
    flags = [0.0] * len(_FLAGS)
    conditional = 0.0
    scaled = 0.0
    for e in effects:
        weight = 1.0 if (e.condition == "always" and not e.gates) else 0.5
        if e.condition != "always" or e.gates:
            conditional = 1.0
        if e.multiplier != "none":
            scaled = 1.0
        if e.stat in own:
            target = opp if e.opponent else own
            target[e.stat] += weight * e.amount / 10
            if e.both:
                (own if e.opponent else opp)[e.stat] += weight * e.amount / 10
        elif e.stat in PERSISTENT:
            resource = PERSISTENT[e.stat][0]
            sign = -1 if e.opponent else 1
            if resource in ("life", "both"):
                lasting_life += sign * weight * e.amount / 5
            if resource in ("pillz", "both"):
                lasting_pillz += sign * weight * e.amount / 5
        for i, group in enumerate(_FLAGS):
            if e.stat in group:
                flags[i] = 1.0
    return ([own[s] for s in _STATS] + [opp[s] for s in _STATS]
            + [lasting_life, lasting_pillz] + flags + [conditional, scaled])


@lru_cache(maxsize=20_000)
def card_print(card: Card) -> tuple[float, ...]:
    return tuple([card.power / 10, card.damage / 10, card.stars / 5, 1.0]
                 + _effect_print(card.ability) + _effect_print(card.bonus))


def _player_cards(player) -> list[float]:
    clans = effective_clans(player.hand)
    rows = []
    for i, card in enumerate(player.hand):
        if i in player.used:
            continue
        bonus_on = sum(c == clans[i] for c in clans) >= 2
        base = list(card_print(card))
        if not bonus_on:
            start = 4 + EFFECT_WIDTH
            base[start:start + EFFECT_WIDTH] = [0.0] * EFFECT_WIDTH
        rows.append((card.power, card.damage, base + [float(bonus_on)]))
    # Order-free: strongest remaining cards first, played cards dropped.
    rows.sort(key=lambda r: (-r[0], -r[1]))
    out = []
    for _, _, row in rows:
        out += row
    out += [0.0] * (4 * CARD_WIDTH - len(out))
    return out


def _running(player) -> tuple[float, float]:
    life = sum(p.life for p in player.effects) / 5
    pillz = sum(p.pillz for p in player.effects) / 5
    return life, pillz


def features(state: State) -> list[float]:
    """Fixed-length description of a position, from side 0's point of view."""
    a, b = state.players
    vec = [
        state.round / 4, float(state.leader == 0),
        float(a.last_won is True), float(a.last_won is False),
        a.life / 20, b.life / 20, a.pillz / 12, b.pillz / 12,
        (a.life - b.life) / 20, (a.pillz - b.pillz) / 12,
        *_running(a), *_running(b),
        float(state.day is True),
    ]
    return vec + _player_cards(a) + _player_cards(b)


def mirrored(state: State) -> State:
    """The same position seen from the other seat (for symmetric training)."""
    from dataclasses import replace
    flip = {p: replace(p, owner=1 - p.owner) for pl in state.players for p in pl.effects}
    players = tuple(replace(p, effects=tuple(flip[e] for e in p.effects)) for p in state.players[::-1])
    return replace(state, players=players, leader=1 - state.leader)


class ValueModel:
    """Numpy forward pass of the trained network (no PyTorch needed)."""

    def __init__(self, path: str | Path):
        import numpy as np
        data = np.load(path)
        if int(data["feature_version"]) != FEATURE_VERSION or int(data["width"]) != WIDTH:
            raise ValueError("Value model was trained on a different feature layout")
        self.mean = data["mean"]
        self.std = data["std"]
        # Inputs that never varied in training (self-play deals two cards of
        # each clan, so the strongest card left always had its bonus) have a
        # spread of 1e-6 and untrained weights: a real hand with a lone-clan
        # card there became -1,000,000 and pinned the odds at 0 or 1.
        self.constant = self.std < 1e-5
        self.layers = [(data[f"w{i}"], data[f"b{i}"]) for i in range(int(data["layers"]))]

    def predict(self, states) -> list[float]:
        import numpy as np
        states = list(states)
        if not states:
            return []
        x = (np.asarray([features(s) for s in states], dtype=np.float32) - self.mean) / self.std
        x[:, self.constant] = 0
        for i, (w, b) in enumerate(self.layers):
            x = x @ w + b
            if i < len(self.layers) - 1:
                x = np.maximum(x, 0)
        p = 1 / (1 + np.exp(-np.clip(x[:, 0], -30, 30)))
        result = []
        for s, value in zip(states, p.tolist()):
            if s.terminal:
                a, b = s.players
                value = 1.0 if a.life > b.life else 0.0 if a.life < b.life else 0.5
            result.append(float(value))
        return result


_LOADED: dict = {}


def load(path: str | Path | None = None) -> ValueModel | None:
    """The trained model if one is installed (UR_AGENT_VALUE=rollouts disables it)."""
    if os.environ.get("UR_AGENT_VALUE", "").lower() == "rollouts":
        return None
    target = Path(path or os.environ.get("UR_AGENT_VALUE_MODEL") or DEFAULT_PATH)
    key = (str(target), target.stat().st_mtime if target.exists() else None)
    if key not in _LOADED:
        try:
            _LOADED[key] = ValueModel(target) if target.exists() else None
        except (ValueError, KeyError, OSError):
            _LOADED[key] = None
    return _LOADED[key]
