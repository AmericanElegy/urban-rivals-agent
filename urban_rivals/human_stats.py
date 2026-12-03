"""How real players bid: a summary of recorded round rows (local/matches.jsonl).

Side 1 is the opponent (a different real player in nearly every match);
side 0 is whoever recorded (the streamer, for VOD rows). Only rows whose bid
was read are counted; Fury only where the recorder could pin it down.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import mean

BUCKETS = ((0, 0, "0"), (1, 2, "1-2"), (3, 4, "3-4"), (5, 6, "5-6"), (7, 99, "7+"))


def _bucket(pillz: int) -> str:
    return next(label for lo, hi, label in BUCKETS if lo <= pillz <= hi)


def summarize(rows: list[dict], side: int = 1) -> dict:
    """Bid statistics for one side over round rows."""
    rows = [r for r in rows if r.get("type") == "round" and r["pillz"][side] is not None]
    out = {"rows": len(rows), "matches": len({r["match"] for r in rows})}
    if not rows:
        return out
    by_round = defaultdict(list)
    share_by_round = defaultdict(list)
    lead = {True: [], False: []}
    buckets = Counter()
    fury = Counter()
    all_in = 0
    strongest = 0
    for r in rows:
        bid = r["pillz"][side]
        have = r["before"][side]["pillz"]
        by_round[r["round"]].append(bid)
        if have:
            share_by_round[r["round"]].append(bid / have)
        led = r["we_led"] if side == 0 else not r["we_led"]
        lead[led].append(bid)
        buckets[_bucket(bid)] += 1
        f = r["fury"][side]
        fury["unknown" if f is None else "yes" if f else "no"] += 1
        # Everything left in (Fury costs 3 more on top of the bid).
        if bid + (3 if f else 0) >= have:
            all_in += 1
        hand = r["hands"][side]
        played = hand[r["played"][side]]
        if played["power"] == max(c["power"] for c in hand):
            strongest += 1
    out.update({
        "bid_by_round": {k: round(mean(v), 2) for k, v in sorted(by_round.items())},
        "share_by_round": {k: round(mean(v), 2) for k, v in sorted(share_by_round.items())},
        "bid_leading": round(mean(lead[True]), 2) if lead[True] else None,
        "bid_following": round(mean(lead[False]), 2) if lead[False] else None,
        "buckets": {label: buckets[label] for *_, label in BUCKETS},
        "fury": dict(fury),
        "all_in": all_in,
        "played_strongest": strongest,
    })
    return out


def report(rows: list[dict]) -> str:
    """Plain-text summary: opponents first, the recorder's side for contrast."""
    lines = []
    for side, who in ((1, "Opponents (real players)"), (0, "Recorder / streamer")):
        s = summarize(rows, side)
        lines.append(f"{who}: {s['rows']} rounds from {s['matches']} matches")
        if not s["rows"]:
            continue
        n = s["rows"]
        lines.append("  mean bid by round:   " + "  ".join(f"r{k} {v}" for k, v in s["bid_by_round"].items()))
        lines.append("  share of pillz bid:  " + "  ".join(f"r{k} {v:.0%}" for k, v in s["share_by_round"].items()))
        lines.append(f"  mean bid leading {s['bid_leading']}  following {s['bid_following']}")
        lines.append("  bid sizes:           " + "  ".join(f"{k}: {v}" for k, v in s["buckets"].items()))
        fury = s["fury"]
        known = fury.get("yes", 0) + fury.get("no", 0)
        lines.append(f"  Fury: {fury.get('yes', 0)} of {known} known"
                     + (f" ({fury.get('yes', 0) / known:.0%})" if known else ""))
        lines.append(f"  all-in: {s['all_in']} ({s['all_in'] / n:.0%})"
                     f"   played their highest-power card: {s['played_strongest']} ({s['played_strongest'] / n:.0%})")
    return "\n".join(lines)
