"""The corner where the game shows a spinning pill while the opponent bets:
logged between frames, never used for advice."""
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw

from urban_rivals.bridge import corner_colours, keep_corners


def corner(pill):
    image = Image.new("RGB", (64, 64), (40, 60, 40))
    draw = ImageDraw.Draw(image)
    draw.ellipse((4, 4, 26, 26), fill=(25, 25, 30))
    draw.rectangle((10, 10, 20, 20), fill=(255, 200, 20))       # the trophy badge
    if pill:
        draw.rectangle((30, 10, 50, 34), fill=(255, 220, 20))
        draw.rectangle((30, 35, 50, 60), fill=(220, 0, 230))
    return image


def packed(image, form="JPEG"):
    data = io.BytesIO()
    image.save(data, form, quality=85)
    return base64.b64encode(data.getvalue()).decode()


class Corners(unittest.TestCase):
    def rows(self, corners, capture=None):
        with tempfile.TemporaryDirectory() as d:
            keep_corners(Path(d), capture or Image.new("RGB", (1318, 744)), {"captured_at": 12.5, "corners": corners}, "run")
            return [json.loads(line) for line in (Path(d) / "advisor-frames" / "corners.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_the_pill_is_told_from_the_badge(self):
        for pill in (True, False):
            for image in (corner(pill), Image.open(io.BytesIO(base64.b64decode(packed(corner(pill)))))):
                yellow, purple = corner_colours(image)
                self.assertEqual((yellow > .07, purple > .05), (pill, pill))

    def test_every_look_is_logged_with_its_time(self):
        capture = Image.new("RGB", (1318, 744))
        capture.paste(corner(True).resize((99, 97)), (13, 82))
        rows = self.rows([{"t": 11.4, "jpg": packed(corner(False))}, {"t": 11.95, "jpg": packed(corner(True))}], capture)
        self.assertEqual([r["time"] for r in rows], [11.4, 11.95, 12.5])
        self.assertEqual([r["purple"] > .05 for r in rows], [False, True, True])
        self.assertEqual(["jpg" in r for r in rows], [True, True, False])      # the frame itself is kept anyway

    def test_broken_pictures_are_dropped(self):
        for bad in (None, "x", [1, None, {}], [{"t": "1", "jpg": packed(corner(True))}], [{"t": 1, "jpg": "?"}],
                    [{"t": 1, "jpg": "AAAA"}], [{"t": 1, "jpg": "A" * 20001}], [{"t": 1, "jpg": packed(corner(True).resize((65, 64)))}]):
            self.assertEqual(len(self.rows(bad)), 1, bad)


if __name__ == "__main__":
    unittest.main()
