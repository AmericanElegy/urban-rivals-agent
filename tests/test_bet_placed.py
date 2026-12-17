"""After our bet the pillz drop while the banner still says YOUR TURN."""
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from urban_rivals import vision
from urban_rivals.engine import Card, Player, State


def hand(side):
    return tuple(Card(f"{side}{i}", 6, 4, 3, "Zenith") for i in range(4))


START = State((Player(hand("a"), 11, 7, (1,)), Player(hand("b"), 14, 8, (2,))), leader=0, round=2)


def board(pillz, state=START, **change):
    ours = replace(state.players[0], pillz=pillz, **change)
    return SimpleNamespace(state=replace(state, players=(ours, state.players[1])), observed_card=None, spent=({}, {}))


class BetPlacedTests(unittest.TestCase):
    def setUp(self):
        self.reader = SimpleNamespace(round_scene=lambda image: True, board=lambda *a, **k: self.boards.pop(0))
        self.session = vision.VisionSession(reader=self.reader, advisor=True)
        self.advised = []

        def recommend(state, **_):
            self.advised.append(state.players[0].pillz)
            return SimpleNamespace(reason=f"bet of {state.players[0].pillz}", to_dict=lambda: {"pillz": state.players[0].pillz})
        for name, value in (("recommend_move", recommend), ("board_summary", lambda *a: {})):
            patch = mock.patch.object(vision, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_boards(self, *boards):
        self.boards = list(boards)
        return [self.session.step(None) for _ in boards]

    def test_the_paid_bet_is_not_a_new_turn(self):
        first, paid = self.run_boards(board(7), board(0))
        self.assertEqual(self.advised, [7])
        self.assertIn("bet placed", paid["status"])
        self.assertEqual(paid["recommendation"], first["recommendation"])
        self.assertEqual(self.session.state.players[0].pillz, 7)      # what the record keeps

    def test_the_same_lower_reading_twice_corrects_the_first(self):
        self.run_boards(board(7), board(1), board(1))
        self.assertEqual(self.advised, [7, 1])

    def test_the_next_round_is_advised_at_once(self):
        later = replace(START, round=3, leader=1, players=(replace(START.players[0], used=(1, 3)),
                                                          replace(START.players[1], used=(2, 1))))
        self.run_boards(board(7), board(0), board(5, later))
        self.assertEqual(self.advised, [7, 5])


    def test_an_impossible_board_skips_the_frame_not_the_session(self):
        # Live, 16 Dec 2026: a ValueError mid-match ended the session.
        def recommend(state, **_):
            if state.players[0].life == 10:
                raise ValueError("Leader cannot observe an opponent lead card")
            self.advised.append(state.players[0].pillz)
            return SimpleNamespace(reason="ok", to_dict=lambda: {"pillz": state.players[0].pillz})
        with mock.patch.object(vision, "recommend_move", recommend):
            first, bad, after = self.run_boards(board(7), board(7, life=10), board(7))
        self.assertIn("not readable", bad["status"])
        self.assertEqual(bad["recommendation"], first["recommendation"])
        self.assertEqual(self.session.state.players[0].life, 11)       # the bad board is not kept
        self.assertEqual(self.advised, [7, 7])

    def test_a_round_is_recorded_once_when_a_failed_frame_puts_the_board_back(self):
        # Live, 17 Dec 2026: the round was written, the frame then failed and
        # the earlier board came back, so the next frame wrote it again.
        later = replace(START, round=3, leader=1, players=(replace(START.players[0], used=(1, 3)),
                                                          replace(START.players[1], used=(2, 1))))
        written = []
        self.session.recorder = SimpleNamespace(round=lambda *a, **k: written.append(a[3].round) or {})
        failed = []

        def recommend(state, **_):
            if state.round == 3 and not failed:
                failed.append(state)
                raise ValueError("Leader cannot observe an opponent lead card")
            return SimpleNamespace(reason="ok", to_dict=lambda: {})
        with mock.patch.object(vision, "recommend_move", recommend):
            self.run_boards(board(7), board(5, later), board(5, later))
        self.assertEqual(written, [3])
        self.assertEqual(self.session.state.round, 3)


if __name__ == "__main__":
    unittest.main()
