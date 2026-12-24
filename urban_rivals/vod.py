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

import copy
import re
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .vision import ROUND_SHOWN, CanvasReader, RecognitionError, normalize, opponents_turn, parse_timer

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


def full_screen_panel(frame):
    """Panel of a full-screen World client: it fills the frame, cut by
    about 8 px left and right and 16 px top and bottom of a 1280x720 frame
    (Simple_dead EFC parts 32-35). Coordinates can lie outside the frame."""
    h, w = frame.shape[:2]
    px, py = round(w * 8 / 1280), round(h * 16 / 720)
    return (-px, -py, w + 2 * px, h + 2 * py)


def crop_board(frame, panel):
    """PIL RGB image of the panel mapped onto the reader's 1318x744 canvas.
    Parts of the panel outside the frame are black."""
    import cv2
    import numpy as np
    from PIL import Image
    x, y, w, h = panel
    fh, fw = frame.shape[:2]
    if x < 0 or y < 0 or x + w > fw or y + h > fh:
        pad = max(0, -x, -y, x + w - fw, y + h - fh)
        frame = cv2.copyMakeBorder(frame, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
        x, y = x + pad, y + pad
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


def clock_icon(frame, ocr):
    """True for the sun, False for the moon beside the "hh:mm" game clock at
    the top right of the frame, else None."""
    import numpy as np
    from PIL import Image
    import cv2
    H, W = frame.shape[:2]
    box = (.5, 0, 1, .1)
    image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    # The icon is sometimes read as part of the token ("α 11:09").
    clocks = [left for text, left, _ in ocr.tokens(image, box, .7)
              if re.fullmatch(r"\D{0,2}\s*\d{1,2}[:.]\d{2}", text.strip())]
    if len(clocks) != 1:
        return None
    # The token's box starts a little left of the digits: the icon is around
    # that edge, the white digits to its right count as neither colour.
    x1, x2 = max(0, int((clocks[0] - .035) * W)), int((clocks[0] + .035) * W)
    p = frame[0:int(.1 * H), x1:x2].astype("int16")
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    unit = (H / 720) ** 2
    yellow = int(((r > 180) & (g > 140) & (b < 90)).sum())
    blue = int(((b > 170) & (b - r > 60)).sum())
    if yellow >= 20 * unit and blue < yellow / 4:
        return True
    if blue >= 20 * unit and yellow < blue / 4:
        return False
    return None


class ClashTotals:
    """Attack totals on the clash screen, read from the whole video frame
    (self.frame, set by VodScanner) with self.ocr."""
    # English and French ("TON ATTAQUE" / "ATTAQUE ADVERSAIRE") clients.
    ATTACK_LABELS = {"yourattack": 0, "opponentattack": 1, "tonattaque": 0, "attaqueadversaire": 1}

    def attacks(self):
        """(ours, theirs) attack on the clash screen, None where unread.

        Each total sits right above or below its "YOUR ATTACK" / "OPPONENT
        ATTACK" label and counts up while modifiers apply; the caller keeps
        the last value read twice in a row."""
        if self.frame is None:
            return None
        H, W = self.frame.shape[:2]
        found = _full_ocr(self.ocr, self.frame)
        boxes = []
        for points, text, score in found:
            xs, ys = [p[0] for p in points], [p[1] for p in points]
            boxes.append((normalize(text), float(score), min(xs), max(xs), min(ys), max(ys)))
        self.last_pillz = None
        if getattr(self, "bottom_round", False):
            # Bottom-round window: under each total "(6x4)" = attack power x
            # pillz used (bid + 1). It counts up with the total but, unlike the
            # big stylised total, it reads reliably. Ours is on the right.
            found_pillz = [set(), set()]
            for key, score, x0, x1, y0, y1 in boxes:
                term = re.fullmatch(r"(\d{1,2})[x×](\d{1,2})", key.replace("×", "x"))
                if term and score >= .8 and 1 <= int(term[2]) <= 30:
                    found_pillz[0 if (x0 + x1) / 2 > W / 2 else 1].add(int(term[2]))
            self.last_pillz = tuple(next(iter(v)) if len(v) == 1 else None for v in found_pillz)
        out = [None, None]
        heights = [None, None]     # height of each total read beside its label
        labelled = [False, False]
        label_box = [None, None]   # where each small label was read

        def beside(x0, x1, y0, y1, plain):
            """Totals read right above or below a label's box."""
            lw, lh = x1 - x0, y1 - y0
            near = [(min(abs(b[5] - y0), abs(b[4] - y1)), int(b[0]), b[5] - b[4], (b[2] + b[3]) / 2) for b in boxes
                    if b[0].isdigit() and b[1] >= .8 and b[5] - b[4] >= (1.2 if plain else 1.5) * lh
                    and x0 - .5 * lw <= (b[2] + b[3]) / 2 <= x1 + .5 * lw
                    and (b[5] <= y0 + .3 * lh if plain else True)
                    and min(abs(b[5] - y0), abs(b[4] - y1)) <= 2 * lh]
            if not near:
                # A lone digit is easily missed at full-frame scale: read the
                # spaces above and below the label up close.
                import cv2
                from PIL import Image
                image = Image.fromarray(cv2.cvtColor(self.frame, cv2.COLOR_BGR2RGB))
                for top, bottom in ((y0 - (2.5 if plain else 4.5) * lh, y0),) + (() if plain else ((y1, y1 + 4.5 * lh),)):
                    box = (max(0, x0 - .3 * lw) / W, max(0, top) / H, min(W, x1 + .3 * lw) / W, min(H, bottom) / H)
                    digits = [t for t, _, _ in self.ocr.tokens(image, box, .8) if t.isdigit()]
                    if len(digits) == 1:
                        near.append((0, int(digits[0]), None, None))
            return near

        for key, score, x0, x1, y0, y1 in boxes:
            side = self.ATTACK_LABELS.get(key)
            lh = y1 - y0
            plain = side is None and key == "attack" and score >= .9 and lh >= H / 20
            if plain:
                # World client: a big plain "ATTACK" with the total above it,
                # ours over the card on the right, theirs on the left.
                side = 0 if (x0 + x1) / 2 > W / 2 else 1
            if side is None:
                continue
            labelled[side] = True
            if not plain:
                label_box[side] = (x0, x1, y0, y1)
            near = beside(x0, x1, y0, y1, plain)
            if len({n[1] for n in near}) == 1:
                out[side] = near[0][1]
                if near[0][2] is not None:
                    heights[side] = (near[0][2], near[0][3])
        vs = [b for b in boxes if b[0] == "vs" and b[5] - b[4] >= H / 15]
        for side in range(2):
            other = 1 - side
            if out[side] is not None or labelled[side] or label_box[other] is None or len(vs) != 1:
                continue
            # The newer client lays the two small labels out point-symmetric
            # about the "VS" (ours top right, theirs bottom left): when OCR
            # misses one label (French stream, 844 s), read beside its mirror.
            cx, cy = (vs[0][2] + vs[0][3]) / 2, (vs[0][4] + vs[0][5]) / 2
            x0, x1, y0, y1 = label_box[other]
            near = beside(2 * cx - x1, 2 * cx - x0, 2 * cy - y1, 2 * cy - y0, False)
            if len({n[1] for n in near}) == 1:
                out[side] = near[0][1]
                if near[0][2] is not None:
                    heights[side] = (near[0][2], near[0][3])
        for side in range(2):
            other = 1 - side
            if out[side] is not None or labelled[side] or heights[other] is None:
                continue
            # The newer client's small "OPPONENT ATTACK" label is often hidden
            # under the pillz icons; its total is the one other number as big
            # as ours, on the other half of the frame.
            h, x = heights[other]
            big = {int(b[0]) for b in boxes if b[0].isdigit() and b[1] >= .9
                   and b[5] - b[4] >= .8 * h and ((b[2] + b[3]) / 2 > W / 2) != (x > W / 2)}
            if len(big) == 1:
                out[side] = big.pop()
        return tuple(out) if any(v is not None for v in out) else None


    @staticmethod
    def _digits(tokens):
        """OCR tokens beside a heart, upper-cased; digits read apart ("1", "0") join left to right."""
        words = [(t.strip().upper(), x) for t, x, _ in tokens]
        if len(words) > 1 and all(w.isdigit() for w, _ in words):
            return ["".join(w for w, _ in sorted(words, key=lambda word: word[1]))]
        return [w for w, _ in words]

    def result_lives(self):
        """(ours, theirs) life on the match-end screen, else None.

        Each player's row shows its life as one stylised digit (or two) just
        left of a small red heart: ours in the upper row, theirs in the lower
        one. The winner's "0" can read as "D"/"O" in that font."""
        if self.frame is None:
            return None
        import cv2
        import numpy as np
        from PIL import Image
        frame = self.frame
        H, W = frame.shape[:2]
        b, g, r = (frame[..., i].astype(int) for i in range(3))
        red = ((r > 170) & (g < 70) & (b < 80)).astype(np.uint8)
        red[:int(.15 * H)] = 0
        red[int(.75 * H):] = 0
        n, _, stats, _ = cv2.connectedComponentsWithStats(red)
        # Hearts are small and filled; the red "DEFEAT" letters are twice as
        # tall. The bottom-round window draws them larger (about .04 H).
        tallest = .045 if getattr(self, "bottom_round", False) else .03
        hearts = sorted(((x, y, w, h) for x, y, w, h, area in stats[1:]
                         if .012 * H <= h <= tallest * H and .7 <= w / h <= 1.5 and area > .4 * w * h),
                        key=lambda heart: heart[1])
        if not 2 <= len(hearts) <= 6:
            return None
        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        read = []      # (y, life) for each red shape with one number beside it
        for x, y, w, h in hearts:
            # Wide enough for two digits: a narrower box cut "10" down to "0".
            box = ((x - 5 * h) / W, (y - .6 * h) / H, (x - .2 * h) / W, (y + 1.6 * h) / H)
            tokens = self._digits(self.ocr.tokens(image, box, .5))
            if not tokens:
                # A lone digit on the 1080p French stream is too small for
                # the detector; read it again four times larger.
                crop = image.crop((int(box[0] * W), int(box[1] * H), int(box[2] * W), int(box[3] * H)))
                crop = crop.resize((crop.width * 4, crop.height * 4), Image.LANCZOS)
                tokens = self._digits(self.ocr.tokens(crop, (0, 0, 1, 1), .5))
            if len(tokens) != 1:
                continue      # a red avatar or icon, not a heart
            token = "0" if tokens[0] in ("D", "O") else tokens[0]
            if token.isdigit() and int(token) <= 99:
                read.append((y, int(token)))
        if len(read) != 2 or read[1][0] - read[0][0] < .1 * H:
            return None
        return read[0][1], read[1][1]

class WorldReader(ClashTotals, CanvasReader):
    """CanvasReader for the older web client's HUD (boxes on the 1318x744 panel)."""
    # Measured as fractions of the unwarped panel, then mapped like the pixels.
    ROUND_BOX = _panel_box(.005, .885, .085, .950)
    DIGIT_BOX = _panel_box(.080, .880, .130, .950)
    TIMER_BOX = _panel_box(.030, .940, .110, .995)
    TURN_BOX = _panel_box(.290, .935, .470, .995)
    # "OPPONENT'S TURN" is drawn top right, beside the opponent's pillz
    # (measured on the warped canvas).
    OPP_TURN_BOX = (.53, .005, .72, .06)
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
        self.frame = None          # the whole video frame (BGR), set by VodScanner

    def banner(self, image):
        """Rebuild the newer client's banner from the World HUD pieces."""
        cached = getattr(self, "_banner", None)
        if cached is not None and cached[0] is image:
            return cached[1]
        text = self._read_banner(image)
        self._banner = (image, text)
        return text

    def _turn_text_drawn(self, image, box=None) -> bool:
        """Cheap pre-check: "YOUR TURN" is bright white text (about 6% of its
        box); with no white pixels there, skip the OCR."""
        import numpy as np
        w, h = image.size
        x1, y1, x2, y2 = box or self.TURN_BOX
        p = np.asarray(image.crop((int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))).convert("RGB"))
        return (p.min(axis=2) > 200).mean() > .02

    def _read_banner(self, image):
        label = ""
        if self._turn_text_drawn(image) and "yourturn" in normalize(self.text(image, self.TURN_BOX, .7)):
            label = "YOUR TURN"
        elif (self._turn_text_drawn(image, self.OPP_TURN_BOX)
              and "opponentsturn" in normalize(self.text(image, self.OPP_TURN_BOX, .7))):
            label = "OPPONENT'S TURN"
        if not label:
            return ""
        # The yellow digit is dropped when read together with the label, so
        # it is read on its own. Pop-ups (e.g. a seasonal mission card) can
        # hide the word "ROUND" but not the digit; board() still checks the
        # round against the number of played cards.
        digit = self.text(image, self.DIGIT_BOX, .5).strip()
        # This font's 4 has an open top and reads as a letter.
        digit = {"h": "4", "H": "4", "u": "4", "U": "4", "y": "4", "Y": "4"}.get(digit, digit)
        if not re.fullmatch(r"[1-4]", digit):
            return label
        return f"ROUND {digit} / 4 {label}"

    # A revealed opponent lead is drawn 10-20% larger (it pulses) with small
    # yellow corner brackets instead of the newer client's white selection
    # disc. Brackets are located individually; any left/right pair at the top
    # or bottom fixes the card's frame, and it is shrunk back to rest.
    CARD_DX, CARD_HALF_W = .0055, .070          # opponent card centre offset, half width
    CARD_CY, CARD_HALF_H = .272, .1815          # opponent card centre y, half height
    BRACKET_ASPECT = 1.41                       # bracket frame height / width
    BRACKET_INSET = (.034, .019)                # bracket frame -> card edge, per side

    @staticmethod
    def _brackets(image, rows=(0, .54)):
        """Boxes of bracket-shaped yellow blobs between the `rows` fractions
        of height (default: the opponent row), as fractions of the image."""
        import cv2
        import numpy as np
        p = np.asarray(image.convert("RGB")).astype("int16")
        h, w = p.shape[:2]
        r, g, b = p[..., 0], p[..., 1], p[..., 2]
        top = int(rows[0] * h)
        mask = ((r > 170) & (g > 100) & (b < 90) & (r > g)).astype("uint8")[top:int(rows[1] * h)]
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        found = []
        unit = w / 1318
        for x, y, bw, bh, area in stats[1:]:
            # Half-filled L-shaped triangles ~12-17 px; skips stars (smaller),
            # title bars (wider) and the HUD icons at the top right.
            if (55 * unit * unit <= area <= 260 * unit * unit and 10 * unit <= min(bw, bh)
                    and max(bw, bh) <= 22 * unit and .3 <= area / (bw * bh) <= .65
                    and .1 * w < x < .9 * w):
                found.append((x / w, (y + top) / h, (x + bw) / w, (y + top + bh) / h))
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
        if "opponentsturn" in normalize(banner):
            return self._awaiting_board(image, banner, previous, submitted, allow_mid_match)
        if "yourturn" not in normalize(banner):
            return None
        rects = self.lead_rects(image)
        self._leads = sorted(rects)
        flat = self.unraise(image, rects)
        self._banner = (flat, banner)
        return super().board(flat, previous, submitted, allow_mid_match)

    def _awaiting_board(self, image, banner, previous, submitted, allow_mid_match):
        """An "OPPONENT'S TURN" board before anyone has played this round: the
        opponent leads and has not chosen yet, so it shows the same state a
        "YOUR TURN" board would. In a round we lead, the same banner follows
        our play and our HUD pillz already have the bet taken off. Initiative
        alternates, so such a board is read only right after an accepted
        previous round; CanvasReader.board then rejects it unless the
        opponent holds the initiative."""
        shown = re.search(r"ROUND\s*(\d)", banner)
        if (not allow_mid_match or previous is None or not shown
                or int(shown[1]) != previous.round + 1 or self.lead_rects(image)):
            return None
        self._leads = []
        self._banner = (image, banner.replace("OPPONENT'S TURN", "YOUR TURN"))
        self._opponent_to_lead = True
        try:
            return super().board(image, previous, submitted, allow_mid_match)
        finally:
            self._opponent_to_lead = False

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
        """'victory' / 'defeat' / 'draw' on the match-end screen, else None.

        Only a word on its own counts: card abilities such as "Defeat: +2
        Life" are on screen all match long."""
        for text, _, _ in self.ocr.tokens(image, self.RESULT_BOX, .7):
            word = normalize(text)
            if word in ("victory", "defeat", "draw"):
                return word
        return None


# --- Newer client (the one CanvasReader was built for) ----------------------
#
# Streams of the newer client have no bordered panel, and streamers put
# webcams, chat and deck strips anywhere around (or over) it. The round banner
# "ROUND n/4 · YOUR TURN · mm:ss" scales with the board, so its two ends give
# the board's scale and offset in the frame. Measured on 1318x744 fixtures:
BANNER_ROUND_LEFT = 389     # left edge of "ROUND"
BANNER_TIMER_RIGHT = 922    # right edge of the turn clock
BANNER_CY = 373             # vertical centre of the banner
BANNER_HEIGHT = 26          # height of the "ROUND n/4" text


def _full_ocr(ocr, frame, side=1344):
    """RapidOCR over a whole BGR frame at a detector size big enough for
    banner-sized text, restoring the shared detector settings afterwards."""
    detector = ocr.model.text_det
    previous = detector.limit_side_len, getattr(detector, "limit_type", None)
    try:
        detector.limit_side_len = side
        if previous[1] is not None:
            detector.limit_type = "max"
        result, _ = ocr.model(frame)
    finally:
        detector.limit_side_len = previous[0]
        if previous[1] is not None:
            detector.limit_type = previous[1]
    from .vision import english
    return [(points, english(text), score) for points, text, score in result or []]


def banner_geometry(found):
    """(x0, y0, scale) of the 1318x744 reference canvas from OCR results
    [(points, text, score)] in frame pixels, or None without a full banner."""
    rounds, clocks, turns = [], [], []
    for points, text, score in found:
        if float(score) < .8:
            continue
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        box = (min(xs), min(ys), max(xs), max(ys))
        if "yourturn" in normalize(text):
            turns.append(box)
        if re.match(r"ROUND\s*[1-4]", text.strip(), re.I):
            # The French client's banner often comes back as one token
            # ("TOUR1/4·TONTOUR"): its box is taller, and its width differs
            # from the English text, so the card names correct the scale.
            rounds.append(box + ("yourturn" in normalize(text),))
        elif re.fullmatch(r"\d\d:\d\d", text.strip()):
            clocks.append(box)
    for x1, y1, x2, y2, merged in rounds:
        cy, height = (y1 + y2) / 2, y2 - y1
        # Only the "YOUR TURN" banner has the measured ends; "OPPONENT'S
        # TURN" is longer and moves both.
        if not any(abs((ty1 + ty2) / 2 - cy) <= height * .6 for _, ty1, _, ty2 in turns):
            continue
        for cx1, cy1, cx2, cy2 in clocks:
            if cx1 <= x2 or abs((cy1 + cy2) / 2 - cy) > height * .6:
                continue
            scale = (cx2 - x1) / (BANNER_TIMER_RIGHT - BANNER_ROUND_LEFT)
            # The clock that belongs to the banner sits at a fixed distance:
            # the text height must agree with the scale it implies.
            if not .65 <= height / (BANNER_HEIGHT * scale) <= (1.7 if merged else 1.4):
                continue
            return (x1 - BANNER_ROUND_LEFT * scale, cy - BANNER_CY * scale, scale)
    return None


NAME_TOP_Y = 92               # card-name centre, opponent row (reference px)
NAME_BOTTOM_Y = 427           # card-name centre, our row
NAME_X0 = 314                 # name centre of the first card
NAME_STEP = 246.7             # between neighbouring cards


def _name_row(tokens):
    """Largest run of card-name tokens on one line: [(cx, cy)]."""
    best = []
    for _, cy, h in tokens:
        row = [(x, y) for x, y, hh in tokens if abs(y - cy) <= .4 * h and abs(hh - h) <= .4 * h]
        if len(row) > len(best):
            best = row
    return best


def names_geometry(found, banner):
    """(x0, y0, scale) fitted to the card-name rows, near the `banner` fit.

    In some windows the round banner keeps a fixed size while the board
    scales (like the HUD), so the banner alone misjudges the board. The card
    names are part of the board: with at least three names on each row, the
    row distance gives the scale and the names give the offset. None if the
    rows are not found."""
    _, banner_y, banner_scale = banner
    cy_banner = banner_y + BANNER_CY * banner_scale
    above, below = [], []
    for points, text, score in found:
        letters = re.sub(r"[^A-Za-z]", "", text)
        if float(score) < .8 or len(letters) < 3 or sum(c.isupper() for c in letters) < .8 * len(letters):
            continue
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        token = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(ys) - min(ys))
        (above if token[1] < cy_banner else below).append(token)
    top, bottom = _name_row(above), _name_row(below)
    if len(top) < 3 or len(bottom) < 3:
        return None
    ty = sum(y for _, y in top) / len(top)
    by = sum(y for _, y in bottom) / len(bottom)
    scale = (by - ty) / (NAME_BOTTOM_Y - NAME_TOP_Y)
    if not .6 * banner_scale <= scale <= 1.6 * banner_scale:
        return None
    step = NAME_STEP * scale
    xs = sorted(x for x, _ in top + bottom)
    first = xs[0]
    slots = [round((x - first) / step) for x in xs]
    if max(slots) > 3 or any(abs(x - first - k * step) > .15 * step for x, k in zip(xs, slots)):
        return None
    # Cards scale with the name spacing; some windows also squeeze the rows
    # together (parts 53-56), so prefer the spacing when it spans the row.
    if max(slots) >= 2:
        mean_k, mean_x = sum(slots) / len(slots), sum(xs) / len(xs)
        spacing = (sum((k - mean_k) * (x - mean_x) for k, x in zip(slots, xs))
                   / sum((k - mean_k) ** 2 for k in slots))
        scale = spacing / NAME_STEP
    # The leftmost name may not be the first card: pick the slot shift that
    # centres the board on the banner, which is centred in both layouts.
    centre = (BANNER_ROUND_LEFT + BANNER_TIMER_RIGHT) / 2
    banner_cx = banner[0] + centre * banner_scale
    best = None
    for shift in range(0, 4 - max(slots)):
        x0 = sum(x - (NAME_X0 + (k + shift) * NAME_STEP) * scale for x, k in zip(xs, slots)) / len(xs)
        miss = abs(x0 + centre * scale - banner_cx)
        if best is None or miss < best[0]:
            best = (miss, x0)
    y0 = (ty - NAME_TOP_Y * scale + by - NAME_BOTTOM_Y * scale) / 2
    return best[1], y0, scale


def top_banner_geometry(found, shape):
    """Board geometry for windows with "Round n/4 · mm:ss" at the top of the
    frame and no middle banner (Simple_dead parts 53-56): fitted from the
    card names, with the rows split at 38% of the height and the board
    centred."""
    height, width = shape[:2]
    if not any(float(score) >= .8 and re.search(r"Round\s*[1-4]\s*/\s*4", text, re.I)
               and max(p[1] for p in points) < .1 * height for points, text, score in found):
        return None
    scale = height / REF_H
    centre = (BANNER_ROUND_LEFT + BANNER_TIMER_RIGHT) / 2
    guess = (width / 2 - centre * scale, .38 * height - BANNER_CY * scale, scale)
    return names_geometry(found, guess)


def bottom_round_geometry(found, shape):
    """Board geometry for windows with a "ROUND n" box in the bottom-left
    corner, "YOUR TURN" bottom centre and life/pillz in bars at the top and
    bottom (WMDSapphire, 2025-26 client): fitted from the card names, the
    board centred, rows split at 37% of the height."""
    height, width = shape[:2]
    rounds = [min(p[0] for p in points) for points, text, score in found
              if float(score) >= .8 and re.fullmatch(r"ROUND\s*[1-4]?", text.strip(), re.I)
              and max(p[0] for p in points) < .45 * width and min(p[1] for p in points) > .8 * height]
    if not rounds:
        return None
    scale = height / 835
    # Some streams put a webcam and deck list left of the game (Mini Macho,
    # 2026): the game then starts just left of its "ROUND" box, and names in
    # that side panel are not the board's.
    left = 0.0 if rounds[0] < .2 * width else rounds[0] - 40 * scale
    if left:
        found = [f for f in found if min(p[0] for p in f[0]) >= left]
    centre = (BANNER_ROUND_LEFT + BANNER_TIMER_RIGHT) / 2
    guess = ((left + width) / 2 - centre * scale, .37 * height - BANNER_CY * scale, scale)
    return names_geometry(found, guess)


def locate_canvas(frame, ocr):
    """Board geometry in a BGR frame of the newer client, or None."""
    found = _full_ocr(ocr, frame)
    banner = banner_geometry(found)
    if banner is None:
        return top_banner_geometry(found, frame.shape) or bottom_round_geometry(found, frame.shape)
    names = names_geometry(found, banner)
    if names is not None and abs(names[2] / banner[2] - 1) > .04:
        return names
    return banner


def crop_canvas(frame, geometry):
    """PIL RGB 1318x744 image of the reference canvas at `geometry`; parts
    outside the frame are black."""
    import cv2
    import numpy as np
    from PIL import Image
    x0, y0, scale = geometry
    matrix = np.float32([[scale, 0, x0], [0, scale, y0]])
    board = cv2.warpAffine(frame, matrix, (REF_W, REF_H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
    return Image.fromarray(cv2.cvtColor(board, cv2.COLOR_BGR2RGB))


def _vote_number(reader, image, box):
    """(value, votes): majority of five text reads of one box, value None
    without a majority. Text OCR often finds nothing for a lone digit."""
    from collections import Counter
    x1, y1, x2, y2 = box
    votes = Counter()
    for left, right in ((.02, .025), (.01, .025), (.02, .015), (.03, .03), (.005, .02)):
        digits = re.findall(r"\d{1,2}", reader.text(image, (x1 - left, y1 - .005, x2 + right, y2 + .005), .5))
        if len(digits) == 1:
            votes[int(digits[0])] += 1
    value, count = votes.most_common(1)[0] if votes else (None, 0)
    return (value if count >= 3 else None), votes


def _without_heart(image, box):
    """`image` with the white heart beside a life number painted bar-red (a
    copy), or `image` itself when no heart is found. The text vote reads a
    little past the box and takes the heart for a digit ("7" -> 70, "9" -> 6).
    The heart is a solid blob at least as wide as tall; digits are not."""
    import cv2
    import numpy as np
    from PIL import Image
    W, H = image.size
    x1, y1, x2, y2 = int((box[0] - .03) * W), int(box[1] * H), int((box[2] + .045) * W), int(box[3] * H)
    pixels = np.array(image.crop((x1, y1, x2, y2)).convert("RGB"))
    white = (pixels.min(axis=2) > 150).astype("uint8")
    count, labels, stats, _ = cv2.connectedComponentsWithStats(white)
    hearts = [i for i in range(1, count) if stats[i][3] >= .25 * (y2 - y1)
              and .95 <= stats[i][2] / stats[i][3] <= 1.5 and stats[i][4] >= .6 * stats[i][2] * stats[i][3]]
    if len(hearts) != 1:
        return image
    blob = cv2.dilate((labels == hearts[0]).astype("uint8"), np.ones((5, 5), np.uint8)) > 0
    pixels[blob] = (180, 0, 20)
    out = image.copy()
    out.paste(Image.fromarray(pixels), (x1, y1))
    return out


def _vote_numbers(reader, image, boxes):
    """Majority of five text reads per box (see WorldReader.read_resources)."""
    values = {}
    for name, box in boxes:
        value, votes = _vote_number(reader, image, box)
        if value is None:
            raise RecognitionError(f"{name}: no majority read {dict(votes)}")
        values[name] = value
    if any(not 0 <= v <= 50 for v in values.values()):
        raise RecognitionError(f"Implausible life/pillz: {values}")
    return values


def _icons(mask, top, bottom, low, high, fill):
    """(x, y, w, h) of roughly square blobs `low`..`high` px tall in rows top..bottom."""
    import cv2
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask[top:bottom])
    return [(x, y + top, w, h) for x, y, w, h, area in stats[1:count]
            if low <= h <= high and .6 <= w / h <= 1.6 and area / (w * h) > fill]


def frame_hud_boxes(frame, bar=False):
    """Life/pillz boxes (frame fractions) located from the HUD icons.

    Some newer-client windows are taller than the board, so the HUD sits at
    the window edges, outside the fitted canvas. Offsets are in icon widths.

    bar=False (Simple_dead parts 57-71): top row (opponent) heart, life,
    pillz to its right; bottom row (us) pillz, then heart and life. Located
    from the red hearts.

    bar=True (parts 53-56): life and pillz at the two ends of a bar; pillz
    (yellow digits) follow the pill icon on both rows, our life comes before
    its heart. Located from the hearts and the pill icons' purple half.

    None unless exactly one icon of each kind is found in each row."""
    import cv2
    H, W = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = (((hue < 8) | (hue > 172)) & (sat > 150) & (val > 150)).astype("uint8") * 255
    purple = ((hue >= 125) & (hue <= 160) & (sat > 120) & (val > 120)).astype("uint8") * 255
    # A poisoned player's heart is drawn green.
    green = ((hue >= 45) & (hue <= 85) & (sat > 80) & (val > 170)).astype("uint8") * 255
    boxes = {}
    rows = (("top", (0, int(.05 * H))), ("bottom", (int(.94 * H), H)))
    if bar:
        rows = (("top", (0, int(.07 * H))), ("bottom", (int(.93 * H), H)))
    for row, (top, bottom) in rows:
        hearts = _icons(red, top, bottom, .007 * H, .035 * H, .55)
        if not hearts:
            hearts = _icons(green, top, bottom, .007 * H, .035 * H, .55)
        if len(hearts) > 1 and not bar:
            # A poisoned player also gets a green "POISON" badge: the heart
            # is the icon with the pill icon beside it on the same line.
            pills = _icons(purple, top, bottom, .005 * H, .035 * H, .3)
            hearts = [h for h in hearts if any(
                abs(h[1] + h[3] / 2 - q[1] - q[3] / 2) <= .015 * H and abs(q[0] - h[0]) <= 12 * h[2]
                for q in pills)]
        if bar:
            # Card art can add red or purple specks: keep the one heart and
            # pill icon that share the HUD's line.
            pills = _icons(purple, top, bottom, .005 * H, .02 * H, .4)
            pairs = [(heart, pill) for heart in hearts for pill in pills
                     if abs(heart[1] + heart[3] / 2 - pill[1] - pill[3] / 2) <= .012 * H]
            if len(pairs) != 1:
                return None
            hearts, pills = [pairs[0][0]], [pairs[0][1]]
        if len(hearts) != 1:
            return None
        x, y, w, h = hearts[0]
        cy = y + h / 2
        y1, y2 = (cy - 1.3 * h) / H, (cy + 1.3 * h) / H
        if bar:
            # Small hearts here; their red is often cut short, so size by
            # the larger side.
            u = max(w, h)
            y1, y2 = (cy - 1.8 * u) / H, (cy + 1.8 * u) / H
            life = ((x - 5.4 * u) / W, y1, (x - .5 * u) / W, y2) if row == "bottom" else                 ((x + 1.3 * u) / W, y1, (x + 5.6 * u) / W, y2)
        else:
            life = ((x + w) / W, y1, (x + 4.3 * w) / W, y2)
        if bar:
            px, py, pw, ph = pills[0]
            pcy = py + ph / 2
            # The bar's yellow may enter on the right; the digit reader drops
            # shapes touching the box edge.
            pillz = ((px + 2.3 * pw) / W, (pcy - 2.6 * ph) / H, (px + 9 * pw) / W, (pcy + 2.6 * ph) / H)
        else:
            # The digits follow the pill icon; its distance from the heart
            # differs between windows (6.4 heart widths in parts 57-71, 5.4
            # in the French stream), so place the box from the icon.
            icons = [q for q in _icons(purple, top, bottom, .005 * H, .035 * H, .3)
                     if abs(q[1] + q[3] / 2 - cy) <= .015 * H and 2 * w <= abs(q[0] - x) <= 12 * w
                     and (q[0] > x if row == "top" else q[0] < x)]
            if len(icons) == 1:
                end = icons[0][0] + icons[0][2]
                pillz = ((end + .3 * w) / W, y1, min(end + 3.8 * w, x - .3 * w if row != "top" else 1e9) / W, y2)
            elif row == "top":
                pillz = ((x + 7.4 * w) / W, y1, (x + 10.6 * w) / W, y2)
            else:
                pillz = ((x - 5.75 * w) / W, y1, (x - 2.3 * w) / W, y2)
        who = "opponent" if row == "top" else "our"
        boxes[f"{who}_life"], boxes[f"{who}_pillz"] = life, pillz
    return boxes


class ModernReader(ClashTotals, CanvasReader):
    """CanvasReader on a canvas cut out of a video frame.

    The board scales with the window but the life/pillz HUD keeps its own
    size (CanvasReader.hud_scale). A video does not tell us the browser
    width, so `calibrate` tries a range of widths on the first round board and
    keeps the middle of the widest range where all four counters read the
    same values."""
    WIDTHS = tuple(range(1200, 1641, 20))

    def __init__(self, ocr=None, catalog=None):
        from .vision import Catalog
        super().__init__(ocr, catalog or Catalog(allow_star_fallback=True))
        self.calibrated = False
        self.frame = None          # the whole video frame (BGR), set by VodScanner
        self.frame_hud = False     # life/pillz read from the frame, not the canvas
        self.top_banner = None     # banner at the top of the frame (parts 53-56); None: not known yet
        self.bottom_round = None   # "ROUND n" box bottom left (WMDSapphire); None: not known yet
        self.bottom_boxes = None   # which BOTTOM_LAYOUTS entry fits; None: not known yet

    def day(self, image):
        """The newer client shows the game clock top right with a yellow sun
        (day) or a blue moon (night) just left of it. Read from the whole
        frame; None when there is no clock with an icon (e.g. windows that
        show "Round n/4 · mm:ss" instead)."""
        if self.frame is None:
            return super().day(image)
        cached = getattr(self, "_day_cache", None)
        if cached is not None and cached[0] is self.frame:
            return cached[1]
        value = clock_icon(self.frame, self.ocr)
        self._day_cache = (self.frame, value)
        return value

    def _top(self):
        """(banner text, seconds) for windows that show "Round n/4 · mm:ss"
        and "Opponent's turn" at the top of the frame and "Your turn" at the
        bottom (cached per frame)."""
        import cv2
        from PIL import Image
        cached = getattr(self, "_top_cache", None)
        if cached is not None and cached[0] is self.frame:
            return cached[1]
        found = ("", None)
        if self.frame is not None:
            strip = Image.fromarray(cv2.cvtColor(self.frame[:int(.08 * self.frame.shape[0])], cv2.COLOR_BGR2RGB))
            text = self.text(strip, (.35, 0, 1, 1), .7)
            shown = re.search(r"Round\s*([1-4])\s*/\s*4", text, re.I)
            clock = re.search(r"(\d\d):(\d\d)", text)
            label = "OPPONENT'S TURN" if "opponentsturn" in normalize(text) else ""
            if shown and not label:
                # "Your turn" is drawn at the bottom, beside our pillz.
                height = self.frame.shape[0]
                bottom = Image.fromarray(cv2.cvtColor(self.frame[int(.92 * height):], cv2.COLOR_BGR2RGB))
                if "yourturn" in normalize(self.text(bottom, (.1, 0, .6, 1), .7)):
                    label = "YOUR TURN"
            if shown and label:
                found = (f"ROUND {shown[1]}/4 {label}", int(clock[1]) * 60 + int(clock[2]) if clock else None)
        self._top_cache = (self.frame, found)
        return found

    # Bottom-round window (frame fractions): the round box, its clock, the
    # turn label, and the life/pillz numbers in the two bars.
    # Frame-relative boxes of the bottom-round window. "full": the game fills
    # the frame (WMDSapphire). "webcam": a narrower game window right of a
    # webcam and deck list (Mini Macho 2026), measured on 720p and 1080p.
    BOTTOM_LAYOUTS = {
        "full": {
            "round": (0, .845, .2, .91), "digits": ((.112, .862, .14, .91), (.108, .858, .145, .915)),
            "clock": (.07, .905, .14, .95), "clock_strokes": (.075, .905, .135, .95),
            "clock_digits": ((.083, .908, .1015, .946), (.1025, .908, .124, .946)),
            "turn": (.25, .9, .56, .955), "turn_top": (.53, .055, .7, .097),
            "hud": {"opponent_life": (.284, .058, .322, .096), "opponent_pillz": (.488, .058, .53, .096),
                    "our_pillz": (.497, .906, .54, .946), "our_life": (.66, .906, .697, .946)}},
        "webcam": {
            "round": (.24, .9, .345, .968), "digits": ((.31, .912, .338, .963), (.307, .908, .342, .967)),
            "clock": (.278, .963, .322, .995), "clock_strokes": (.28, .964, .32, .993),
            "clock_digits": ((.283, .966, .3, .991), (.302, .966, .319, .991)),
            "turn": (.4, .958, .52, .996), "turn_top": (.715, .003, .87, .048),
            "hud": {"opponent_life": (.482, .012, .503, .042), "opponent_pillz": (.675, .012, .7, .042),
                    "our_pillz": (.567, .962, .595, .992), "our_life": (.726, .962, .748, .992)}},
    }

    def _boxes(self):
        return self.BOTTOM_LAYOUTS[self.bottom_boxes or "full"]

    @property
    def BOTTOM_HUD(self):
        return self._boxes()["hud"]

    def _bottom(self):
        """(banner text, seconds) for windows with the round box bottom left
        (cached per frame)."""
        import cv2
        from PIL import Image
        cached = getattr(self, "_bottom_cache", None)
        if cached is not None and cached[0] is self.frame:
            return cached[1]
        found = ("", None)
        if self.frame is not None:
            image = Image.fromarray(cv2.cvtColor(self.frame, cv2.COLOR_BGR2RGB))
            if self.bottom_boxes is None:
                # The first frame showing a "ROUND" box picks the layout.
                for key, boxes in self.BOTTOM_LAYOUTS.items():
                    if re.search(r"ROUND", self.text(image, boxes["round"], .7), re.I):
                        self.bottom_boxes = key
                        break
            boxes = self._boxes()
            text = self.text(image, boxes["round"], .7)
            shown = re.search(r"ROUND\s*([1-4])(?!\d)", text, re.I)
            if re.search(r"ROUND", text, re.I) and not shown:
                # The lone yellow digit is often missed or read as a letter by
                # text OCR; the digit reader must agree on two box sizes.
                digits = set()
                for box in boxes["digits"]:
                    try:
                        digits.add(self.ocr.number(image, box, palette="yellow"))
                    except RecognitionError:
                        digits.add(None)
                value = digits.pop() if len(digits) == 1 else None
                shown = re.fullmatch(r"([1-4])", value) if value else None
            turn = normalize(self.text(image, boxes["turn"], .7))
            label = ("OPPONENT'S TURN" if "opponentsturn" in turn else "YOUR TURN" if "yourturn" in turn else "")
            if shown and not label and "opponentsturn" in normalize(self.text(image, boxes["turn_top"], .7)):
                # Each label sits beside its own player's bar: the
                # opponent's is at the top.
                label = "OPPONENT'S TURN"
            if shown and label:
                clock = parse_timer(self.precise_text(image, boxes["clock"], .7))
                if clock is None:
                    clock = self._bottom_clock(image)
                found = (f"ROUND {shown[1]}/4 {label}", clock)
        self._bottom_cache = (self.frame, found)
        return found

    @property
    def CARD_ROWS(self):
        # Bottom-round window: the opponent's stars and stats sit about 1% of
        # the height lower than in the reference layout.
        if self.bottom_round:
            return ((.54, .65, .80, .785), (.09, .20, .358, .347))
        return CanvasReader.CARD_ROWS

    def opponent_lead(self, image, hands, used, raised_titles):
        """Bottom-round window: a revealed lead has no white disc; it is
        drawn enlarged with its title raised (centre about .113 of the
        height, resting titles about .129). Its own name must be read there."""
        if not self.bottom_round:
            return super().opponent_lead(image, hands, used, raised_titles)
        import difflib
        lifted = []
        for i, x in enumerate(self.CENTERS):
            if i in used[1]:
                continue
            name = normalize(hands[1][i].name)
            for text, _, _, cy in self.ocr.locate(image, (x - .08, .07, x + .1, .16), .7):
                if cy < .121 and difflib.SequenceMatcher(None, normalize(text), name).ratio() >= .8:
                    lifted.append(i)
                    break
        return lifted

    def card_name(self, image, x, y, side, minimum=.8):
        name = super().card_name(image, x, y, side, minimum)
        star_catalog = getattr(self.catalog, "star_catalog", None)
        if self.bottom_round and (not name.strip() or (star_catalog is not None
                                                       and star_catalog.resolve(name) is None)):
            # Bottom-round window: the tall title box (clan icon, art) can hide
            # a white title on a purple Ld band from the detector; read the
            # band alone.
            for dy in (0, .004, -.004, .008, -.008):
                band = self.title(image, (x - .03, y - .012 + dy, x + .07, y + .03 + dy), minimum)
                if band.strip() and (star_catalog is None or star_catalog.resolve(band) is not None):
                    return band
        return name

    def _bottom_clock(self, image):
        """Seconds on the bottom-round clock, else None. Text OCR misreads
        this small yellow digital font ("01:49" -> "6h-10"), so try the
        yellow strokes alone, black on white and enlarged, then the digit
        reader on minutes and seconds. A digit may still be off (4 -> 1);
        VOD reading only needs to know that a turn clock is showing."""
        import numpy as np
        from PIL import Image, ImageOps
        W, H = image.size
        x0, y0, x1, y1 = self._boxes()["clock_strokes"]
        pixels = np.asarray(image.crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H)))).astype(int)
        yellow = (pixels[..., 0] > 150) & (pixels[..., 1] > 110) & (pixels[..., 2] < 120)
        strokes = Image.fromarray(np.where(yellow, 0, 255).astype("uint8")).convert("RGB")
        strokes = ImageOps.expand(strokes.resize((strokes.width * 3, strokes.height * 3), Image.LANCZOS), 20, fill="white")
        text = "".join(t for t, _, _ in self.ocr.tokens(strokes, (0, 0, 1, 1), .5))
        clock = parse_timer(re.sub(r"[.,;]", ":", text).replace("O", "0"))
        if clock is not None:
            return clock
        try:
            minutes, secs = (self.ocr.number(image, box, palette="yellow")
                             for box in self._boxes()["clock_digits"])
            return parse_timer(f"{minutes}:{secs}")
        except RecognitionError:
            return None

    def _frame_resources(self):
        """Life/pillz read off the whole frame (see frame_hud_boxes): the
        digit reader, steady when nudged, and the text vote where it has a
        majority."""
        import cv2
        from PIL import Image
        if self.frame is None:
            raise RecognitionError("No frame for the HUD")
        bar = bool(self.top_banner)
        boxes = dict(self.BOTTOM_HUD) if self.bottom_round else frame_hud_boxes(self.frame, bar=bar)
        if boxes is None:
            raise RecognitionError("HUD icons not found")
        image = Image.fromarray(cv2.cvtColor(self.frame, cv2.COLOR_BGR2RGB))
        values = {}
        for name, box in boxes.items():
            if bar and name.endswith("pillz"):
                values[name] = self._agreeing_yellow(image, box)
                continue
            values[name] = self._agreeing_number(image, box)
            plain = _without_heart(image, box) if self.bottom_round and name.endswith("life") else image
            voted, _ = _vote_number(self, plain, box)
            if voted is not None and voted != values[name]:
                raise RecognitionError(f"{name}: digit read {values[name]} but text read {voted}")
        if any(not 0 <= v <= 50 for v in values.values()):
            raise RecognitionError(f"Implausible life/pillz: {values}")
        return values

    def _agreeing_yellow(self, image, box):
        """Yellow digits (pillz in the bar layout), steady when nudged.

        These digits are about 12 px tall and rarely score .95, so a
        unanimous set of at least six reads (one of them .85+) also counts."""
        step = 1.5 / image.size[0]
        values = []
        for nudge in (0, -step, step):
            try:
                text = self.ocr.number(image, (box[0] + nudge, box[1], box[2] + nudge, box[3]), palette="yellow")
            except RecognitionError:
                text = ""
            if not text:
                reads = getattr(self.ocr, "last_number_evidence", None) or []
                if (len(reads) >= 6 and len({t for t, _ in reads}) == 1
                        and max(score for _, score in reads) >= .85):
                    text = reads[0][0]
            values.append(int(text) if re.fullmatch(r"\d{1,2}", text) else None)
        if values[0] is None or values.count(values[0]) < 2:
            raise RecognitionError(f"Pillz unreadable: {values!r}")
        return values[0]

    def _resource_boxes(self):
        return [(name, self.hud_box(box, ax, ay)) for name, box, ax, ay in self.RESOURCE_BOXES]

    def read_resources(self, image):
        """The live digit reader (it handles single digits), cross-checked by
        the text vote wherever the vote reaches a majority."""
        if self.frame_hud:
            return self._frame_resources()
        values = super().read_resources(image)
        for name, box in self._resource_boxes():
            voted, _ = _vote_number(self, image, box)
            if voted is not None and voted != values.get(name):
                raise RecognitionError(f"{name}: digit read {values.get(name)} but text read {voted}")
        return values

    def calibrate(self, image):
        self.frame_hud = False
        if self.top_banner or self.bottom_round:
            # This window keeps the HUD at the frame's edges.
            self._frame_resources()
            self.frame_hud = True
            self.calibrated = True
            return getattr(self, "hud_scale", 1.0)
        reads = []
        for width in self.WIDTHS:
            self.set_canvas_css_width(width)
            try:
                reads.append((width, tuple(sorted(_vote_numbers(self, image, self._resource_boxes()).items()))))
            except RecognitionError:
                reads.append((width, None))
        best = None
        i = 0
        while i < len(reads):
            j = i
            while reads[i][1] is not None and j + 1 < len(reads) and reads[j + 1][1] == reads[i][1]:
                j += 1
            if reads[i][1] is not None and (best is None or j - i > best[1] - best[0]):
                best = (i, j)
            i = j + 1
        # One width alone may be a lucky crop; a real fit holds over a range.
        if best is None or best[1] == best[0]:
            self.set_canvas_css_width(REF_W)
            # A window taller than the board puts the HUD at the frame's
            # edges, outside the canvas.
            try:
                self._frame_resources()
            except RecognitionError:
                raise RecognitionError("HUD scale: no stable life/pillz read") from None
            self.frame_hud = True
            self.calibrated = True
            return self.hud_scale
        self.set_canvas_css_width(reads[(best[0] + best[1]) // 2][0])
        self.calibrated = True
        return self.hud_scale

    def turn_seconds(self, image):
        if self.top_banner:
            return self._top()[1]
        if self.bottom_round:
            return self._bottom()[1]
        # The banner stays centred on the window while the board can sit off
        # centre (part 61), so take the clock from the wide banner read.
        clock = re.search(r"\d\d:\d\d", self.banner(image))
        if clock and parse_timer(clock[0]) is not None:
            return parse_timer(clock[0])
        # The clock is part of the banner, which the canvas fit already
        # scales; never let it reset the calibrated HUD scale.
        return parse_timer(self.precise_text(image, (.62, .46, .74, .55), .8))

    def banner(self, image):
        # "OPPONENT'S TURN" is longer than "YOUR TURN" and pushes "ROUND"
        # past the live reader's box; read a wider strip (cached per image).
        cached = getattr(self, "_banner_cache", None)
        if cached is not None and cached[0] is image:
            return cached[1]
        if self.top_banner:
            text = self._top()[0]
        elif self.bottom_round:
            text = self._bottom()[0]
        else:
            text = self.text(image, (.20, .46, .80, .55), .8)
            # Only the full "ROUND n/4" banner: the top-banner window also
            # flashes a bare "ROUND 2" splash mid-screen between rounds.
            if re.search(r"ROUND\s*\d\s*/\s*4", text, re.I):
                self.top_banner = False
            elif self.top_banner is None and self._top()[0]:
                self.top_banner = True
                text = self._top()[0]
            elif self.bottom_round is None and self._bottom()[0]:
                self.bottom_round = True
                text = self._bottom()[0]
        self._banner_cache = (image, text)
        return text

    def board(self, image, previous=None, submitted=None, allow_mid_match=False):
        banner = self.banner(image)
        if "opponentsturn" in normalize(banner):
            # Same rule as WorldReader._awaiting_board: only right after an
            # accepted previous round, and CanvasReader.board then requires
            # the opponent to hold the initiative.
            shown = re.search(r"ROUND\s*(\d)", banner, re.I)
            if (not self.calibrated or not allow_mid_match or previous is None or not shown
                    or int(shown[1]) != previous.round + 1):
                return None
            self._last_banner = (id(image), f"ROUND {shown[1]}/4 YOUR TURN")
            if previous.leader == 1:
                return self._after_our_lead(image, previous, submitted)
            self._opponent_to_lead = True
            try:
                return super().board(image, previous, submitted, allow_mid_match)
            finally:
                self._opponent_to_lead = False
        if not self.calibrated:
            if "yourturn" not in normalize(banner):
                return None
            self.calibrate(image)
        if self.bottom_round and allow_mid_match and getattr(self, "hud_confirmed", None):
            return self._before_our_bet(image, previous, submitted)
        return super().board(image, previous, submitted, allow_mid_match)

    def _before_our_bet(self, image, previous, submitted):
        """Bottom-round window: our bet leaves the HUD while "YOUR TURN" is
        still up. When the HUD read twice earlier in this round showed the
        same lives and opponent pillz but more of ours, those are our pillz
        before the bet (they only go down by betting within a round). More
        than one such value: unknown, no board."""
        values = self.read_resources(image)
        before = {reading[1][0] for reading in self.hud_confirmed
                  if reading[0] == (values["our_life"], values["opponent_life"])
                  and reading[1][1] == values["opponent_pillz"] and reading[1][0] > values["our_pillz"]}
        if not before:
            return super().board(image, previous, submitted, True)
        if len(before) > 1:
            return None
        bid_free = dict(values, our_pillz=before.pop())
        self.read_resources = lambda image: dict(bid_free)
        try:
            return super().board(image, previous, submitted, True)
        finally:
            del self.read_resources

    def _after_our_lead(self, image, previous, submitted):
        """The board of a round we lead, read only once our bid is placed
        ("OPPONENT'S TURN", our card raised): the streamer often plays within
        a second, before any YOUR TURN frame. Our pillz on it are already
        net of the bid; the HUD read twice during the deal, with the same
        lives and opponent pillz, gives them before it. The engine still has
        to reproduce the previous round from this board."""
        values = self.read_resources(image)
        before = [reading[1][0] for reading in getattr(self, "hud_confirmed", ())
                  if reading[0] == (values["our_life"], values["opponent_life"])
                  and reading[1][1] == values["opponent_pillz"] and reading[1][0] > values["our_pillz"]]
        if not before:
            # Only the pillz after the bid were read: a bid of 0 and a missed
            # deal look the same, so nothing is assumed.
            return None
        bid_free = dict(values, our_pillz=max(before))
        self.read_resources = lambda image: dict(bid_free)
        try:
            return super().board(image, previous, submitted, True)
        finally:
            del self.read_resources

    def stake_open(self, image):
        return super().stake_open(image)

    def result(self, image):
        """'victory' / 'defeat' / 'draw' as the match-end title, else None.

        Read off the whole frame (the title can sit above the fitted
        board). Only a large word on its own counts: card abilities such as
        "Defeat: +2 Life" are on screen all match long, in small print."""
        if self.frame is None:
            words = [(normalize(t), 1.0, 0.0) for t, _, _ in self.ocr.tokens(image, (0, 0, 1, 1), .7)]
        else:
            height = self.frame.shape[0]
            words = [(normalize(text), (max(p[1] for p in points) - min(p[1] for p in points)) / height,
                      min(p[1] for p in points) / height)
                     for points, text, score in _full_ocr(self.ocr, self.frame) if float(score) >= .7]
        for word, size, top in words:
            # The title is at the top; a tied clash stamps a big "ÉGALITÉ"
            # on the round's card mid-screen (French stream at 3268 s).
            if word in ("victory", "defeat", "draw") and size >= .06 and top < .2:
                return word
        return None


class WorldLayout:
    """Older web client: bordered panel, warped onto the reference canvas.
    full_screen: the client fills the frame (no border to find)."""
    name = "world"

    def __init__(self, full_screen=False):
        self.full_screen = full_screen

    def locate(self, frame):
        return full_screen_panel(frame) if self.full_screen else find_panel(frame)

    def crop(self, frame, geometry):
        return crop_board(frame, geometry)


class ModernLayout:
    """Newer client: canvas fitted from the round banner."""
    name = "modern"

    def __init__(self, ocr):
        self.ocr = ocr

    def locate(self, frame):
        return locate_canvas(frame, self.ocr)

    def crop(self, frame, geometry):
        return crop_canvas(frame, geometry)


def _moved(old, new) -> bool:
    if old is None or new is None:
        return True
    return any(abs(a - b) > tolerance for a, b, tolerance in
               zip(old, new, (6, 6, .02) if len(old) == 3 else (4, 4, 4, 4)))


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
    rebuild_final: bool = True        # _final_round, from the clash screen's attack totals
    keep_candidate: float = 4.0       # a failed read in between does not drop a reading this young
    end_lives_wait: float = 3.0       # seconds to keep trying the result screen's lives
    layout: object = None             # WorldLayout (default) or ModernLayout
    panel: object = None              # geometry from detect_client, if known

    def __post_init__(self):
        if self.layout is None:
            self.layout = WorldLayout()
        self.misses = 0
        self.state = None
        self.candidate = None
        self.pending = None        # (result, deadline) while the end lives are unread
        self._lives_prev = None    # last result-screen lives read (bottom-round: must repeat)
        self.match_id = uuid.uuid4().hex
        self.finished = False
        self.rounds = 0
        self.dense = False
        self._result_checked = float("-inf")
        self._hud_checked = float("-inf")
        self._hud_seen = None      # last life/pillz read during the current round
        self.post_bid = None       # the same read twice in a row: pillz after the bids
        self._round_reads()

    def _round_reads(self) -> None:
        """Forget what was read between the boards of the previous round."""
        self.post_bid = self._hud_seen = None
        self.hud_confirmed = []            # every HUD reading read twice in a row, in order
        self.seen_once = None              # see _keep_next
        self.lives = set()                 # life pairs read twice in a row on the HUD
        self.attack = [None, None]         # clash-screen totals read twice in a row
        self._read_at = {}                 # when each of those was last read
        self._attack_seen = (None, None)
        self._attack_seen_at = float("-inf")
        self._attack_checked = float("-inf")
        self.used_pillz = [None, None]     # bottom-round clash: pillz used (bid + 1), highest read

    def _note_hud(self, image, t) -> None:
        """Between the boards, the HUD shows pillz already moved into the bids.
        Kept for the match's last round, which no board follows."""
        # A new reading waits for a second one; read it again soon, as the
        # last board may leave for the result screen within two seconds.
        unconfirmed = self._hud_seen is not None and self._hud_seen != self.post_bid
        if t - self._hud_checked < (.5 if self._last_round() or unconfirmed else 1.5):
            return
        self._hud_checked = t
        read = getattr(self.reader, "read_resources", None)
        if read is None:
            return
        try:
            values = read(image)
        except RecognitionError:
            return
        before = self.state.players
        reading = ((values["our_life"], values["opponent_life"]), (values["our_pillz"], values["opponent_pillz"]))
        if not all(0 <= reading[0][i] <= before[i].life and 0 <= reading[1][i] <= before[i].pillz for i in range(2)):
            return
        if reading == self._hud_seen:
            self.post_bid = reading
            self.hud_confirmed.append(reading)
            self.lives.add(reading[0])
            self._read_at[("lives", reading[0])] = t
        self._hud_seen = reading

    def _last_round(self) -> bool:
        return self.state is not None and all(len(p.hand) - len(p.used) == 1 for p in self.state.players)

    def _note_attack(self, t) -> None:
        """The clash screen (any round: the match may end on a knock-out):
        keep each side's attack total once it reads the same twice in a row
        (it counts up while the modifiers apply, so a later steady value
        replaces an earlier one)."""
        read = getattr(self.reader, "attacks", None)
        if read is None or self.state is None or t - self._attack_checked < .4:
            return
        self._attack_checked = t
        values = tuple(read() or (None, None))
        for side in range(2):
            if values[side] is not None and values[side] == self._attack_seen[side]:
                self.attack[side] = values[side]
                self._read_at[("attack", side)] = t
        if values == (None, None):
            # The clash screen closed. Its totals only count up, and the
            # final one can show for a single read (French stream: 42 held,
            # then 56 for half a second): a higher last read is the total.
            for side in range(2):
                last = self._attack_seen[side]
                if last is not None and self.attack[side] is not None and last > self.attack[side]:
                    self.attack[side] = last
                    self._read_at[("attack", side)] = self._attack_seen_at
        self._attack_seen, self._attack_seen_at = values, t
        used = getattr(self.reader, "last_pillz", None) or (None, None)
        for side in range(2):
            # Counts up with the total, and ours (top right) often shows for
            # one read only: the highest read stands. The rebuild still needs
            # the engine to reproduce the lives read after the round.
            if used[side] is not None and (self.used_pillz[side] is None or used[side] > self.used_pillz[side]):
                self.used_pillz[side] = used[side]
                self._read_at[("pillz", side)] = t

    @staticmethod
    def _outcome(result, after) -> bool:
        """The match ends after this round with the result shown: the side
        with more life wins, equal lives are a draw (or Solomon's win)."""
        from .engine import final_value
        return after.terminal and final_value(after) == {"victory": 1, "draw": .5, "defeat": 0}[result]

    def _final_round(self, result: str, end=None) -> None:
        """Record the match's last round from the board before it, the attack
        totals on its clash screen and the life the HUD showed after it: only
        if exactly one choice of cards and bids reproduces all of them, and
        the result, in the engine.

        Before round 4 the match can only have ended on a knock-out: every
        unused card is tried, both totals must be read, and the HUD must have
        shown the board's own lives during the round (a missed board would
        leave a stale state, whose lives the HUD no longer shows).

        end: (ours, theirs) life on the result screen, when read. The round
        must then end on exactly those lives, and may end without a knock-out
        (a forfeit after the clash); lives unchanged since the board mean no
        round was played (a forfeit before it).

        (An earlier version used the HUD pillz after the bids, which can be
        read before the bids are placed; the attack totals cannot.)"""
        from .engine import Move
        state = self.state
        if not self.rebuild_final or state is None or result not in ("victory", "defeat", "draw"):
            return
        last = self._last_round()
        board_lives = tuple(p.life for p in state.players)
        used = getattr(self, "used_pillz", [None, None])
        # Bottom-round window: both bids read from the clash screen, and the
        # result screen's lives, stand in for the big totals (which the
        # count-up and the "+n" bonus overlay hide from OCR).
        by_pillz = None not in used
        if (self.attack[0] is None and not by_pillz) or (end is None and not self.lives) or end == board_lives:
            return
        if not last and ((self.attack[1] is None and end is None) or board_lives not in self.lives):
            return
        options = []
        for p in state.players:
            options.append([Move(card, bid, fury) for card in range(len(p.hand)) if card not in p.used
                            for fury in (False, True) for bid in range(p.pillz - 3 * fury + 1)])
        fits = []
        if None not in self.attack or not by_pillz:
            fits = self._final_fits(state, options, result, end, None)
        if not fits and by_pillz:
            fits = self._final_fits(state, options, result, end, used)
        # Cards and bids must be unique; Fury may stay unknown on a side where
        # it changes nothing that was read (the loser's, on a knock-out).
        if len({(o.card, o.pillz, t.card, t.pillz) for o, t, _ in fits}) != 1:
            return
        lives = {tuple(p.life for p in a.players) for _, _, a in fits}
        if len(lives) != 1:
            return
        fury = tuple(fits[0][i].fury if all(f[i].fury == fits[0][i].fury for f in fits) else None
                     for i in range(2))
        ours, theirs, after = next(f for f in fits if all(fury[i] is None or f[i].fury == fury[i] for i in range(2)))
        bids = [[None] * len(state.players[i].hand) for i in range(2)]
        bids[0][ours.card], bids[1][theirs.card] = ours.pillz, theirs.pillz
        if self.recorder.round(self.match_id, self.mode, state, after, bids, final=True,
                               fury_known=fury) is not None:
            self.rounds += 1

    def _final_fits(self, state, options, result, end, used) -> list:
        """(ours, theirs, state after) for every choice that reproduces what
        was read: the pillz `used` when given, else the attack totals.

        Both count up on screen, and the "+n" splash can hide the last step
        ("x7" last read "x4"), so each is always at least a minimum, as is
        the fall in pillz on the HUD. Without that a cut-off count gave the
        loser a bid too low, which the lives cannot contradict."""
        from .engine import resolve
        fits = []
        at_least = [n or 1 for n in getattr(self, "used_pillz", (None, None))]
        spent = [max([0] + [p.pillz - pillz[i] for _, pillz in self.hud_confirmed])
                 for i, p in enumerate(state.players)]
        for ours in options[0]:
            for theirs in options[1]:
                if any(m.pillz + 1 < at_least[i] or m.pillz + 3 * m.fury < spent[i]
                       for i, m in enumerate((ours, theirs))):
                    continue
                detail = {}
                try:
                    after = resolve(state, ours, theirs, detail)
                except ValueError:
                    continue
                if used is not None:
                    if (ours.pillz, theirs.pillz) != (used[0] - 1, used[1] - 1):
                        continue
                    if any(self.attack[i] is not None and detail["attack"][i] < self.attack[i] for i in range(2)):
                        continue
                elif any(self.attack[i] is not None and detail["attack"][i] != self.attack[i] for i in range(2)):
                    continue
                us, them = after.players[0].life, after.players[1].life
                if end is not None:
                    if (us, them) != tuple(end):
                        continue
                    if (after.terminal or result == "draw") and not self._outcome(result, after):
                        continue
                    fits.append((ours, theirs, after))
                    continue
                if not self._outcome(result, after):
                    continue
                winner = 0 if us > them else 1
                # On a knock-out the HUD never shows the 0: the result screen
                # comes first (part 55): the loser's life still reads as before
                # the clash, and the winner's must match.
                loser = 1 - winner
                knocked_out = min(us, them) == 0 and any(
                    l[winner] == (us, them)[winner] and l[loser] == state.players[loser].life for l in self.lives)
                if (us, them) not in self.lives and not knocked_out:
                    continue
                fits.append((ours, theirs, after))
        return fits

    def _last_candidate(self) -> None:
        """The match ended: a next-round board read twice but too quickly to
        be accepted (the last round is often played within a second) still
        counts, since no later frame can contradict it."""
        c = self.candidate
        if c is None or c[0][0].round != self.state.round + 1:
            c = self.seen_once
        self.candidate = self.seen_once = None
        if c is None:
            return
        # Read only once (the last board is up for a few seconds with a
        # half-drawn or covered banner): kept only if the engine reproduces
        # every life and pillz on it, and marked.
        single = c[2] < 2
        state, _, spent = c[0]
        if state.round != self.state.round + 1:
            return
        entry = self.recorder.round(self.match_id, self.mode, self.state, state, spent,
                                    single_read=single,
                                    pillz_seen=self._pillz_seen())
        if entry is not None:
            self.rounds += 1
            state = self._corrected(state, entry)
        elif single:
            return              # unconfirmed: the last round is not rebuilt from it
        # The board was up before its round's clash: what was read since it
        # was first seen belongs to that round, the match's last.
        since = c[1]
        lives = {l for l in self.lives if self._read_at.get(("lives", l), since) >= since}
        attack = [a if self._read_at.get(("attack", i), since) >= since else None
                  for i, a in enumerate(self.attack)]
        used = [u if self._read_at.get(("pillz", i), float("-inf")) >= since else None
                for i, u in enumerate(self.used_pillz)]
        read_at = self._read_at
        self._round_reads()
        self.lives, self.attack, self._read_at = lives, attack, read_at
        self.used_pillz = used
        self.state = state

    def _skipped_once(self, board) -> bool:
        """The board two rounds on is accepted, and the one between was read
        once: record that round from the single read if the engine reproduces
        it (marked single_read), then go on from it."""
        once = self.seen_once
        if once is None or once[0][0].round != self.state.round + 1:
            return False
        state, _, spent = once[0]
        entry = self.recorder.round(self.match_id, self.mode, self.state, state, spent,
                                    single_read=once[2] < 2)
        if entry is None:
            return False
        self.rounds += 1
        self._round_reads()
        self.state = state
        return True

    def _fill_gap(self, board) -> None:
        """One board was missed: rebuild the two rounds between the last
        accepted board and this one. Each side used two cards; the played-card
        overlays give each card's bid. Every order of those cards and every
        Fury choice is run through the engine, and the rounds are written
        only if exactly one reproduces this board's life, pillz and winners."""
        from itertools import permutations
        from .engine import Move, resolve
        before, after, spent = self.state, board.state, board.spent
        new = [sorted(set(after.players[i].used) - set(before.players[i].used)) for i in range(2)]
        if any(len(n) != 2 for n in new):
            return
        totals = [before.players[i].pillz - after.players[i].pillz for i in range(2)]

        def moves(side, order):
            # Bids as shown; one unreadable bid follows from the pillz spent.
            bids = [spent[side][c] for c in order]
            if bids.count(None) == 2:
                return []
            out = []
            for fury in ((False, False), (True, False), (False, True), (True, True)):
                b = list(bids)
                if None in b:
                    known = b[1 - b.index(None)] + 3 * fury[1 - b.index(None)]
                    rest = totals[side] - known - 3 * fury[b.index(None)]
                    if rest < 0:
                        continue
                    b[b.index(None)] = rest
                if any(f and v < 0 for f, v in zip(fury, b)):
                    continue
                out.append(tuple(Move(c, v, f) for c, v, f in zip(order, b, fury)))
            return out

        fits = []
        for ours_order in permutations(new[0]):
            for theirs_order in permutations(new[1]):
                for ours in moves(0, ours_order):
                    for theirs in moves(1, theirs_order):
                        try:
                            mid = resolve(before, ours[0], theirs[0])
                            if mid.terminal:
                                continue
                            end = resolve(mid, ours[1], theirs[1])
                        except ValueError:
                            continue
                        if all(end.players[i].life == after.players[i].life
                               and end.players[i].pillz == after.players[i].pillz
                               for i in range(2)):
                            fits.append((ours, theirs, mid, end))
        if len({(o, th) for o, th, _, _ in fits}) != 1:
            return
        # A board read across a gap carries no winner; the engine's does.
        ours, theirs, mid, end = fits[0]
        for a, b, o, th in ((before, mid, ours[0], theirs[0]), (mid, end, ours[1], theirs[1])):
            bids = [[None] * len(a.players[i].hand) for i in range(2)]
            bids[0][o.card], bids[1][th.card] = o.pillz, th.pillz
            if self.recorder.round(self.match_id, self.mode, a, b, bids, filled=True) is not None:
                self.rounds += 1

    def _pillz_seen(self):
        """Our pillz as read twice since the last board, in the window where
        our next bet can leave the counter before the board is read."""
        if not getattr(self.reader, "bottom_round", False):
            return None
        return {pillz[0] for _, pillz in self.hud_confirmed}

    @staticmethod
    def _corrected(state, entry):
        """The accepted board with the recorder's correction to it, if any:
        the next round starts from the corrected number too."""
        note = entry.get("corrected")
        match = re.fullmatch(r"after\[([01])\]\.(life|pillz)", note["field"]) if note else None
        if match is None:
            return state
        players = list(state.players)
        players[int(match[1])] = replace(players[int(match[1])], **{match[2]: note["used"]})
        return replace(state, players=tuple(players))

    def _want_dense(self, image) -> bool:
        """Sample faster while a round board is up but not yet accepted: the
        streamer often opens the bet panel within a second."""
        banner = self.reader.banner(image)
        if self.state is None and "opponentsturn" in normalize(banner):
            return False        # a match is only ever picked up on our turn
        match = re.search(r"ROUND\s*(\d)", banner, re.I)
        return bool(match) and (self.state is None or int(match[1]) != self.state.round)

    def _keep_next(self, board) -> None:
        """Keep the latest reading of the next round's board until the match
        ends: a reading too young to accept expires after keep_candidate."""
        if self.state is not None and board.state.round == self.state.round + 1:
            self.seen_once = self.candidate

    def _new_match(self):
        self.pending = None
        self._round_reads()
        self.state = None
        self.candidate = self.seen_once = None
        self.reader.initial_hand = None
        self.match_id = uuid.uuid4().hex
        self.finished = False

    def _end_lives(self):
        read = getattr(self.reader, "result_lives", None)
        if read is None:
            return None
        lives = read()
        if not getattr(self.reader, "bottom_round", False):
            return lives
        # Bottom-round window: the player rows slide in, and a half-shown
        # "10" read "4" (Komboka 544.5 s: (0, 4) for (0, 10)). Two equal
        # reads in a row.
        previous, self._lives_prev = self._lives_prev, lives
        return lives if lives is not None and lives == previous else None

    def _close(self, result, lives) -> None:
        """Record the match's last round (if it can be rebuilt) and its result."""
        self._final_round(result, lives)
        self.recorder.finish(self.match_id, self.mode, result)
        self.finished = True
        self.state = None
        self.reader.initial_hand = None

    def frame(self, frame, t: float) -> None:
        if self.panel is None or self.misses >= self.redetect_after:
            panel = self.layout.locate(frame)
            self.misses = 0
            if panel is None:
                return
            if _moved(self.panel, panel) and hasattr(self.reader, "calibrated"):
                self.reader.calibrated = False
            self.panel = panel
        image = self.layout.crop(frame, self.panel)
        if hasattr(self.reader, "frame"):
            self.reader.frame = frame
        self.recorder.t = t
        if self.pending is not None:
            result, deadline = self.pending
            lives = self._end_lives()
            if lives is None and t < deadline:
                return
            self.pending = None
            self._close(result, lives)
            return
        if self.state is not None and not self.finished:
            shown = re.search(r"ROUND\s*(\d)", self.reader.banner(image), re.I)
            if shown and int(shown[1]) == self.state.round:
                # This round is already accepted (and frozen): betting frames
                # carry nothing new, so skip the expensive board read.
                self.misses = 0
                self.dense = False
                return
        try:
            self.reader.hud_confirmed = self.hud_confirmed
            board = self.reader.board(image, self.state, None, allow_mid_match=True)
        except RecognitionError:
            board = None
        if board is None:
            # One glitched frame (a moving overlay, a half-drawn digit) should
            # not throw away a good reading: the streamer may play within a
            # second, leaving no time for two fresh reads.
            if self.candidate is not None and t - self.candidate[1] > self.keep_candidate:
                self.candidate = None
            self.misses += 1
            self.dense = self._want_dense(image)
            if self.state is not None and not self.finished:
                banner = self.reader.banner(image)
                # Bottom-round window: a card-back swung over a card (the
                # streamer hovering) spoils the board while the HUD still
                # shows our pillz before the bet; keep those readings.
                if not banner or (getattr(self.reader, "bottom_round", False) and "yourturn" in normalize(banner)):
                    self._note_hud(image, t)
                # The clash screen shows "VS", "PERFECT", "KILLSHOT"... where
                # the banner is read: only a round banner rules it out.
                if not re.search(r"ROUND|TURN", banner, re.I):
                    self._note_attack(t)
            # The result screen stays up for seconds: check it every 2 s. Its
            # level line or queue timer can show where the banner is read
            # (French stream): only a round banner rules it out.
            if (not self.dense and not re.search(r"ROUND|TURN", self.reader.banner(image), re.I)
                    and t - self._result_checked >= 2.0):
                self._result_checked = t
                result = self.reader.result(image)
                if result is not None:
                    self.misses = 0
                    if self.state is not None and not self.finished:
                        self._last_candidate()
                        self._lives_prev = None
                        lives = self._end_lives()
                        if lives is None and hasattr(self.reader, "result_lives"):
                            # The player rows slide in: try the next frames.
                            self.pending = (result, t + self.end_lives_wait)
                            return
                        self._close(result, lives)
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
            previous = self.candidate
            # Bottom-round window: the bet leaves our pillz while "YOUR TURN"
            # is still up (Komboka 527.5 s), so a board read once before it
            # is often all there is; taking the later reading made a 3-pillz
            # bet look like an earlier Fury.
            reads = 1 if getattr(self.reader, "bottom_round", False) else 2
            if previous is not None and previous[2] >= reads and _bid_moved(previous[0][0], board.state):
                # Read twice, then the same board with pillz already moved
                # into the bet (the last round is often bid at once): the
                # later read confirms everything else, so the first reading
                # stands.
                state, observed, spent = previous[0]
                board = _Accepted(state, observed, spent)
            else:
                self.candidate = (fingerprint, t, 1)
                self._keep_next(board)
                self.dense = True
                return
        else:
            count = self.candidate[2] + 1
            if t - self.candidate[1] < self.min_gap and count < 3:
                # Frames this close can share one animation glitch; three
                # identical reads are enough on their own.
                self.candidate = (fingerprint, self.candidate[1], count)
                self._keep_next(board)
                return
        self.candidate = None
        corrected = board.state
        if self.state is not None and board.state.round == self.state.round + 2:
            if not self._skipped_once(board):
                self._fill_gap(board)
        if self.state is not None and board.state.round == self.state.round + 1:
            entry = self.recorder.round(self.match_id, self.mode, self.state, board.state, board.spent,
                                        pillz_seen=self._pillz_seen())
            if entry is not None:
                self.rounds += 1
                corrected = self._corrected(board.state, entry)
                if self.debug_dir is not None:
                    self.debug_dir.mkdir(parents=True, exist_ok=True)
                    stem = Path(self.recorder.source).stem
                    if len(stem) > 60:
                        # Keep both ends: stream names often differ only in "part NN".
                        stem = stem[:25] + "~" + stem[-30:]
                    image.save(self.debug_dir / f"{stem}_{t:07.1f}_r{entry['round']}.png")
        if self.state is None or board.state.round >= self.state.round:
            if self.state is None or board.state.round > self.state.round:
                self._round_reads()
            self.state = corrected
        self.dense = False


@dataclass(frozen=True)
class _Accepted:
    """An earlier reading accepted in place of the current frame's board."""
    state: object
    observed_card: object
    spent: object


def _bid_moved(old, new) -> bool:
    """`new` is `old` with some pillz moved into the bet and nothing else changed."""
    if old.round != new.round or old.leader != new.leader:
        return False
    lower = False
    for a, b in zip(old.players, new.players):
        if b.pillz > a.pillz or replace(b, pillz=a.pillz) != a:
            return False
        lower |= b.pillz < a.pillz
    return lower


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


def detect_client(path, ocr, start=0.0, every=20.0, probes=45):
    """('world' | 'modern', geometry) from the first probe frame that shows a
    round banner, or (None, None). Probes every `every` seconds from start."""
    import cv2
    world = WorldReader(ocr)
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise OSError(f"Cannot open video: {path}")
    try:
        for i in range(probes):
            cap.set(cv2.CAP_PROP_POS_MSEC, (start + i * every) * 1000)
            ok, frame = cap.read()
            if not ok:
                break
            panel = find_panel(frame)
            if panel is not None and re.search(r"ROUND\s*\d", world.banner(crop_board(frame, panel)), re.I):
                return "world", panel
            full = full_screen_panel(frame)
            if re.search(r"ROUND\s*\d", world.banner(crop_board(frame, full)), re.I):
                return "world", full
            geometry = locate_canvas(frame, ocr)
            if geometry is not None:
                return "modern", geometry
    finally:
        cap.release()
    return None, None


def scan(path, out="local/matches.jsonl", fps=2.0, debug_dir=None, mode="vod",
         start=0.0, end=None, reader=None, progress=None, client="auto") -> list[dict]:
    """Read one video; append its rows to `out` and return them.

    client: "world" (older web client), "modern" (newer client) or "auto"."""
    from .recorder import MatchRecorder
    from .vision import LocalOCR
    path = Path(path)
    ocr = reader.ocr if reader is not None else LocalOCR()
    geometry = None
    if client == "auto":
        client, geometry = detect_client(path, ocr, start)
        if client is None:
            raise RecognitionError(f"No round banner found in {path.name}: not a match video?")
    if client == "world":
        full = geometry is not None and (geometry[0] < 0 or geometry[1] < 0)
        layout, reader = WorldLayout(full_screen=full), reader or WorldReader(ocr)
    elif client == "modern":
        layout, reader = ModernLayout(ocr), reader or ModernReader(ocr)
    else:
        raise ValueError(f"Unknown client {client!r}")
    recorder = TaggedRecorder(MatchRecorder(out), path.name)
    scanner = VodScanner(reader, recorder, mode, Path(debug_dir) if debug_dir else None,
                         layout=layout, panel=geometry)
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


class _Busy(Exception):
    """A new frame is waiting: stop reading ahead."""


class _LookAhead(CanvasReader):
    """Reads a frame as if it were the first board. Its answers are not used."""

    GREY_PLAYED = True
    shown = "ROUND 1/4 YOUR TURN"

    def __init__(self, ocr, catalog, busy):
        ocr = copy.copy(ocr)            # the same models and memory
        for name in ("detect", "number"):
            if hasattr(ocr, name):
                setattr(ocr, name, self._unless(busy, getattr(ocr, name)))
        super().__init__(ocr, catalog)

    @staticmethod
    def _unless(busy, read):
        def checked(*args, **kwargs):
            if busy():
                raise _Busy
            return read(*args, **kwargs)
        return checked

    def banner(self, image):
        return self.shown

    def turn_seconds(self, image):
        return 60


class AdvisorReader(CanvasReader):
    """Live Advisor reader for whole-window captures (the bridge's 1318x744
    image) that also reads the 2025-26 layout: "ROUND n" box bottom left,
    life/pillz bars, board not at the reference position.

    Until a layout is known, each frame is checked: the reference banner
    keeps the live CanvasReader behaviour unchanged; a bottom-round frame
    fits the board from the card names (as VOD mode does) and every later
    board read goes through ModernReader on that fitted canvas. The fit is
    redone after `refit_after` unreadable boards in a row (a resized window).
    """

    GREY_PLAYED = True
    refit_after = 6

    def __init__(self, ocr=None, catalog=None):
        super().__init__(ocr, catalog)
        self.modern = ModernReader(self.ocr, self.catalog)
        self.layout = None        # None: unknown, "reference" or "bottom"
        self.geometry = None
        self._misses = 0
        self.capture = None       # full-size capture of the frame, set by the bridge
        self._frame_size = None
        self._searched = (None, None)     # the last frame searched for a layout, and what was found
        self._unfound = 0

    @staticmethod
    def _bgr(image):
        import cv2
        import numpy as np
        return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)

    def _canvas(self, image):
        """The fitted canvas for a bottom-round capture, else None."""
        if self.layout == "reference":
            return None
        if self.layout is None and super().round_scene(image):
            self.layout = "reference"
            return None
        if self.layout is None and self.match_hud(image):
            # The browser client between turns. Searching its whole window for
            # the older layout took 2 s, twice a frame (4-9 s in a live match,
            # 23 Dec 2026), and the first board had to wait for it.
            return None
        source = image
        capture = self.capture
        if (capture is not None and capture.width >= image.width
                and abs(capture.width / capture.height - image.width / image.height) < .02):
            source = capture
        frame = self._bgr(source)
        if self.geometry is not None and self._frame_size != frame.shape[:2]:
            self.geometry = None
        self._frame_size = frame.shape[:2]
        if self.geometry is None:
            if self._searched[0] is not image:
                # Menus: search one frame in three.
                skip = self.layout is None and self._unfound % 3 != 0
                self._searched = (image, None if skip else locate_canvas(frame, self.ocr))
                self._unfound = 0 if self._searched[1] is not None else self._unfound + 1
            geometry = self._searched[1]
            if geometry is None:
                return None
            self.modern.frame = frame
            self.modern.bottom_round = None
            canvas = crop_canvas(frame, geometry)
            if not self.modern.banner(canvas) or not self.modern.bottom_round:
                return None
            self.geometry, self.layout = geometry, "bottom"
            self.modern.calibrated = False
        self.modern.frame = frame
        return crop_canvas(frame, self.geometry)

    def round_scene(self, image):
        canvas = self._canvas(image)
        if canvas is None:
            return self.layout != "bottom" and super().round_scene(image)
        return "yourturn" in normalize(self.modern.banner(canvas))

    def board(self, image, previous=None, submitted=None, allow_mid_match=False):
        canvas = self._canvas(image)
        if canvas is None:
            if self.layout == "bottom":
                return None
            return super().board(image, previous, submitted, allow_mid_match)
        self.modern.round_now = None
        try:
            board = self.modern.board(canvas, previous, submitted, allow_mid_match)
        except RecognitionError:
            self._miss()
            raise
        finally:
            self.round_now = self.modern.round_now
            if self.round_now is not None:
                self.round_seen = self.round_now
        if board is None:
            self._miss()
        else:
            self._misses = 0
        return board

    def look_ahead(self, image, busy=lambda: False):
        """Read a dealt board before its YOUR TURN shows, for the OCR's memory
        only (see VisionSession.look_ahead). True when all of it was read."""
        if self.layout == "bottom" or not self.match_hud(image):
            return False
        try:
            return self._aside(busy).board(image, allow_mid_match=True) is not None
        except (_Busy, RecognitionError, ValueError):
            return False

    def _aside(self, busy, *names):
        """A reader that shares the OCR's memory and leaves this one as it is."""
        reader = _LookAhead(self.ocr, self.catalog, busy)
        for name in ("capture", "hud_scale", "_zoom_seen", *names):
            if hasattr(self, name):
                value = getattr(self, name)
                setattr(reader, name, dict(value) if isinstance(value, dict) else value)
        return reader

    def opponents_board(self, image, previous, busy=lambda: False):
        """The board of round `previous.round` + 1 while they, leading it, still
        choose (see VisionSession._watch_next); None for any other frame."""
        if self.layout == "bottom" or self.initial_hand is None:
            return None
        banner = self.banner(image)
        shown = ROUND_SHOWN.search(banner)
        if (not opponents_turn(banner) or shown is None
                or int(shown[1]) != previous.round + 1):
            return None
        reader = self._aside(busy, "initial_hand", "start_resources", "_leads_seen", "_ordered")
        reader.shown, reader._opponent_to_lead = f"ROUND {shown[1]}/4 YOUR TURN", True
        try:
            return reader.board(image, previous, allow_mid_match=True)
        except (_Busy, RecognitionError, ValueError):
            return None

    def _miss(self):
        self._misses += 1
        if self._misses >= self.refit_after:
            self.geometry = None
            self._misses = 0
