"""What the opponents met before did, for a note beside the advice.

The names are the public ones the game prints top left. They stay on this
computer, in local/players.jsonl (one line per match: match id, name, club),
apart from matches.jsonl, which training reads. The notes are for the player to
read: no move is picked by them. Bets by a streamer in recorded videos count
when the opponent bears that channel's name.
"""
from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
from pathlib import Path
from statistics import median

ALIKE = str.maketrans({"o": "0", "l": "1", "i": "1"})      # OCR mixes these up


def name_key(name) -> str:
    text = unicodedata.normalize("NFKD", str(name or "").casefold())
    return re.sub(r"[^a-z0-9]", "", text).translate(ALIKE)


def same_player(a, b) -> bool:
    """(name, club) twice: the same name, or one letter off in the same club."""
    ka, kb = name_key(a[0]), name_key(b[0])
    if ka == kb:
        return True
    clubs = name_key(a[1]), name_key(b[1])
    return (min(len(ka), len(kb)) >= 5 and all(clubs)
            and difflib.SequenceMatcher(None, *clubs).ratio() >= .8
            and difflib.SequenceMatcher(None, ka, kb).ratio() >= .9)


def _bet(bid, fury):
    return f"{bid} + Fury" if fury else str(bid)


def usual(bets) -> str:
    """[(bid, fury)], oldest first, in words."""
    if len(bets) == 1:
        return f"bet {_bet(*bets[0])} last time"
    seen = ", ".join(_bet(*b) for b in bets[-5:])
    if len(bets) == 2:
        return f"bet {seen}"
    middle = f"{median(b for b, _ in bets):g}"
    return f"usually about {middle} ({'last ' if len(bets) > 5 else ''}{seen})"


class PlayerBook:
    def __init__(self, folder):
        self.names_path = Path(folder) / "players.jsonl"
        self.rounds_path = Path(folder) / "matches.jsonl"
        self._read = None

    @staticmethod
    def _lines(path):
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
        except OSError:
            return

    def note(self, match, name, club=""):
        """Keep who a match is against."""
        with self.names_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time": time.time(), "match": match, "name": name, "club": club},
                                    ensure_ascii=False) + "\n")

    def load(self, again=False):
        """({match: (name, club)}, {match: rows}, {channel: rows}). The log grows
        with every round, and reading it takes a second: only when asked to, once
        a match."""
        if self._read is None or again:
            names = {r["match"]: (r["name"], r.get("club", "")) for r in self._lines(self.names_path)}
            rows, channels = {}, {}
            for r in self._lines(self.rounds_path):
                if r.get("mode") == "training":
                    names.pop(r.get("match"), None)     # the game's AI, not a person
                elif r.get("match") in names:
                    rows.setdefault(r["match"], []).append(r)
                elif r.get("source") and r.get("type") == "round":
                    channels.setdefault(name_key(str(r["source"]).split(" - ")[0]), []).append(r)
            self._read = names, rows, channels
        return self._read

    def history(self, name, club="", but=None):
        """What is known of a player: {"met", "won", "lost", "drawn", "videos",
        "bets": [(round, led, card, bid, fury, pillz in hand)]}, or None.
        `but`: the match under way."""
        if len(name_key(name)) < 2:
            return None
        names, rows, channels = self.load()
        matches = [m for m, who in names.items() if m != but and same_player(who, (name, club))]
        results = [r["result"] for m in matches for r in rows.get(m, ()) if r["type"] == "result"]
        bets = []

        def add(r, side):
            if r["type"] == "round" and r["pillz"][side] is not None and r["played"][side] is not None:
                bets.append((r["round"], r["we_led"] == (side == 0), r["hands"][side][r["played"][side]]["name"],
                             r["pillz"][side], bool(r["fury"][side]), r["before"][side]["pillz"]))
        videos = channels.get(name_key(name), ())
        for r in videos:
            add(r, 0)
        for m in matches:
            for r in rows.get(m, ()):
                add(r, 1)
        if not matches and not videos:
            return None
        return {"met": len(matches), "won": results.count("victory"), "lost": results.count("defeat"),
                "drawn": results.count("draw"), "videos": len(videos), "bets": bets}

    def about(self, name, club, state, observed=None, but=None):
        """The note for this turn: {"name", "lines"}, or None for a stranger."""
        known = self.history(name, club, but)
        if known is None:
            return None
        lines = []
        if known["met"]:
            tally = [f"you won {known['won']}", f"lost {known['lost']}"] + ([f"drew {known['drawn']}"] if known["drawn"] else [])
            lines.append(f"Met {known['met']} time{'s' * (known['met'] > 1)} before: {', '.join(tally)}")
        if known["videos"]:
            lines.append(f"{known['videos']} rounds seen in their videos")
        theirs, bets = state.players[1], known["bets"]
        cards = [observed] if observed is not None else [i for i in range(len(theirs.hand)) if i not in theirs.used]
        seen = [(c, [b[3:5] for b in bets if name_key(b[2]) == name_key(theirs.hand[c].name)]) for c in cards]
        for card, found in sorted((s for s in seen if s[1]), key=lambda s: -len(s[1]))[:3]:
            lines.append(f"{theirs.hand[card].name}: {usual(found)}")
        leads = state.leader == 1
        turn = [b for b in bets if b[0] == state.round and b[1] == leads]
        if turn:
            how = "leading" if leads else "answering"
            text = f"Round {state.round}, {how}: {usual([b[3:5] for b in turn])}"
            none = sum(b[3] == 0 and not b[4] for b in turn)
            if len(turn) >= 3 and none:
                text += f"; 0 on {none} of {len(turn)}"
            lines.append(text)
        return {"name": name, "lines": lines}
