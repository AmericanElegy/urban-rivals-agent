"""Replay one match's saved Advisor frames and compare each board with the live read.

The Advisor gives the same suggestion for the same board, so a replay that
suggests something else read a different board. This feeds the saved frames
of the target frame's match, from the match's first saved frame, through a
fresh Advisor session set up as the bridge sets one up. It reports the first
frame whose board differs from the live one, and at the target frame the two
boards side by side with the full state the replay built.

Reads only: nothing in local/ is written (no recorder, no receipts).
The saved frames are JPEG copies of what the live Advisor read (a PNG),
so a digit at the edge of a read can come out differently from compression alone.
"""
from __future__ import annotations

import json
from pathlib import Path


def load_readings(folder):
    out = []
    for line in (Path(folder) / "readings.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def match_frames(readings, frame):
    """The saved readings of `frame`'s match up to and including it, oldest first.

    Walking back from the target in the same run, the match starts after a
    "match ended" status or after a frame from a later round than one already
    passed (the previous match's end)."""
    index = next((i for i, r in enumerate(readings) if r.get("frame") == frame), None)
    if index is None:
        raise ValueError(f"{frame} is not in readings.jsonl")
    target = readings[index]
    run = target.get("run_id")
    picked = [target]
    low = target.get("round") or (target.get("board") or {}).get("round") or 4
    for r in reversed(readings[:index]):
        if r.get("run_id") != run:
            continue
        if "match ended" in str(r.get("status", "")):
            break
        rnd = r.get("round") or (r.get("board") or {}).get("round")
        if rnd is not None:
            if rnd > low:
                break
            low = rnd
        picked.append(r)
    return picked[::-1]


def diff(live, replay, path=""):
    """Lines naming each field where two JSON-like values differ."""
    if isinstance(live, dict) and isinstance(replay, dict):
        out = []
        for key in sorted(set(live) | set(replay), key=str):
            out += diff(live.get(key), replay.get(key), f"{path}.{key}" if path else str(key))
        return out
    if isinstance(live, list) and isinstance(replay, list) and len(live) == len(replay):
        out = []
        for i, (a, b) in enumerate(zip(live, replay)):
            out += diff(a, b, f"{path}[{i}]")
        return out
    return [] if live == replay else [f"{path}: live {live!r}, replay {replay!r}"]


def _top_move(state, observed, mode):
    """The single most likely move (the pick rule before planner.pick)."""
    from .mode_policy import MODE_CONFIGS
    from .planner import plan
    fury = MODE_CONFIGS[mode].allow_fury and state.players[0].pillz >= 3
    p = plan(state, 0, observed, fury)
    i = max(range(len(p.moves)), key=lambda i: p.probabilities[i])
    m = p.moves[i]
    return {"card_index": m.card, "pillz": m.pillz, "fury": m.fury}


def replay(folder, frame, css_width=None, session=None, log=print):
    from PIL import Image
    from .vision import RecognitionError

    folder = Path(folder)
    readings = match_frames(load_readings(folder), frame)
    if session is None:
        from .calibration import load_saved_calibration
        from .vision import Catalog, LocalOCR, VisionSession
        from .vod import AdvisorReader
        mode = next((r["recommendation"]["mode"] for r in readings
                     if isinstance(r.get("recommendation"), dict) and r["recommendation"].get("mode")), "training")
        reader = AdvisorReader(ocr=LocalOCR(), catalog=Catalog(allow_star_fallback=True))
        session = VisionSession(reader=reader, execute=False, mode=mode, advisor=True,
                                calibration=load_saved_calibration(folder.parent / "calibration.json"))
    if css_width is None:
        try:
            css_width = json.loads((folder.parent / "latest-geometry.json").read_text(encoding="utf-8"))["width"]
        except (OSError, ValueError, KeyError, TypeError):
            css_width = None
    log(f"{len(readings)} saved frames from {readings[0]['frame']} to {frame}; "
        f"canvas CSS width {css_width or 'from each frame'}")
    reader = session.reader
    first_diff = None
    result = {}
    for r in readings:
        path = folder / r["frame"]
        if not path.exists():
            log(f"  {r['frame']}: missing (deleted past the frame limit?)")
            continue
        capture = Image.open(path).convert("RGB")
        if hasattr(reader, "set_canvas_css_width"):
            reader.set_canvas_css_width(css_width or capture.width)
        if hasattr(reader, "capture"):
            reader.capture = capture
        try:
            result = session.step(capture.resize((1318, 744)))
        except (RecognitionError, ValueError) as error:
            result = {"status": f"error: {error}"}
        live_board, replay_board = r.get("board"), result.get("board")
        changes = diff(live_board, replay_board) if live_board and replay_board else []
        mark = "DIFFERS" if changes else ("same board" if live_board and replay_board else "")
        log(f"  {r['frame']}  live: {str(r.get('status', ''))[:60]!s:60}  replay: {str(result.get('status', ''))[:60]}  {mark}")
        if (live_board is None) != (replay_board is None):
            log(f"      a board was read {'live' if live_board else 'in the replay'} only")
        if changes and first_diff is None:
            first_diff = r["frame"]
            for line in changes:
                log(f"      {line}")
    log("")
    target = readings[-1]
    log(f"Target {frame}")
    log("  live board:   " + json.dumps(target.get("board")))
    log("  replay board: " + json.dumps(result.get("board")))
    for line in diff(target.get("board"), result.get("board")):
        log(f"    {line}")
    live_rec, replay_rec = target.get("recommendation"), result.get("recommendation")
    log(f"  live suggestion:   {live_rec and live_rec.get('reason')}")
    log(f"  replay suggestion: {replay_rec and replay_rec.get('reason')}")
    if session.state is not None and result.get("board"):
        log(f"  replay single most likely move (old pick rule): "
            f"{_top_move(session.state, session.observed, session.mode)}")
        log(f"  replay full state (incl. last_won, starting life/pillz, effect details):\n    {session.state!r}")
    log(f"First frame whose board differs: {first_diff or 'none'}")
    return {"first_difference": first_diff, "target_live": target.get("board"),
            "target_replay": result.get("board")}
