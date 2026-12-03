"""VOD mode: turn recorded matches (YouTube/Twitch downloads) into training rows.

Reads a video file frame by frame, finds the game board inside each frame,
and feeds the same reader and MatchRecorder that live play uses. It never
clicks anything and never goes online.

The 2025 streams use the older "Urban Rivals World" web client. Its cards sit
where CanvasReader expects them once the board panel is scaled to 1318x744,
but its HUD differs: the round number and clock are bottom-left, "YOUR TURN"
is bottom-centre, and life/pillz sit on the two name bars. WorldReader
overrides only those reads.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from .vision import CanvasReader, RecognitionError, normalize, parse_timer

REF_W, REF_H = 1318, 744
REF_ASPECT = REF_W / REF_H


def find_panel(frame, min_area=.2, aspect=(1.6, 1.95)):
    """(x, y, w, h) of the largest rectangle with the board's aspect, or None.

    The board panel is bounded by long straight edges; webcams and overlays
    add their own rectangles, so keep the largest one shaped like the board.
    `frame` is a BGR (OpenCV) array.
    """
    import cv2
    import numpy as np
    h, w = frame.shape[:2]
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.int16)
    vertical = (np.abs(np.diff(grey, axis=1)) > 25).astype(np.uint8)
    horizontal = (np.abs(np.diff(grey, axis=0)) > 25).astype(np.uint8)
    vertical = cv2.morphologyEx(vertical, cv2.MORPH_OPEN, np.ones((max(3, int(h * .3)), 1), np.uint8))
    horizontal = cv2.morphologyEx(horizontal, cv2.MORPH_OPEN, np.ones((1, max(3, int(w * .25))), np.uint8))
    xs = _lines(vertical.sum(axis=0))
    ys = _lines(horizontal.sum(axis=1))
    best = None
    for i, x1 in enumerate(xs):
        for x2 in xs[i + 1:]:
            for j, y1 in enumerate(ys):
                for y2 in ys[j + 1:]:
                    pw, ph = x2 - x1, y2 - y1
                    if not (aspect[0] <= pw / ph <= aspect[1]) or pw * ph < min_area * w * h:
                        continue
                    # Both sides must actually run along the rectangle.
                    if (vertical[y1:y2, x1].mean() < .5 or vertical[y1:y2, x2].mean() < .5
                            or horizontal[y1, x1:x2].mean() < .5 or horizontal[y2, x1:x2].mean() < .5):
                        continue
                    if best is None or pw * ph > best[2] * best[3]:
                        best = (x1 + 1, y1 + 1, pw, ph)
    return best


def _lines(counts):
    """Positions of long edges, merging neighbouring pixel columns/rows."""
    found = []
    for i, c in enumerate(counts):
        if c and (not found or i - found[-1][-1] > 2):
            found.append([i])
        elif c:
            found[-1].append(i)
    return [run[len(run) // 2] for run in found]


# The World client's two card rows sit ~5% closer together (relative to the
# panel) than the newer client's. A piecewise-linear vertical map puts titles,
# stars, stats and played markers where CanvasReader looks for them, and
# squeezes the two HUD strips slightly instead of cutting them off.
# (canvas y, panel y), both as fractions of height; measured on the
# Simple_dead EFC 09/25 streams (titles, stars, stats, pill markers).
WARP_Y = ((0.0, 0.0), (.07, (.07 + .028) / 1.053), (.93, (.93 + .028) / 1.053), (1.0, 1.0))


def crop_board(frame, panel):
    """PIL RGB image of the panel mapped onto the reader's 1318x744 canvas."""
    import cv2
    import numpy as np
    from PIL import Image
    x, y, w, h = panel
    crop = cv2.resize(frame[y:y + h, x:x + w], (REF_W, h), interpolation=cv2.INTER_CUBIC)
    ref, src = zip(*WARP_Y)
    rows = np.interp((np.arange(REF_H) + .5) / REF_H, ref, src) * h - .5
    map_y = np.repeat(rows.astype(np.float32)[:, None], REF_W, axis=1)
    map_x = np.repeat(np.arange(REF_W, dtype=np.float32)[None, :], REF_H, axis=0)
    board = cv2.remap(crop, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return Image.fromarray(cv2.cvtColor(board, cv2.COLOR_BGR2RGB))


def _panel_box(x1, y1, x2, y2):
    """A box measured on the unwarped panel, in warped canvas coordinates."""
    import numpy as np
    ref, src = zip(*WARP_Y)
    return (x1, float(np.interp(y1, src, ref)), x2, float(np.interp(y2, src, ref)))


class WorldReader(CanvasReader):
    """CanvasReader for the older web client's HUD (boxes on the 1318x744 panel)."""
    # Measured as fractions of the unwarped panel, then mapped like the pixels.
    ROUND_BOX = _panel_box(.005, .885, .085, .950)
    DIGIT_BOX = _panel_box(.080, .880, .130, .950)
    TIMER_BOX = _panel_box(.030, .940, .110, .995)
    TURN_BOX = _panel_box(.290, .935, .470, .995)
    RESULT_BOX = (0, 0, .5, .25)
    RESOURCE_BOXES = (
        ("our_life", _panel_box(.672, .942, .710, .990), "center", "center"),
        ("opponent_life", _panel_box(.262, .016, .300, .064), "center", "center"),
        ("our_pillz", _panel_box(.494, .942, .532, .990), "center", "center"),
        ("opponent_pillz", _panel_box(.488, .016, .522, .064), "center", "center"))

    def __init__(self, ocr=None, catalog=None):
        from .vision import Catalog
        # Same catalog as live play: every card at every evolution level.
        super().__init__(ocr, catalog or Catalog(allow_star_fallback=True))

    def banner(self, image):
        """Rebuild the newer client's banner from the World HUD pieces."""
        cached = getattr(self, "_banner", None)
        if cached is not None and cached[0] is image:
            return cached[1]
        text = self._read_banner(image)
        self._banner = (image, text)
        return text

    def _turn_text_drawn(self, image) -> bool:
        """Cheap pre-check: "YOUR TURN" is bright white text (about 6% of its
        box); with no white pixels there, skip the OCR."""
        import numpy as np
        w, h = image.size
        x1, y1, x2, y2 = self.TURN_BOX
        p = np.asarray(image.crop((int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))).convert("RGB"))
        return (p.min(axis=2) > 200).mean() > .02

    def _read_banner(self, image):
        if not self._turn_text_drawn(image):
            return ""
        turn = normalize(self.text(image, self.TURN_BOX, .7))
        if "yourturn" not in turn:
            return ""
        if "round" not in normalize(self.text(image, self.ROUND_BOX, .7)):
            return "YOUR TURN"
        # The yellow digit is dropped when read together with the label.
        digit = self.text(image, self.DIGIT_BOX, .7).strip()
        if not re.fullmatch(r"[1-4]", digit):
            return "YOUR TURN"
        return f"ROUND {digit} / 4 YOUR TURN"

    # A revealed opponent lead is drawn 10-20% larger (it pulses) with small
    # yellow corner brackets instead of the newer client's white selection
    # disc. Brackets are located individually; any left/right pair at the top
    # or bottom fixes the card's frame, and it is shrunk back to rest.
    CARD_DX, CARD_HALF_W = .0055, .070          # opponent card centre offset, half width
    CARD_CY, CARD_HALF_H = .272, .1815          # opponent card centre y, half height
    BRACKET_ASPECT = 1.41                       # bracket frame height / width
    BRACKET_INSET = (.034, .019)                # bracket frame -> card edge, per side

    @staticmethod
    def _brackets(image):
        """Centres and boxes of bracket-shaped yellow blobs on the opponent row."""
        import cv2
        import numpy as np
        p = np.asarray(image.convert("RGB")).astype("int16")
        h, w = p.shape[:2]
        r, g, b = p[..., 0], p[..., 1], p[..., 2]
        mask = ((r > 170) & (g > 100) & (b < 90) & (r > g)).astype("uint8")[:int(.54 * h)]
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        found = []
        unit = w / 1318
        for x, y, bw, bh, area in stats[1:]:
            # Half-filled L-shaped triangles ~12-17 px; skips stars (smaller),
            # title bars (wider) and the HUD icons at the top right.
            if (55 * unit * unit <= area <= 260 * unit * unit and 10 * unit <= min(bw, bh)
                    and max(bw, bh) <= 22 * unit and .3 <= area / (bw * bh) <= .65
                    and .1 * w < x < .9 * w):
                found.append((x / w, y / h, (x + bw) / w, (y + bh) / h))
        return found

    def lead_rects(self, image):
        """{slot: (left, top, right, bottom)} of bracket frames, as fractions."""
        blobs = self._brackets(image)
        rects = {}
        for i, x in enumerate(self.CENTERS):
            cx = x + self.CARD_DX
            corner = {}
            for box in blobs:
                bx, by = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                side = "l" if cx - .12 <= bx <= cx - .05 else "r" if cx + .05 <= bx <= cx + .12 else None
                zone = "t" if by < .15 else "b" if .40 <= by <= .53 else None
                if side and zone:
                    corner.setdefault(zone + side, []).append(box)
            pairs = [z for z in "bt" if corner.get(z + "l") and corner.get(z + "r")]
            if not pairs:
                continue
            zone = pairs[0]
            left = min(b[0] for b in corner[zone + "l"])
            right = max(b[2] for b in corner[zone + "r"])
            height = (right - left) * self.BRACKET_ASPECT * image.size[0] / image.size[1]
            tops = corner.get("tl", []) + corner.get("tr", [])
            bottoms = corner.get("bl", []) + corner.get("br", [])
            top = min(b[1] for b in tops) if tops else None
            bottom = max(b[3] for b in bottoms) if bottoms else None
            if top is None:
                top = bottom - height
            if bottom is None:
                bottom = top + height
            # Larger than a resting card, and not absurdly so.
            if 1.02 <= (right - left) / (2 * self.CARD_HALF_W) <= 1.45:
                rects[i] = (left, top, right, bottom)
        return rects

    def lead_slots(self, image):
        """Opponent slots framed by the yellow lead brackets."""
        return sorted(self.lead_rects(image))

    def unraise(self, image, rects):
        """Shrink enlarged lead cards back to the resting size the reader expects."""
        from PIL import Image
        if not rects:
            return image
        image = image.copy()
        w, h = image.size
        ix, iy = self.BRACKET_INSET
        for i, (left, top, right, bottom) in rects.items():
            cx = self.CENTERS[i] + self.CARD_DX
            dst = (int((cx - self.CARD_HALF_W) * w), int((self.CARD_CY - self.CARD_HALF_H) * h),
                   int((cx + self.CARD_HALF_W) * w), int((self.CARD_CY + self.CARD_HALF_H) * h))
            dx, dy = (right - left) * ix, (bottom - top) * iy
            src = (int((left + dx) * w), max(0, int((top + dy) * h)),
                   int((right - dx) * w), int((bottom - dy) * h))
            card = image.crop(src).resize((dst[2] - dst[0], dst[3] - dst[1]), Image.LANCZOS)
            # Blank the enlarged original first: its title and stats would
            # otherwise show around the smaller copy and garble the reads.
            image.paste((24, 24, 32), (int(left * w), max(0, int(top * h)),
                                       int(right * w), int(bottom * h)))
            image.paste(card, dst[:2])
        return image

    def board(self, image, previous=None, submitted=None, allow_mid_match=False):
        banner = self.banner(image)
        if "yourturn" not in normalize(banner):
            return None
        rects = self.lead_rects(image)
        self._leads = sorted(rects)
        flat = self.unraise(image, rects)
        self._banner = (flat, banner)
        return super().board(flat, previous, submitted, allow_mid_match)

    def title(self, image, box, minimum=.8):
        """A card under the streamer's mouse is lifted ~.02 and tilted; its
        title drops out of the resting band, so retry a band just above it.
        Only an empty read is retried, so resting titles are unchanged."""
        text = super().title(image, box, minimum)
        x1, y1, x2, y2 = box
        if text.strip() or y2 - y1 <= .08 or y1 <= .03:
            return text
        # Lifted by the mouse, then a tight band for dark foil title bars
        # (the full band picks up the holo art below and reads nothing).
        for band in ((x1 - .005, y1 - .01, x2 + .01, y1 + .045), (x1, y1 + .02, x2, y1 + .07)):
            text = super().title(image, band, minimum)
            if text.strip():
                return text
        # Hands are fixed for the whole match: a slot already identified in
        # this match keeps its name when the streamer's mouse lifts it out of
        # every band. Played markers and resources are still read each frame.
        if self.initial_hand is not None:
            side = 1 if y1 < .3 else 0
            slot = min(range(4), key=lambda i: abs(self.CENTERS[i] - (x1 + .055)))
            return self.initial_hand[side][slot].name
        return text

    def played_pillz(self, image, x, side):
        """Read the "xN" pill marker; a won card's trophy sits just above it,
        so try tighter bands. No digit-only fallback: on video it misreads the
        "x" as 1, and a skipped frame is better than a wrong bid."""
        if not self.played_marker(image, x, side):
            return None
        y = .695 if side == 0 else .245
        for box in ((x - .005, y, x + .05, y + .06), (x - .02, y + .01, x + .06, y + .05),
                    (x - .02, y + .02, x + .06, y + .065)):
            # The video font's "1" often reads as "l".
            match = re.search(r"[x×]\s*([\dlI|]{1,2})(?![\dlI|])", self.text(image, box, .5), re.I)
            if match:
                count = int(re.sub(r"[lI|]", "1", match[1]))
                if 1 <= count <= 99:
                    return count - 1
        raise RecognitionError("Played pill multiplier is unreadable")

    def raised_title(self, image, x, minimum=.8):
        # Titles are read at the resting position once the lead is shrunk.
        return ""

    def opponent_lead(self, image, hands, used, raised_titles):
        return [i for i in getattr(self, "_leads", ()) if i not in used[1]]

    def turn_seconds(self, image):
        return parse_timer(self.precise_text(image, self.TIMER_BOX, .7))

    def read_resources(self, image):
        """Life/pillz from the name bars. Plain text OCR on a slightly wider box
        reads these reliably; the digit-mask reader picked strokes of the
        heart icon beside them and turned "12" into "17"."""
        from collections import Counter
        resources = {}
        for name, (x1, y1, x2, y2), _, _ in self.RESOURCE_BOXES:
            # One read depends on the exact crop ("11" read "17" in one of
            # five); require a majority of five crops to agree.
            votes = Counter()
            for left, right in ((.02, .025), (.01, .025), (.02, .015), (.03, .03), (.005, .02)):
                digits = re.findall(r"\d{1,2}", self.text(image, (x1 - left, y1 - .005, x2 + right, y2 + .005), .5))
                if len(digits) == 1:
                    votes[int(digits[0])] += 1
            value, count = votes.most_common(1)[0] if votes else (None, 0)
            if count < 3:
                raise RecognitionError(f"{name}: no majority read {dict(votes)}")
            resources[name] = value
        # A digit fused with the heart icon reads "121": no match gets there.
        if any(not 0 <= v <= 50 for v in resources.values()):
            raise RecognitionError(f"Implausible life/pillz: {resources}")
        return resources

    def day(self, image):
        # The World client draws no day/night icon we can read; the engine
        # treats None as unknown.
        return None

    def stake_open(self, image):
        """The bet panel (pillz, Fury, FIGHT) covers the board; while it is open
        our HUD pillz already show the bet, so the frame describes no state."""
        # Only the FIGHT button: ability text such as "-20 Opp Attack" must
        # not count as an open panel.
        # The panel opens beside the chosen card, left or right of it.
        return "fight" in normalize(self.text(image, (0, .40, 1, .78), .7))

    def result(self, image):
        """'victory' / 'defeat' on the match-end screen, else None."""
        text = normalize(self.text(image, self.RESULT_BOX, .7))
        if "victory" in text:
            return "victory"
        if "defeat" in text:
            return "defeat"
        return None


class TaggedRecorder:
    """MatchRecorder wrapper that stamps rows with the video name and time."""

    def __init__(self, recorder, source: str):
        self.recorder = recorder
        self.source = source
        self.t = 0.0
        self.rows: list[dict] = []
        original = recorder._write

        def write(entry):
            entry = {**entry, "source": self.source, "t": round(self.t, 1)}
            self.rows.append(entry)
            original(entry)
        recorder._write = write

    def round(self, *args, **kwargs):
        return self.recorder.round(*args, **kwargs)

    def finish(self, *args, **kwargs):
        return self.recorder.finish(*args, **kwargs)


@dataclass
class VodScanner:
    """Feeds sampled video frames to WorldReader and the recorder.

    Mirrors VisionSession in Advisor mode: a board is accepted only after two
    consecutive identical readings, a round row is written when the accepted
    round advances by one, and the result row on the VICTORY/DEFEAT screen.
    """
    reader: WorldReader
    recorder: TaggedRecorder
    mode: str = "vod"
    debug_dir: Path | None = None
    redetect_after: int = 40          # unreadable frames before looking for the panel again
    min_gap: float = .45              # seconds between the two matching reads

    def __post_init__(self):
        self.panel = None
        self.misses = 0
        self.state = None
        self.candidate = None
        self.match_id = uuid.uuid4().hex
        self.finished = False
        self.rounds = 0
        self.dense = False
        self._result_checked = float("-inf")

    def _want_dense(self, image) -> bool:
        """Sample faster while a round board is up but not yet accepted: the
        streamer often opens the bet panel within a second."""
        match = re.search(r"ROUND (\d)", self.reader.banner(image))
        return bool(match) and (self.state is None or int(match[1]) != self.state.round)

    def _new_match(self):
        self.state = None
        self.candidate = None
        self.reader.initial_hand = None
        self.match_id = uuid.uuid4().hex
        self.finished = False

    def frame(self, frame, t: float) -> None:
        if self.panel is None or self.misses >= self.redetect_after:
            panel = find_panel(frame)
            self.misses = 0
            if panel is None:
                return
            self.panel = panel
        image = crop_board(frame, self.panel)
        self.recorder.t = t
        if self.state is not None and not self.finished:
            shown = re.search(r"ROUND (\d)", self.reader.banner(image))
            if shown and int(shown[1]) == self.state.round:
                # This round is already accepted (and frozen): betting frames
                # carry nothing new, so skip the expensive board read.
                self.misses = 0
                self.dense = False
                return
        try:
            board = self.reader.board(image, self.state, None, allow_mid_match=True)
        except RecognitionError:
            board = None
        if board is None:
            self.candidate = None
            self.misses += 1
            self.dense = self._want_dense(image)
            # The result screen stays up for seconds: check it every 2 s.
            if (not self.dense and not self.reader.banner(image)
                    and t - self._result_checked >= 2.0):
                self._result_checked = t
                result = self.reader.result(image)
                if result is not None:
                    self.misses = 0
                    if self.state is not None and not self.finished:
                        self.recorder.finish(self.match_id, self.mode, result)
                        self.finished = True
                    self.state = None
                    self.reader.initial_hand = None
            return
        self.misses = 0
        if self.reader.stake_open(image):
            return
        if self.finished or (self.state is not None and board.state.round < self.state.round):
            self._new_match()
            # Re-read against no history so the new match starts cleanly.
            return
        if self.state is not None and board.state.round == self.state.round:
            # Keep the first accepted reading of a round: later frames can
            # show pillz already moved into the bet.
            self.candidate = None
            self.dense = False
            return
        fingerprint = (board.state, board.observed_card, board.spent)
        if self.candidate is None or fingerprint != self.candidate[0]:
            self.candidate = (fingerprint, t)
            self.dense = True
            return
        if t - self.candidate[1] < self.min_gap:
            # Frames this close can share one animation glitch.
            return
        self.candidate = None
        if self.state is not None and board.state.round == self.state.round + 1:
            entry = self.recorder.round(self.match_id, self.mode, self.state, board.state, board.spent)
            if entry is not None:
                self.rounds += 1
                if self.debug_dir is not None:
                    self.debug_dir.mkdir(parents=True, exist_ok=True)
                    stem = Path(self.recorder.source).stem
                    if len(stem) > 60:
                        # Keep both ends: stream names often differ only in "part NN".
                        stem = stem[:25] + "~" + stem[-30:]
                    image.save(self.debug_dir / f"{stem}_{t:07.1f}_r{entry['round']}.png")
        if self.state is None or board.state.round >= self.state.round:
            self.state = board.state
        self.dense = False


def frames(path, fps: float = 2.0, start: float = 0.0, end: float | None = None,
           dense=None, dense_fps: float = 6.0):
    """(seconds, BGR frame) sampled at ~fps, reading sequentially (no seeking).

    While `dense()` is true, sample at dense_fps instead."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise OSError(f"Cannot open video: {path}")
    rate = cap.get(cv2.CAP_PROP_FPS) or 30.0
    every = max(1, round(rate / fps))
    every_dense = max(1, round(rate / dense_fps))
    if start:
        cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    index = int(round(start * rate))
    try:
        while True:
            step = every_dense if dense is not None and dense() else every
            if (index % step) == 0:
                ok, frame = cap.read()
                if not ok:
                    return
                t = index / rate
                if end is not None and t > end:
                    return
                yield t, frame
            elif not cap.grab():
                return
            index += 1
    finally:
        cap.release()


def scan(path, out="local/matches.jsonl", fps=2.0, debug_dir=None, mode="vod",
         start=0.0, end=None, reader=None, progress=None) -> list[dict]:
    """Read one video; append its rows to `out` and return them."""
    from .recorder import MatchRecorder
    path = Path(path)
    recorder = TaggedRecorder(MatchRecorder(out), path.name)
    scanner = VodScanner(reader or WorldReader(), recorder, mode,
                         Path(debug_dir) if debug_dir else None)
    for t, frame in frames(path, fps, start, end, dense=lambda: scanner.dense):
        scanner.frame(frame, t)
        if progress is not None:
            progress(t, scanner)
    return recorder.rows


def table(rows) -> str:
    """video time | round | my card + pillz | their card + pillz | winner."""
    def fmt(t):
        return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:04.1f}"
    lines = [f"{'video time':>11} | rnd | {'my card + pillz':<26} | {'their card + pillz':<26} | winner"]
    for row in rows:
        if row.get("type") == "result":
            lines.append(f"{fmt(row['t']):>11} | --- | match result: {row['result']}")
            continue
        cards = []
        for side in range(2):
            card = row["hands"][side][row["played"][side]]["name"]
            pillz = row["pillz"][side]
            fury = " +Fury" if row["fury"][side] else ""
            cards.append(f"{card} {pillz if pillz is not None else '?'}p{fury}")
        winner = {0: "me", 1: "them", None: "?"}[row["winner"]]
        lines.append(f"{fmt(row['t']):>11} | {row['round']:>3} | {cards[0]:<26} | {cards[1]:<26} | {winner}")
    return "\n".join(lines)
