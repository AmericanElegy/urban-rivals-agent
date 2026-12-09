"""After a play session: what the Advisor recorded, and only what needs a look.

Reads the live rows of local/matches.jsonl (VOD rows carry a "source") and the
folders the Flag button saved in local/flags/. Nothing is changed or sent.
"""
from collections import defaultdict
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


def report(output="local", hours=12.0, now=None) -> str:
    output = Path(output)
    now = time.time() if now is None else now
    since = now - hours * 3600
    rows = []
    try:
        for line in (output / "matches.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if "source" not in row and row.get("time", 0) >= since:
                rows.append(row)
    except OSError:
        pass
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
              f"- Flags pressed: {len(flags)}", ""]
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
