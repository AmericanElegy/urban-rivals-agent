"""VOD mode: recorded-stream frames (older "Urban Rivals World" web client).

Fixtures are single frames from "Simple_dead - Urban Rivals Play EFC 09/25
part 36" (1280x606), not video files.
"""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from urban_rivals.engine import Card, Move, Player, State, resolve
from urban_rivals.recorder import MatchRecorder
from urban_rivals.vision import Board
from urban_rivals.vod import TaggedRecorder, VodScanner, find_panel, table

FRAMES = Path(__file__).parent / "fixtures" / "frames"


def rapidocr_available():
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def load(name):
    import cv2
    frame = cv2.imread(str(FRAMES / name))
    if frame is None:
        raise FileNotFoundError(name)
    return frame


class PanelTests(unittest.TestCase):
    def test_finds_board_panel_inside_stream_frame(self):
        panel = find_panel(load("vod_r1_lead.png"))
        self.assertIsNotNone(panel)
        for got, want in zip(panel, (191, 48, 888, 506)):
            self.assertLessEqual(abs(got - want), 3)

    def test_no_panel_in_blank_frame(self):
        self.assertIsNone(find_panel(np.zeros((606, 1280, 3), np.uint8)))


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class WorldFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from urban_rivals.vod import WorldReader
        cls.reader = WorldReader()

    def image(self, name):
        from urban_rivals.vod import crop_board
        frame = load(name)
        return crop_board(frame, find_panel(frame))

    def test_round_one_board_with_opponent_lead(self):
        """Ashikaze Ld is the revealed lead (yellow brackets); Lois Ld is a
        foil card under the mouse."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r1_lead.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        state = board.state
        self.assertEqual(state.round, 1)
        self.assertEqual([c.name for c in state.players[0].hand],
                         ["Felynn", "Quest", "Travis Ld", "Dark Sylth"])
        self.assertEqual([c.name for c in state.players[1].hand],
                         ["Ashikaze Ld", "Lois Ld", "Andy Ld", "Miss Demonink"])
        self.assertEqual((state.leader, board.observed_card), (1, 0))
        self.assertEqual([(p.life, p.pillz) for p in state.players], [(14, 12), (14, 12)])
        quest = state.players[0].hand[1]
        self.assertEqual((quest.power, quest.damage, quest.stars), (8, 2, 2))

    def test_large_lead_with_hidden_top_bracket(self):
        """Dark Dalhia leads drawn ~1.2x with only three brackets visible."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r1_big_lead.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual((board.state.leader, board.observed_card), (1, 1))
        self.assertEqual([(c.name, c.power, c.damage, c.stars) for c in board.state.players[1].hand],
                         [("Marina", 7, 5, 4), ("Dark Dalhia", 8, 5, 4), ("Nox Ld", 8, 4, 4), ("Zalindra", 8, 2, 2)])

    def test_round_three_played_cards_and_pillz(self):
        """Read after round 1, as the scanner does: our Quest is lifted by the
        mouse, so its identity comes from the round-1 read."""
        self.reader.initial_hand = None
        first = self.reader.board(self.image("vod_r1_lead.png"), allow_mid_match=True)
        board = self.reader.board(self.image("vod_r3_played.png"), first.state, allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual(board.state.round, 3)
        # Markers show "x1" for 0 extra pillz; our Dark Sylth x8, their Ashikaze x4.
        self.assertEqual(board.spent, ((None, None, 0, 7), (3, None, 0, None)))
        self.assertEqual([p.life for p in board.state.players], [16, 8])
        self.assertEqual((board.state.leader, board.observed_card), (1, 3))

    def test_pill_marker_under_trophy(self):
        """Our won Quest shows a trophy over its "x4"; the digit-only fallback
        used to read 1 here (0 pillz instead of 3)."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r2_trophy.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual(board.state.round, 2)
        self.assertEqual(board.spent, ((None, None, None, 3), (None, 3, None, None)))
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(14, 8), (12, 9)])

    def test_life_digits_beside_heart(self):
        """Opponent life 12: the digit-mask reader took the heart's strokes and
        read 17 in every frame of this round."""
        self.assertEqual(self.reader.read_resources(self.image("vod_life_beside_heart.png")),
                         {"our_life": 14, "opponent_life": 12, "our_pillz": 8, "opponent_pillz": 9})

    def test_stake_panel_and_result_screens(self):
        self.assertTrue(self.reader.stake_open(self.image("vod_stake_panel.png")))
        self.assertFalse(self.reader.stake_open(self.image("vod_r1_lead.png")))
        self.assertEqual(self.reader.result(self.image("vod_defeat.png")), "defeat")
        self.assertIsNone(self.reader.result(self.image("vod_r1_lead.png")))


def card(name, power, damage, clan="X"):
    return Card(name, power, damage, 3, clan, (), ())


OURS = (card("A", 7, 4), card("B", 6, 3), card("C", 8, 2), card("D", 5, 5))
THEIRS = (card("E", 6, 4, "Y"), card("F", 7, 3, "Y"), card("G", 5, 5, "Y"), card("H", 8, 2, "Y"))
START = State((Player(OURS, 12, 12), Player(THEIRS, 12, 12)), leader=0, day=True)


class FakeReader:
    """Stands in for WorldReader: one scripted reading per frame."""
    initial_hand = None

    def __init__(self, script):
        self.script = list(script)
        self.current = None
        self.read_this_frame = False

    def next_frame(self):
        if not self.read_this_frame and self.script:
            self.script.pop(0)          # the scanner skipped this frame
        self.read_this_frame = False

    def board(self, image, previous=None, submitted=None, allow_mid_match=False):
        self.read_this_frame = True
        self.current = self.script.pop(0)
        return self.current if isinstance(self.current, Board) else None

    def banner(self, image):
        # Called before and after board() for the same frame.
        item = self.current if self.read_this_frame else (self.script[0] if self.script else None)
        return f"ROUND {item.state.round} / 4 YOUR TURN" if isinstance(item, Board) else ""

    def stake_open(self, image):
        return False

    def result(self, image):
        return self.current if isinstance(self.current, str) else None


class ScannerTests(unittest.TestCase):
    def run_script(self, script):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "matches.jsonl"
            recorder = TaggedRecorder(MatchRecorder(out), "stream.mkv")
            scanner = VodScanner(FakeReader(script), recorder)
            scanner.panel = (0, 0, 64, 36)
            frame = np.zeros((36, 64, 3), np.uint8)
            for i in range(len(script)):
                scanner.frame(frame, 10.0 + i / 2)
                scanner.reader.next_frame()
            lines = [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
        return lines

    def test_round_needs_two_matching_reads_and_rows_are_tagged(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        # The result screen stays up for seconds; it is checked every 2 s.
        rows = self.run_script([first, first, second, None, second, second] + ["victory"] * 4)
        self.assertEqual([r["type"] for r in rows], ["round", "result"])
        self.assertEqual(rows[0]["played"], [0, 2])
        self.assertEqual(rows[0]["pillz"], [3, 4])
        self.assertEqual(rows[0]["source"], "stream.mkv")
        self.assertEqual(rows[0]["t"], 12.5)          # the second matching read
        self.assertEqual(rows[1]["result"], "victory")
        self.assertEqual(rows[0]["match"], rows[1]["match"])
        self.assertIn("A 3p", table(rows))

    def test_single_read_is_not_accepted(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        rows = self.run_script([first, first, second, None])
        self.assertEqual(rows, [])

    def test_result_without_a_read_match_is_not_recorded(self):
        self.assertEqual(self.run_script(["defeat"] * 5 + [None]), [])


if __name__ == "__main__":
    unittest.main()
