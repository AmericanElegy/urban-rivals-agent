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
            return SimpleNamespace(card_index=next(i for i in range(4) if i not in state.players[0].used), pillz=0, fury=False, reason=f"bet of {state.players[0].pillz}", to_dict=lambda: {"pillz": state.players[0].pillz})
        for name, value in (("recommend_move", recommend), ("board_summary", lambda *a: {})):
            patch = mock.patch.object(vision, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_boards(self, *boards):
        self.boards = list(boards)
        return [self.session.step(None) for _ in boards]

    def test_a_paid_board_that_stands_still_is_not_advised_on(self):
        # Live, 26 Dec 2026: 12 pillz on many frames, then 7 on two.
        last = self.run_boards(board(7), board(7), board(2), board(2), board(2))[-1]
        self.assertIn("bet placed", last["status"])
        self.assertEqual(set(self.advised), {7})
        self.assertEqual(self.session.state.players[0].pillz, 7)

    def test_the_starting_life_tells_the_mode(self):
        # Live, 28 Dec 2026: matches against the game's AI (15 life each) were
        # saved as EFC, the mode the popup was left on.
        for lives, chosen, mode in (((15, 15), "efc", "training"), ((14, 14), "training", "efc"),
                                    ((12, 12), "efc", "tourney"), ((15, 14), "efc", "efc"), ((9, 9), "efc", "efc")):
            session = vision.VisionSession(reader=self.reader, advisor=True, mode=chosen)
            start = State(tuple(Player(hand(s), n, 12) for s, n in zip("ab", lives)), leader=0, round=1)
            self.boards = [board(12, start)]
            session.step(None)
            self.assertEqual((session.mode, session._versus_ai), (mode, mode == "training"), lives)
        # Only the board a match opens on: life can reach 15 later.
        session = vision.VisionSession(reader=self.reader, advisor=True, mode="efc")
        later = replace(START, players=tuple(replace(p, life=15) for p in START.players))
        self.boards = [board(7, later)]
        session.step(None)
        self.assertEqual(session.mode, "efc")

    def test_level_after_four_rounds_is_a_draw(self):
        # Live, 27 Dec 2026: 9-9 on the screen, the last round not rebuilt, no
        # result saved. A match left at equal lives is still not a draw.
        for rounds, left, results in ((4, False, ["draw"]), (3, False, []), (4, True, [])):
            session, said = vision.VisionSession(reader=self.reader, advisor=True), []
            session.recorder = SimpleNamespace(finish=lambda i, m, result, **k: said.append(result))
            session.state, session._rounds_played = START, rounds
            with mock.patch.object(session, "_record_last_seen"), mock.patch.object(session, "_record_final", return_value=None):
                session._end_match(None, (9, 9), left)
            self.assertEqual(said, results)

    def test_a_result_screen_still_moving_in_is_looked_at_again(self):
        # Live, 26 Dec 2026: "DRAW", its lives readable three looks later.
        self.session.recorder = SimpleNamespace(finish=lambda *a, **k: None)
        self.run_boards(board(7))
        self.reader.round_scene = lambda image: False
        self.reader.text = lambda *a, **k: "DRAW PLAY AGAIN BATTLE LOG"
        lives = [None, None, (4, 4)]
        self.reader.result_lives = lambda image: lives.pop(0)
        ended = []
        with mock.patch.object(self.session, "_end_match", lambda *a: ended.append(a)):
            said = [self.session.step(None)["status"] for _ in range(3)]
        self.assertEqual(ended, [(None, (4, 4), False)])
        self.assertEqual(["reading the result" in s for s in said], [True, True, False])

    def test_the_line_about_the_round_never_costs_the_advice(self):
        with mock.patch.object(vision, "round_outlook", side_effect=RuntimeError):
            shown, = self.run_boards(board(7))
        self.assertEqual(shown["status"], "Advisor: bet of 7")
        with mock.patch.object(vision, "round_outlook", return_value="expect to lose it"):
            shown, = self.run_boards(board(7))
        self.assertEqual(shown["recommendation"]["outlook"], "expect to lose it")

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
            return SimpleNamespace(card_index=next(i for i in range(4) if i not in state.players[0].used), pillz=0, fury=False, reason="ok", to_dict=lambda: {"pillz": state.players[0].pillz})
        with mock.patch.object(vision, "recommend_move", recommend):
            first, bad, after = self.run_boards(board(7), board(7, life=10), board(7))
        self.assertIn("not readable", bad["status"])
        self.assertEqual(bad["recommendation"], first["recommendation"])
        self.assertEqual(self.session.state.players[0].life, 11)       # the bad board is not kept
        self.assertEqual(self.advised, [7, 7])

    def unread(self, round_no):
        def fail(*a, **k):
            self.reader.round_seen = self.reader.round_now = round_no
            raise vision.RecognitionError("our_life: unreadable")
        self.reader.board = fail
        return self.session.step(None)

    def test_an_unread_round_does_not_show_the_last_rounds_advice(self):
        # Live, 23 Dec 2026: round 2's card stayed up all through round 3.
        self.reader.round_seen = 2
        self.run_boards(board(7))
        same = self.unread(2)
        self.assertEqual(same["recommendation"]["round"], 2)            # a hidden frame of the same round
        self.assertNotIn("warning", same)
        frames = [self.unread(3) for _ in range(3)]
        self.assertFalse(any("recommendation" in f for f in frames))
        self.assertTrue(all(f["clear"] for f in frames))                # the old advice comes down at once
        self.assertEqual(["warning" in f for f in frames], [False, False, True])
        self.assertIn("round 3", frames[-1]["warning"])
        self.reader.round_scene = lambda image: False
        self.reader.text = lambda *a, **k: "CONFIRM THE STAKE"
        self.reader.raised_title = lambda *a, **k: ""
        with mock.patch.object(self.session, "_last_round_lead", lambda image: None):
            panel = self.session.step(None)
        self.assertNotIn("recommendation", panel)
        self.assertIn("stake panel open", panel["status"])
        self.assertIn("round 3", panel["warning"])
        self.reader.round_scene = lambda image: True
        later = replace(START, round=3, leader=1, players=(replace(START.players[0], used=(1, 3)),
                                                          replace(START.players[1], used=(2, 1))))
        self.boards = [board(5, later)]
        def read(*a, **k):
            self.reader.round_seen = self.reader.round_now = 3
            return self.boards.pop(0)
        self.reader.board = read
        self.assertEqual(self.session.step(None)["recommendation"]["round"], 3)
        self.assertNotIn("warning", self.unread(4))                     # counted from the start again

    def test_advice_stays_while_the_round_number_is_hidden(self):
        # The board reader then guesses the next round; it must not count as seen.
        self.reader.round_seen = 2
        self.run_boards(board(7))
        def fail(*a, **k):
            raise vision.RecognitionError("card moving")
        self.reader.board = fail
        for _ in range(4):
            res = self.session.step(None)
            self.assertEqual(res["recommendation"]["round"], 2)
            self.assertNotIn("warning", res)

    def test_the_end_of_a_match_takes_everything_down(self):
        self.session.WARN_AFTER = 2
        self.assertNotIn("warning", self.unread(4))
        self.assertIn("warning", self.unread(4))                        # no board of this match was read
        self.reader.round_scene = lambda image: False
        self.reader.text = lambda *a, **k: "DEFEAT PLAY AGAIN"
        self.assertTrue(self.session.step(None)["clear"])
        self.reader.round_scene = lambda image: True
        self.assertNotIn("warning", self.unread(1))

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
            return SimpleNamespace(card_index=next(i for i in range(4) if i not in state.players[0].used), pillz=0, fury=False, reason="ok", to_dict=lambda: {})
        with mock.patch.object(vision, "recommend_move", recommend):
            self.run_boards(board(7), board(5, later), board(5, later))
        self.assertEqual(written, [3])
        self.assertEqual(self.session.state.round, 3)


if __name__ == "__main__":
    unittest.main()
