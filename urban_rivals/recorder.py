"""Match recorder: what real opponents actually did, round by round.

Runs alongside Advisor (or Auto-Play) and appends one JSON line per finished
round to local/matches.jsonl: both full hands as read, which card each side
played, the Pillz each side spent (read from the played-card markers), Fury
when the life/pillz change pins it down, who won, and the resources before and
after. A final line records the match result. Nothing is clicked or sent
anywhere; this is the dataset for learning human tendencies.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from dataclasses import asdict, replace

from .engine import Move, Persistent, State, resolve


def _card(c):
    return {"name": c.name, "power": c.power, "damage": c.damage, "stars": c.stars, "clan": c.clan}


def _resources(state: State):
    """Life and pillz per player, plus running effects (Poison, Heal, Dope...)
    when any are active and whether the player won the previous round when
    known: the board does not show them, but the next round's life/pillz
    depend on them (Revenge, Confidence)."""
    out = []
    for p in state.players:
        entry = {"life": p.life, "pillz": p.pillz}
        if p.last_won is not None:
            entry["last_won"] = p.last_won
        if p.effects:
            entry["effects"] = [asdict(e) for e in p.effects]
        out.append(entry)
    return out


def row_effects(resources: dict) -> tuple:
    """The running effects of one player's "before"/"after" entry (empty for
    rows recorded before effects were kept)."""
    return tuple(Persistent(**e) for e in resources.get("effects", ()))


def fury_fits(before: State, ours: Move, theirs: Move, after: State):
    """The (our_fury, their_fury) combinations that reproduce the new
    life/pillz on screen, or None when the engine can't resolve the round."""
    target = (tuple(p.life for p in after.players), tuple(p.pillz for p in after.players))
    fits, resolved = [], False
    for f0 in (False, True):
        for f1 in (False, True):
            try:
                s = resolve(before, Move(ours.card, ours.pillz, f0), Move(theirs.card, theirs.pillz, f1))
            except ValueError:
                continue
            resolved = True
            if (tuple(p.life for p in s.players), tuple(p.pillz for p in s.players)) == target:
                fits.append((f0, f1))
    return fits if resolved else None


def infer_fury(before: State, ours: Move, theirs: Move, after: State):
    """(our_fury, their_fury) if exactly one combination explains the new
    life/pillz on screen, else None for the ambiguous side(s)."""
    fits = fury_fits(before, ours, theirs, after) or []
    if not fits:
        return None, None
    ours_f = fits[0][0] if all(f[0] == fits[0][0] for f in fits) else None
    theirs_f = fits[0][1] if all(f[1] == fits[0][1] for f in fits) else None
    return ours_f, theirs_f


def infer_day(before: State, ours: Move, theirs: Move, after: State):
    """Day (True) or Night (False) when the clock wasn't read and exactly one
    of them explains the new life/pillz (some Day/Night effect played); else None."""
    if before.day is not None:
        return before.day
    target = (tuple(p.life for p in after.players), tuple(p.pillz for p in after.players))
    fits = set()
    for day in (True, False):
        state = replace(before, day=day)
        for f0 in (False, True):
            for f1 in (False, True):
                try:
                    s = resolve(state, Move(ours.card, ours.pillz, f0), Move(theirs.card, theirs.pillz, f1))
                except ValueError:
                    continue
                if (tuple(p.life for p in s.players), tuple(p.pillz for p in s.players)) == target:
                    fits.add(day)
    return fits.pop() if len(fits) == 1 else None


# Digits the OCR mixes up on the HUD, seen on video: "11" read "17" on a
# poisoned (green) life bar, a starting "12" read "17". Nothing else: "3" <-> "8"
# and "7" -> "2" swaps were checked on video and the number read was right every
# time. The engine disagreed because the card's ability had changed since the
# video (Porcusite, Dookor), or the board was read with a bet already gone.
CONFUSED = {17: (11, 12)}


def _confusions(value):
    return CONFUSED.get(value, ())


# Bids come from the "xN" badge on a played card (N = bid + 1). Misreads seen on
# video, badge read -> badge shown. Not "x1" -> "x2": those were read right, and
# a neighbouring bid often fits the engine by accident.
BADGE_MISREADS = {3: 8, 5: 6, 1: 11}


def _bid_misreads(bid):
    badge = BADGE_MISREADS.get(bid + 1)
    return () if badge is None else (badge - 1,)


def correct_misread(before: State, after: State, ours: Move, theirs: Move):
    """(before, after, ours, theirs, note) with the one change to one read value
    that lets the engine replay the round, when exactly one does; else None.
    Changes tried: a confusable-digit swap, a misread bid badge, and a bet added back to pillz read
    after it was taken."""
    found = []
    for which, state in (("before", before), ("after", after)):
        for side in (0, 1):
            for stat in ("life", "pillz"):
                read = getattr(state.players[side], stat)
                for value in _confusions(read):
                    players = list(state.players)
                    players[side] = replace(players[side], **{stat: value})
                    try:
                        changed = replace(state, players=tuple(players))
                    except ValueError:
                        continue
                    b, a = (changed, after) if which == "before" else (before, changed)
                    if fury_fits(b, ours, theirs, a):
                        found.append((b, a, ours, theirs,
                                      {"field": f"{which}[{side}].{stat}", "read": read, "used": value}))
    for side, move in ((0, ours), (1, theirs)):
        # A "before" board read once the bet had already left the counter:
        # the bet then exceeds the pillz read. Add it back (with Fury's 3).
        read = before.players[side].pillz
        if move.pillz > read:
            for value in (read + move.pillz, read + move.pillz + 3):
                players = list(before.players)
                players[side] = replace(players[side], pillz=value)
                try:
                    changed = replace(before, players=tuple(players))
                except ValueError:
                    continue
                if fury_fits(changed, ours, theirs, after):
                    found.append((changed, after, ours, theirs,
                                  {"field": f"before[{side}].pillz", "read": read, "used": value}))
        for value in _bid_misreads(move.pillz):
            o, t = (Move(ours.card, value), theirs) if side == 0 else (ours, Move(theirs.card, value))
            if fury_fits(before, o, t, after):
                found.append((before, after, o, t, {"field": f"bid[{side}]", "read": move.pillz, "used": value}))
    return found[0] if len(found) == 1 else None


def restore_bet(before: State, after: State, ours: Move, theirs: Move, seen=()):
    """(after, note) with our pillz put back to what they were before our next
    bet, when `after` was read once that bet had already left the counter;
    else None. Everything else on the board (both lives, their pillz) must be
    what the engine gives, and it must give one value only for our pillz.
    With and without Fury differ by 3 when the lives cannot tell (a lost
    round): then only the value also `seen` on the HUD during the clash.
    One or two pillz is as likely an opponent's ability or a card changed since
    the video as a bet: then only a value `seen`, and only when we lead next."""
    read, values = after.players[0].pillz, set()
    for f0 in (False, True):
        for f1 in (False, True):
            try:
                s = resolve(before, Move(ours.card, ours.pillz, f0), Move(theirs.card, theirs.pillz, f1))
            except ValueError:
                continue
            if (tuple(p.life for p in s.players) == tuple(p.life for p in after.players)
                    and s.players[1].pillz == after.players[1].pillz):
                values.add(s.players[0].pillz)
    if len(values) > 1:
        values &= set(seen)
    if len(values) != 1 or min(values) <= read:
        return None
    value = values.pop()
    if value - read < 3 and (before.leader == 0 or value not in seen):
        return None
    players = (replace(after.players[0], pillz=value), after.players[1])
    return replace(after, players=players), {"field": "after[0].pillz", "read": read, "used": value}


def _with_effects(state: State, effects) -> State:
    return replace(state, players=tuple(replace(p, effects=e) for p, e in zip(state.players, effects)))


def _engine_effects(before: State, ours: Move, theirs: Move, after: State):
    """The running effects every fit of this round leaves, per player; None
    when the fits leave different ones."""
    left = {tuple(p.effects for p in
                  resolve(before, replace(ours, fury=f0), replace(theirs, fury=f1)).players)
            for f0, f1 in fury_fits(before, ours, theirs, after) or ()}
    return left.pop() if len(left) == 1 else None


class MatchRecorder:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        # (match, round) -> running effects the engine says that round starts with.
        self._running: tuple = (None, None, None)

    def _write(self, entry: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry) + "\n")
        except OSError:
            pass  # recording must never stop play

    def round(self, match_id: str, mode: str, before: State, after: State, spent,
              final: bool = False, filled: bool = False, fury_known=None,
              single_read: bool = False, pillz_seen=None, unread=(), clash_read=(),
              inferred=(), bar_lags=None) -> dict | None:
        """Record the round that turned `before` into `after` (one card each).

        final: the match's last round, reconstructed by the engine (no board
        follows it); marked so it can be told apart.
        fury_known: for a rebuilt final round, (ours, theirs) Fury where every
        fit agrees, None where they don't; that side's Fury and after-pillz
        are then stored as unknown.
        single_read: `after` was read only once; written only if the engine
        reproduces it, and marked.
        pillz_seen: given when `after` may have been read once our next bet
        had left our pillz: our pillz as read during the clash (restore_bet).
        unread: for a rebuilt final round, the sides whose bid no reading
        settles; their bid and after-pillz are stored as unknown, never
        inferred from the engine's own `after`.
        clash_read: for a rebuilt round, the sides whose bid the clash
        screen settled; marked.
        inferred: the sides whose bid the board reader worked out, as the only
        one that fits the board after; marked like one worked out here.
        bar_lags: (shown, real), our pillz after this round where a bug of the
        game hides what a card gave back; marked as corrected."""
        new = [set(after.players[i].used) - set(before.players[i].used) for i in range(2)]
        if any(len(s) != 1 for s in new):
            return None
        ours_i, theirs_i = (next(iter(s)) for s in new)
        ours_p, theirs_p = spent[0][ours_i], spent[1][theirs_i]
        if self._running[:2] == (match_id, before.round):
            before = _with_effects(before, self._running[2])
        fury = (None, None)
        day_inferred, corrected = False, None
        bid_inferred = [i for i in inferred if (ours_p, theirs_p)[i] is not None]
        if (ours_p is None) != (theirs_p is None) and before.day is not None and not unread:
            # One bid unread (a small "xN" badge missed, live 17 Dec 2026): the
            # only bid the engine replays the round with, when exactly one does.
            side = 0 if ours_p is None else 1
            fit = []
            for bid in range(before.players[side].pillz + 1):
                o, t = (Move(ours_i, bid), Move(theirs_i, theirs_p)) if side == 0 else (Move(ours_i, ours_p), Move(theirs_i, bid))
                if fury_fits(before, o, t, after):
                    fit.append(bid)
            if len(fit) == 1:
                bid_inferred.append(side)
                ours_p, theirs_p = (fit[0], theirs_p) if side == 0 else (ours_p, fit[0])
        if ours_p is not None and theirs_p is not None:
            if before.day is None:
                try:
                    resolve(before, Move(ours_i, ours_p), Move(theirs_i, theirs_p))
                except ValueError as e:
                    # Only when the unread clock is what stops the replay.
                    if "Day/Night" in str(e):
                        day = infer_day(before, Move(ours_i, ours_p), Move(theirs_i, theirs_p), after)
                        if day is not None:
                            before, day_inferred = replace(before, day=day), True
            fits = fury_fits(before, Move(ours_i, ours_p), Move(theirs_i, theirs_p), after)
            # Whether the engine reproduces what was read: False flags a likely
            # misread (or a rule gap), None a round the engine can't resolve.
            replays = None if fits is None else bool(fits)
            if replays is not True:
                fix = correct_misread(before, after, Move(ours_i, ours_p), Move(theirs_i, theirs_p))
                if fix is not None:
                    before, after, ours_m, theirs_m, corrected = fix
                    ours_p, theirs_p, replays = ours_m.pillz, theirs_m.pillz, True
                elif pillz_seen is not None:
                    restored = restore_bet(before, after, Move(ours_i, ours_p), Move(theirs_i, theirs_p),
                                           pillz_seen)
                    if restored is not None:
                        (after, corrected), replays = restored, True
            if replays:
                # The board reader worked the running effects out from its first
                # reading of the round. Where that was corrected, or two outcomes
                # fitted, it may have kept the wrong ones (a Poison from a card
                # that lost: seen in a video, 13 Dec 2026).
                running = _engine_effects(before, Move(ours_i, ours_p), Move(theirs_i, theirs_p), after)
                if running is not None:
                    after = _with_effects(after, running)
                    self._running = (match_id, before.round + 1, running)
            fury = infer_fury(before, Move(ours_i, ours_p), Move(theirs_i, theirs_p), after)
        else:
            replays = None
        if fury_known is not None:
            fury = tuple(fury_known)
        if single_read and (replays is not True or corrected is not None):
            return None
        won = after.players[0].last_won
        entry = {
            "type": "round", "time": time.time(), "match": match_id, "mode": mode,
            "round": before.round, "we_led": before.leader == 0, "day": before.day,
            "hands": [[_card(c) for c in p.hand] for p in before.players],
            "used": [list(p.used) for p in before.players],
            "before": _resources(before), "after": _resources(after),
            "played": [ours_i, theirs_i], "pillz": [ours_p, theirs_p], "fury": list(fury),
            "winner": None if won is None else (0 if won else 1),
            "replays": replays,
        }
        if fury_known is not None:
            for i in range(2):
                # A round 3 filled in has its board after it: those are read.
                if final and (fury_known[i] is None or i in unread):
                    entry["after"][i]["pillz"] = None
        if corrected is not None:
            # One read value changed (a 1/7, 2/7, 3/8 digit swap or a bet added
            # back): the only such change the engine replays.
            entry["corrected"] = corrected
        elif bar_lags is not None:
            entry["corrected"] = {"field": "after[0].pillz", "read": bar_lags[0], "used": bar_lags[1],
                                  "why": "the game's bar lags behind a refund (match opened on ROUND 2)"}
        if day_inferred:
            # Clock not read; the only one of Day/Night that fits the result.
            entry["day_inferred"] = True
        if bid_inferred:
            # This side's bid was not read; the only one that fits the result.
            entry["bid_inferred"] = bid_inferred[0] if len(bid_inferred) == 1 else sorted(bid_inferred)
        if final:
            entry["final"] = True
        if clash_read:
            # Several bids gave these lives; the clash screen's strip of pillz
            # and the HUD during it left this one.
            entry["clash_read"] = list(clash_read)
        if single_read:
            entry["single_read"] = True
        if filled:
            # One of two rounds rebuilt across a missed board (unique engine fit).
            entry["filled"] = True
        self._write(entry)
        return entry

    def finish(self, match_id: str, mode: str, result: str | None, left: bool = False,
               rank=None) -> None:
        """left: the opponent left the match (it then has fewer rounds).
        rank: (title, level) of the opponent, as the result screen prints it."""
        self._write({"type": "result", "time": time.time(), "match": match_id, "mode": mode,
                     "result": result, **({"left": True} if left else {}),
                     **({"opponent_title": rank[0], "opponent_level": rank[1]} if rank else {})})


def load_rounds(path: str | Path) -> list[dict]:
    """All recorded rounds (for training the opponent model)."""
    rows = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("type") == "round":
                rows.append(entry)
    except OSError:
        pass
    return rows
