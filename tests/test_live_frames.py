"""Checks against real captured canvases in tests/fixtures/frames."""
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from urban_rivals.bridge import save_failure_frames
from urban_rivals.vision import CanvasReader

FRAMES = Path(__file__).parent / "fixtures" / "frames"


def rapidocr_available():
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class RealFrameTests(unittest.TestCase):
    def reader(self):
        from urban_rivals.vision import Catalog, LocalOCR
        reader = CanvasReader(ocr=LocalOCR(), catalog=Catalog(allow_star_fallback=True))
        reader.set_canvas_css_width(1318)
        return reader

    def test_resources_read_despite_heal_button(self):
        image = Image.open(FRAMES / "round4-heal-button.png").convert("RGB")
        self.assertEqual(self.reader().read_resources(image),
                         {"our_life": 13, "opponent_life": 16, "our_pillz": 9, "opponent_pillz": 7})

    def test_board_reads_legendary_lead(self):
        """Tourney round 1: opponent leads with Nega D Ld (white stars, no disc)."""
        image = Image.open(FRAMES / "tourney-r1-legendary-lead.png").convert("RGB")
        board = self.reader().board(image, allow_mid_match=True)
        self.assertEqual((board.state.leader, board.observed_card), (1, 3))
        nega = board.state.players[1].hand[3]
        self.assertEqual((nega.name, nega.power, nega.damage, nega.stars), ("Nega D Ld", 8, 8, 5))


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class PrefetchTests(unittest.TestCase):
    def test_prefetched_stats_read_the_same_board(self):
        """A new hand's stats are read on several threads first; the board must not change."""
        from urban_rivals.vision import Catalog, LocalOCR
        from urban_rivals.vod import AdvisorReader
        image = Image.open(FRAMES / "browser_dec26_blue_stars.jpg").convert("RGB")
        catalog = Catalog(allow_star_fallback=True)
        boards = []
        for threads in (0, 4):
            reader = AdvisorReader(ocr=LocalOCR(), catalog=catalog)
            reader.PREFETCH_THREADS = threads
            boards.append(reader.board(image, None, None, allow_mid_match=True).state)
        self.assertEqual(boards[0], boards[1])


class FailureFrameTests(unittest.TestCase):
    def test_last_frames_and_error_are_saved(self):
        frames = [(7, Image.new("RGB", (8, 8))), (8, Image.new("RGB", (8, 8)))]
        with tempfile.TemporaryDirectory() as d:
            folder = save_failure_frames(d, "abcdef123456", "MIN did not confirm", frames)
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             ["error.txt", "frame-0007.png", "frame-0008.png"])

    def test_no_frames_saves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(save_failure_frames(d, "x", "e", []))


if __name__ == "__main__":
    unittest.main()
