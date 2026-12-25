"""After a play session: what the Advisor suggested, what was played, how each
round went, and what needs a look.

Reads the live rows of local/matches.jsonl (VOD rows carry a "source"), the
Advisor's own readings (local/advisor-frames/readings.jsonl) and the folders
the Flag button saved in local/flags/. Nothing is changed or sent.
"""
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import time


def _flag_time(folder: Path):
    try:
        return datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return None


def _problems(row) -> list[str]:
    out = []
    if row.get("replays") is False:
        out.append("engine does not replay it (likely misread)")
    elif row.get("replays") is None:
        out.append("bids not read, or a rule the engine cannot resolve")
    if row.get("corrected"):
        out.append(f"one value corrected: {row['corrected']}")
    if row.get("day_inferred"):
        out.append("day/night inferred")
    return out


def _lines(path: Path):
    """Parsed rows of a JSON-lines file; unreadable lines are skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def _same_hands(a, b) -> bool:
    """The same eight cards, allowing two names read differently."""
    return sum(x == y for i in range(2) for x, y in zip(a[i], b[i])) >= 6


def suggestions(readings) -> list[dict]:
    """The Advisor's readings as matches: each {"cards", "start", "end",
    "rounds": {n: last suggestion}, "unread": [(time, reason)]}."""
    games, waiting = [], []
    for r in readings:
        status, t = str(r.get("status", "")), r.get("time", 0)
        if "match ended" in status:
            if games:
                games[-1]["over"] = True
            waiting = []
            continue
        board, cards = r.get("board"), r.get("cards")
        if not board or not cards or not r.get("recommendation"):
            if "not readable" in status:
                waiting.append((t, status.split("(", 1)[-1].split(")")[0]))
            continue
        number, game = board["round"], games[-1] if games else None
        if (game is None or game.get("over") or not _same_hands(game["cards"], cards)
                or number < max(game["rounds"])):
            game = {"cards": cards, "start": t, "rounds": {}, "unread": []}
            games.append(game)
        game["unread"] += waiting
        waiting = []
        game["end"] = t
        rec = r["recommendation"]
        game["rounds"][number] = {"card": rec["card_name"], "pillz": rec["pillz"], "fury": bool(rec["fury"]),
                                  "win_prob": rec.get("win_prob"), "time": t,
                                  "players": [(p["life"], p["pillz"]) for p in board["players"]], "board": board}
    return games


def _misread(advice, row) -> list[str]:
    """What the board a suggestion was made on had different from the board
    recorded for that round (later frames often correct the first reading).
    An unread night clock is only counted (match_tables): it changes nothing
    unless a card has a night ability."""
    board = (advice or {}).get("board")
    if not board or not row or "before" not in row:
        return []
    out = []
    if None not in (row.get("day"), board.get("day")) and board["day"] != row["day"]:
        out.append("wrong night clock")
    if "leader" in board and "we_led" in row and (board["leader"] == 0) != bool(row["we_led"]):
        out.append("wrong player first")
    for side, whose in enumerate(("our", "their")):
        read, real = board["players"][side], row["before"][side]
        if any(real.get(k) is not None and read.get(k) != real[k] for k in ("life", "pillz")):
            out.append(f"{whose} life and pillz read {read.get('life')} and {read.get('pillz')}, were {real['life']} and {real['pillz']}")
        if "used" in read and "used" in row and sorted(read["used"]) != sorted(row["used"][side]):
            out.append(f"{whose} played cards")
        for text, card in zip(read.get("hand", ()), row.get("hands", ((), ()))[side]):
            if text != f"{card['name']} {card['power']}/{card['damage']} {card['stars']}* {card['clan']}":
                out.append(f"{card['name']} read as {text}")
    return out


def _pair(matches, games) -> dict:
    """match id -> its suggestions: by hands for recorded rounds, else the
    last unclaimed match of the readings that began before the result."""
    paired, free = {}, list(games)
    ordered = sorted(matches.items(), key=lambda item: item[1]["start"] or 0)
    for by_hands in (True, False):
        for match_id, m in ordered:
            if match_id in paired or bool(m["rounds"]) != by_hands:
                continue
            row = next(iter(m["rounds"].values()), None)
            if row is not None and "hands" not in row:
                continue
            names = [[c["name"] for c in hand] for hand in row["hands"]] if row else None
            for game in reversed(free):
                if (0 <= m["end"] - game["start"] < 1200
                        and (names is None or _same_hands(game["cards"], names))):
                    paired[match_id] = game
                    free.remove(game)
                    break
    return paired


def _bid(card, pillz, fury) -> str:
    return f"{card}, {'?' if pillz is None else pillz} pillz" + (" + Fury" if fury else "")


def _compare(advice, row):
    """(text of what was played, verdict); the verdict is None when unknown."""
    if row is None:
        return "not recorded", None
    if "hands" not in row or "played" not in row:
        return "?", None
    card = row["hands"][0][row["played"][0]]["name"]
    pillz, fury = row["pillz"][0], row["fury"][0]
    text = _bid(card, pillz, fury)
    if advice is None:
        return text, None
    if card != advice["card"]:
        return text, "other card"
    if pillz is None:
        return text, None
    if pillz != advice["pillz"] or (fury is not None and fury != advice["fury"]):
        return text, "other bid"
    return text, "followed"


def match_tables(matches, games) -> tuple[list[str], dict]:
    """One table per match, and the counts behind the summary."""
    paired = _pair(matches, games)
    out, n = [], {"reached": 0, "advised": 0, "odd": 0, "misread": [], "compared": 0, "no clock": 0, "verdicts": defaultdict(lambda: [0, 0])}
    for match_id, m in sorted(matches.items(), key=lambda item: item[1]["start"] or 0):
        game = paired.get(match_id)
        advised = game["rounds"] if game else {}
        last = max([0, *advised, *m["rounds"]])
        if not last:
            continue
        start = datetime.fromtimestamp(game["start"] if game else m["start"]).strftime("%b %d %H:%M")
        theirs = game["cards"][1] if game else []
        out += ["", f"### {start}: {m['result'] or 'result not seen'}" + (" (they left)" if m.get("left") else "") + (f", against {', '.join(theirs)}" if theirs else ""),
                "", "| round | life and pillz (you / them) | suggested | win chance | you played | round |",
                "|---|---|---|---|---|---|"]
        for number in range(1, last + 1):
            advice, row = advised.get(number), m["rounds"].get(number)
            played, verdict = _compare(advice, row)
            won = row.get("winner") if row else None
            if game:                # no readings kept: cannot say advice was missing
                n["reached"] += 1
                n["advised"] += advice is not None
            if verdict:
                n["verdicts"][verdict][0] += 1
                n["verdicts"][verdict][1] += won == 0
            if advice and row:
                n["compared"] += 1
                n["no clock"] += "board" in advice and "day" in advice["board"] and advice["board"]["day"] is None
                wrong = _misread(advice, row)
                if wrong:
                    n["misread"].append((start, match_id, number, wrong))
            chance, odd = "", False
            if advice and advice["win_prob"] is not None:
                chance = f"{round(100 * advice['win_prob'])}%"
                odd = number == 1 and not .02 < advice["win_prob"] < .98
                n["odd"] += odd
            boards = (advice["players"] if advice else
                      [(p["life"], p["pillz"]) for p in row["before"]] if row and "before" in row else None)
            out.append(f"| {number} | " + (" / ".join(f"{life} and {pillz}" for life, pillz in boards) if boards else "?")
                       + f" | {_bid(advice['card'], advice['pillz'], advice['fury']) if advice else '**no advice**' if game else 'not kept'}"
                       + f" | {chance}{' (suspicious)' if odd else ''}"
                       + f" | {played}{f' ({verdict})' if verdict else ''}"
                       + f" | {'?' if won is None else 'won' if won == 0 else 'lost'} |")
        if game and game["unread"]:
            reasons = Counter(reason for _, reason in game["unread"])
            out += ["", "Frames it could not read: " + "; ".join(f"{reason} (x{k})" for reason, k in reasons.most_common(3))]
    return out, n


def _summary(n) -> list[str]:
    lines = []
    if n["reached"]:
        lines.append(f"- Advice given: {n['advised']} of {n['reached']} rounds seen")
    for verdict, label in (("followed", "Followed exactly"), ("other bid", "Same card, other bid"),
                           ("other card", "Other card")):
        total, won = n["verdicts"].get(verdict, (0, 0))
        if total:
            lines.append(f"- {label}: {total} rounds, {won} won")
    if n["compared"]:
        lines.append(f"- Suggestions made on a misread board: {len(n['misread'])} of {n['compared']}")
    if n["no clock"]:
        lines.append(f"- Suggestions made before the night clock was read: {n['no clock']} of {n['compared']}")
    if n["odd"]:
        lines.append(f"- **{n['odd']} round 1 suggestions with a win chance near 0% or 100%: the model may not handle those cards**")
    return lines


def report(output="local", hours=12.0, now=None) -> str:
    output = Path(output)
    now = time.time() if now is None else now
    since = now - hours * 3600
    live = [row for row in _lines(output / "matches.jsonl") if "source" not in row]
    rows = [row for row in live if row.get("time", 0) >= since]
    games = suggestions(r for r in _lines(output / "advisor-frames" / "readings.jsonl")
                        if r.get("time", 0) >= since - 1200)
    matches = defaultdict(lambda: {"rounds": {}, "result": None, "start": None, "end": None})
    for row in rows:
        m = matches[row.get("match")]
        t = row.get("time", 0)
        m["start"] = t if m["start"] is None else min(m["start"], t)
        m["end"] = t if m["end"] is None else max(m["end"], t)
        if row.get("type") == "round":
            m["rounds"][row["round"]] = row
        elif row.get("type") == "result":
            m["result"] = row.get("result")
            m["left"] = row.get("left", False)
    # A restarted run gives the rest of a match a new id: a result with no
    # rounds of its own closes the match just before it that had none.
    previous = None
    for match_id, m in sorted(matches.items(), key=lambda item: item[1]["start"] or 0):
        if (previous is not None and not m["rounds"] and m["result"] and previous["result"] is None
                and m["end"] - previous["end"] < 300
                and not any(previous["end"] < g["start"] < m["end"] for g in games)):
            previous["result"], previous["end"] = m["result"], m["end"]
            del matches[match_id]
        else:
            previous = m
    flags = []
    for folder in sorted((output / "flags").glob("*")) if (output / "flags").is_dir() else []:
        t = _flag_time(folder)
        if t is not None and t >= since:
            note = (folder / "note.txt").read_text(encoding="utf-8").strip() if (folder / "note.txt").exists() else ""
            flags.append((t, folder, note))

    lines = [f"# Advisor session report ({len(matches)} matches, last {hours:g} h)", ""]
    if not matches and not flags:
        lines.append("Nothing recorded by the Advisor in this period.")
        return "\n".join(lines) + "\n"
    full = sum(len(m["rounds"]) == 4 for m in matches.values())
    lines += [f"- Matches with all 4 rounds: {full} of {len(matches)}",
              f"- Rounds recorded: {sum(len(m['rounds']) for m in matches.values())}",
              f"- Flags pressed: {len(flags)}"]
    tables, counts = match_tables(matches, games)
    results = Counter(m["result"] for m in matches.values() if m["result"])
    if results:
        lines.append(f"- Won {results['victory']}, lost {results['defeat']}" + _draws(results))
    ever = Counter(row.get("result") for row in live if row.get("type") == "result")
    lines.append(f"- All live matches so far: won {ever['victory']}, lost {ever['defeat']}" + _draws(ever))
    lines += _summary(counts) + [""]
    lines += ["| start | result | rounds read | needs a look |", "|---|---|---|---|"]
    attention = []
    for match_id, m in sorted(matches.items(), key=lambda item: item[1]["start"] or 0):
        start = datetime.fromtimestamp(m["start"]).strftime("%H:%M") if m["start"] else "?"
        read = "".join(str(r) if r in m["rounds"] else "-" for r in range(1, 5))
        issues = []
        for number, row in sorted(m["rounds"].items()):
            for problem in _problems(row):
                issues.append(f"round {number}: {problem}")
        missing = [str(r) for r in range(1, 5) if r not in m["rounds"]]
        if missing and m["result"] is not None:
            issues.append("missing round " + ", ".join(missing))
        lines.append(f"| {start} | {m['result'] or 'not seen'} | {read} | {len(issues) or ''} |")
        if issues:
            attention.append((start, match_id, issues))
    if tables:
        lines += ["", "## Match by match"] + tables
    if counts["misread"]:
        lines += ["", "## Suggestions made on a misread board", ""]
        for start, match_id, number, wrong in counts["misread"]:
            lines.append(f"- {start} (match {str(match_id)[:8]}), round {number}: " + "; ".join(wrong))
    if attention:
        lines += ["", "## Rounds to check", ""]
        for start, match_id, issues in attention:
            lines.append(f"- {start} (match {str(match_id)[:8]}): " + "; ".join(issues))
    if flags:
        lines += ["", "## Flags", ""]
        for t, folder, note in flags:
            frames = len(list(folder.glob("frame-*.png")))
            when = datetime.fromtimestamp(t).strftime("%H:%M:%S")
            lines.append(f"- {when}: {frames} frames in {folder.as_posix()}" + (f" - \"{note}\"" if note else ""))
    return "\n".join(lines) + "\n"


def _draws(results) -> str:
    return f", drew {results['draw']}" if results["draw"] else ""


def write(output="local", hours=12.0) -> str:
    """Make the report and save it as session-report.md."""
    text = report(output, hours)
    (Path(output) / "session-report.md").write_text(text, encoding="utf-8")
    return text
