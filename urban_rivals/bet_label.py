"""Read the bet on a played card's label, the "x6" beside the pillz capsule.

The Dec 2026 client draws it in one font at one place, small enough that text
OCR missed most of them on a 1318-wide capture. The capsule's colours give
place and size, and the digit is compared with averaged pictures of 1 to 8
(data/bet_digits.npz, made from 66 labels of live rounds on 23 Dec 2026).
Tested on matches left out of the averages: 403 of 527 images read, none wrong.
None whenever another digit fits nearly as well, or a second digit may follow.
"""
from functools import lru_cache
from pathlib import Path

import numpy as np

WIDTH, HEIGHT, PAD, EXTRA = 28, 26, 3, 14    # label patch, in units of its own size
DIGIT = 11                                   # the digit starts here in the patch
SCORE, MARGIN = .75, .08
SURE, SLIM = .88, .04                        # a clear picture may win by less
EIGHT = .06                                  # but a printed 9, never learned, looks like an 8
LEAN = .85
WHOLE = .82                                  # real labels fit their picture by .84 or more


@lru_cache(maxsize=1)
def _pictures():
    with np.load(Path(__file__).with_name("data") / "bet_digits.npz") as data:
        labels, digits = data["labels"], data["digits"]
    digits = dict(zip(range(1, 9), digits))
    # No nine was seen: a six turned over (the slant stays). It only stops a
    # nine from passing for another digit; it is never read by itself.
    digits[9] = digits[6][::-1, ::-1].copy()
    return labels, digits


def capsule(window):
    """(x, y, width, height) of the purple and yellow capsule, or None."""
    import cv2
    r, g, b = (window[..., i].astype("int16") for i in range(3))
    mask = ((r > 80) & (b > 100) & (g < r * .7) & (g < b * .7)) | ((r > 170) & (g > 120) & (b < 120))
    _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask.astype("uint8"), np.ones((3, 3), "uint8")))
    found = [(area, x + 1, y + 1, w - 2, h - 2) for x, y, w, h, area in stats[1:]
             if 12 <= w - 2 <= 19 and 11 <= h - 2 <= 19]
    return max(found)[1:] if found else None


def patch(window, place):
    """The label beside the capsule in grey, at one size whatever the card's."""
    import cv2
    x, y, w, h = place
    unit = h / 18
    grey = cv2.cvtColor(window, cv2.COLOR_RGB2GRAY).astype(np.float32)
    move = np.float32([[unit * .8, 0, x + w - unit - PAD * unit * .8],
                       [0, unit * .8, y - unit - PAD * unit * .8]])
    return cv2.warpAffine(grey, move, (WIDTH + 2 * PAD + EXTRA, HEIGHT + 2 * PAD),
                          flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)


def second_digit(label, left, top, number):
    """Something as bright and tall as a digit right after this one."""
    end = left + DIGIT + (8 if number == 1 else 17)
    digit = label[top + 5:top + 21, left + DIGIT:end]
    after = label[top + 5:top + 21, end:end + 14]
    bright = after > digit.max() - .2 * (digit.max() - np.median(digit))
    return int(bright.any(axis=1).sum()) >= 9


def _digits(window):
    """[(likeness, digit), ...], best first, for the number after the "x"; None
    when no label is found or a second digit may follow."""
    import cv2
    place = capsule(window)
    if place is None:
        return None
    label = patch(window, place)
    labels, digits = _pictures()
    fits = [cv2.minMaxLoc(cv2.matchTemplate(label[:, :WIDTH + 2 * PAD], t, cv2.TM_CCOEFF_NORMED)) for t in labels]
    _, whole, _, (left, top) = max(fits, key=lambda f: f[1])
    if whole < WHOLE:
        return None
    area = label[max(0, top - 1):top + HEIGHT + 1, max(0, left + DIGIT - 1):left + WIDTH + 1]
    scores = sorted(((float(cv2.matchTemplate(area, t, cv2.TM_CCOEFF_NORMED).max()), n) for n, t in digits.items()),
                    reverse=True)
    return None if second_digit(label, left, top, scores[0][1]) else scores


def read(window):
    """The number after the "x" (it counts the free pill), or None. `window`:
    RGB pixels around the label on a 1318-wide board."""
    scores = _digits(window)
    if scores is None:
        return None
    (best, number), (next_best, _) = scores[:2]
    need = MARGIN if best < SURE else EIGHT if number == 8 else SLIM
    if best < SCORE or best - next_best < need or number == 9:
        return None
    return number


def leaning(window):
    """The likeliest digit where another fits nearly as well (a 6 or 5, an 8 or
    3 at 1318 wide): only for a caller with something else to check it by.
    47 of 47 such images of 23 Dec 2026 were right."""
    scores = _digits(window)
    if scores is None or scores[0][0] < LEAN or scores[0][1] == 9:
        return None
    if scores[0][1] == 8 and scores[0][0] - scores[1][0] < SLIM:
        return None                 # the 9 of 23 Dec 2026, 16:11, won by .02
    return scores[0][1]
