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
class WhoLeadsTests(unittest.TestCase):
    """Live boards of 21 Dec 2026, read in order as the Advisor does."""
    @classmethod
    def setUpClass(cls):
        from urban_rivals.vision import Catalog, LocalOCR
        cls.ocr, cls.catalog = LocalOCR(), Catalog(allow_star_fallback=True)

    def read(self, *names):
        from urban_rivals.vod import AdvisorReader
        reader, previous, boards = AdvisorReader(ocr=self.ocr, catalog=self.catalog), None, []
        for name in names:
            image = Image.open(FRAMES / name).convert("RGB")
            reader.capture = image
            board = reader.board(image.resize((1318, 744)), previous, None, allow_mid_match=True)
            previous = board.state if board else previous
            boards.append(board)
        return boards

    def test_a_hovered_card_is_not_their_lead(self):
        # The mouse lifted column 2 (Mimmo); the bar under Peeps says they led
        # round 1, so round 2 is ours. In round 3 Corvine is up, its title
        # beside the end of a guild name ("teurs CORVINE").
        second, third = self.read("browser_dec26_hover_r2.jpg", "browser_dec26_guild_lead_r3.jpg")
        self.assertEqual((second.state.round, second.state.leader, second.observed_card), (2, 0, None))
        self.assertEqual((third.state.round, third.state.leader, third.observed_card), (3, 1, 0))

    def test_a_card_hovered_later_in_the_round_is_not_their_lead(self):
        # Dark Vryer rises under the mouse two seconds into our round 3.
        second, first, later = self.read("browser_dec26_they_lead_r2.jpg", "browser_dec26_our_r3.jpg",
                                         "browser_dec26_hover_r3.jpg")
        self.assertEqual((second.state.round, second.state.leader, second.observed_card), (2, 1, 2))
        self.assertEqual((first.state.round, later.state.round), (3, 3))
        # In the order played: "After:" abilities look at the last one.
        self.assertEqual([p.used for p in later.state.players], [(3, 2), (1, 2)])
        self.assertEqual((later.state.leader, later.observed_card), (0, None))

    def test_round_four_is_read_while_they_choose(self):
        third, fourth = self.read("browser_dec26_we_lead_r3.jpg", "browser_dec26_their_turn_r4.jpg")
        self.assertEqual((third.state.round, third.state.leader), (3, 0))
        self.assertEqual((fourth.state.round, fourth.state.leader, fourth.observed_card), (4, 1, 0))
        self.assertEqual([(p.life, p.pillz) for p in fourth.state.players], [(9, 1), (9, 5)])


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
