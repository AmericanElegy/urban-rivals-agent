"""Since 13 Dec 2026 the game prints each bet on the played card ("x6 ROUND 1")
over a bar: yellow for the card played first, blue for the answer."""
import unittest
from pathlib import Path

try:
    import cv2  # noqa: F401
    import rapidocr_onnxruntime  # noqa: F401
    from PIL import Image
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False

FRAMES = Path(__file__).parent / "fixtures" / "frames"


@unittest.skipUnless(HAVE_OCR, "local OCR not installed")
class PrintedBetTests(unittest.TestCase):
    def test_round_three_shows_the_bets_of_rounds_one_and_two(self):
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader()
        reader.capture = Image.open(FRAMES / "printed_bets.jpg").convert("RGB")
        board = reader.capture.resize((1318, 744))
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual(bets, [[None, 5, None, 4], [None, 6, 5, None]])
        led = [[reader.printed_lead(board, x, side) if bet is not None else None
                for x, bet in zip(reader.CENTERS, bets[side])] for side in (0, 1)]
        self.assertEqual(led, [[None, False, None, True], [None, False, True, None]])

    def test_a_played_card_with_gold_behind_its_stars(self):
        # Live, 16 Dec 2026: the gold statue behind the opponent's leftmost
        # card lit its star test, so Krudo&Kravian (bet 7, round 2) looked
        # unplayed and round 3 got no advice. Player names are blacked out.
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader()
        reader.capture = Image.open(FRAMES / "statue_behind_played_card.jpg").convert("RGB")
        board = reader.capture.resize((1318, 744))
        self.assertFalse(reader.grey_card(board, reader.CENTERS[0], 1))
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual(bets[1][0], 7)
        self.assertEqual([b is not None for b in bets[0]], [False, True, True, False])
        self.assertEqual([b is not None for b in bets[1]], [True, False, True, False])


if __name__ == "__main__":
    unittest.main()
