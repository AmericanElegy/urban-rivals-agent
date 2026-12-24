"""Count the pillz each side stakes on the clash ("VS") screen.

Under "YOUR ATTACK" and over "OPPONENT ATTACK" the Dec 2026 client draws a
dark strip with one capsule per pill, the free one included. Theirs fills up
one by one before a "?", which goes when the last one is in. The strip's rim is
as far from the last capsule as from the first only when nothing else is in it,
so a strip that still counts (or whose "?" is fading) is told from a whole one.
"""
import numpy as np

# Where the lower (purple) halves of the capsules are, on a 1318x744 board: ours, theirs.
AREAS = ((860, 1318, 184, 224), (40, 480, 526, 566))


def _rim(line):
    """How far out the strip ends along `line` (grey, going out from the middle
    of an end capsule): its inside, a lighter rim, then a black edge."""
    for d in range(15, 24):
        if (line[d - 5:d - 1].min() >= 15 and line[d - 5:d - 1].max() <= 34
                and 38 <= line[d] <= 60 and line[d] >= line[d + 1] and line[d + 3:d + 5].max() <= 12):
            return d
    return None


def strip(pixels, side):
    """(capsules, whole) of a side's strip in an RGB 1318x744 board, or None.
    whole: the strip holds these capsules and nothing else."""
    import cv2
    x1, x2, y1, y2 = AREAS[side]
    part = pixels[y1:y2, x1:x2].astype("int16")
    r, g, b = part[..., 0], part[..., 1], part[..., 2]
    _, _, stats, _ = cv2.connectedComponentsWithStats(((r > 120) & (b > 130) & (g < 90)).astype("uint8"))
    # A capsule on its way in is still small; the last one swells as it lands.
    found = sorted((x, y, w, h) for x, y, w, h, area in stats[1:]
                   if 9 <= w <= 18 and 10 <= h <= 20 and area >= .6 * w * h)
    if not found:
        return None
    row = np.median([y + h for _, y, _, h in found])
    found = [c for c in found if abs(c[1] + c[3] - row) <= 3]
    middles = [x + (w - 1) / 2 for x, _, w, _ in found]
    gaps = np.diff(middles)
    if not found or len(gaps) and (gaps.min() < 17 or gaps.max() > 28 or gaps.max() - gaps.min() > 4):
        return None
    y = y1 + int(np.median([c[1] for c in found]))
    grey = np.pad(pixels[y - 2:y + 3].mean(axis=(0, 2)), 40)
    left, right = (x1 + 40 + int(round(m)) for m in (middles[0], middles[-1]))
    ends = _rim(grey[left - 30:left + 1][::-1]), _rim(grey[right:right + 31])
    if ends[0] is None and ends[1] is None:
        return None
    # The "?" has its own dark slot, whose edge is 14 to 17 pixels out; the
    # strip's rim is 18 to 22. A bright sign there (or art behind it) also
    # leaves the strip unfinished.
    sign = grey[right + 18:right + 32].max()
    whole = None not in ends and min(ends) >= 18 and abs(ends[0] - ends[1]) <= 3 and sign <= 90
    return len(found), bool(whole)


def versus(image):
    """Whether the big yellow "VS" stands between the two cards. "ROUND n" is as
    yellow and as large, but wider."""
    if image.size != (1318, 744):
        image = image.resize((1318, 744))
    part = np.asarray(image.convert("RGB"))[270:460, 410:900].astype("int16")
    r, g, b = part[..., 0], part[..., 1], part[..., 2]
    columns = ((r > 225) & (g > 150) & (g < 215) & (b < 70)).sum(axis=0)
    return bool(columns[150:360].sum() >= 4500 and columns[:120].sum() < 300 and columns[380:].sum() < 300)


def read(image):
    """((capsules, whole) or None) for us and for them."""
    if image.size != (1318, 744):
        image = image.resize((1318, 744))
    pixels = np.asarray(image.convert("RGB"))
    return strip(pixels, 0), strip(pixels, 1)
