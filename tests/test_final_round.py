import unittest

from urban_rivals.engine import Move, resolve
from urban_rivals.vision import VisionSession

from tests.test_last_round_lead import OURS, ROUND3, WE_LEAD, Reader


class Recorder:
    def __init__(self):
        self.rounds, self.results = [], []

    def round(self, match_id, mode, before, after, spent, **marks):
        self.rounds.append((before, after, spent, marks))
        return {"after": [{"life": p.life, "pillz": p.pillz} for p in after.players]}

    def finish(self, match_id, mode, result):
        self.results.append(result)


def hud(state):
    p0, p1 = state.players
    return {"our_life": p0.life, "opponent_life": p1.life, "our_pillz": p0.pillz, "opponent_pillz": p1.pillz}


class FinalRoundTests(unittest.TestCase):
    """Round 4 has no board after it: it is rebuilt from the HUD after the clash."""

    def setUp(self):
        # Round 3: our Bravo with 1 pill against their Golf with 6; round 4 is
        # our Charlie against their Foxtrot.
        self.board = resolve(ROUND3, Move(1, 1), Move(2, 6))
        self.assertEqual(self.board.round, 4)
        self.end = resolve(self.board, Move(2, 0), Move(1, 1))   # a defeat, 1 to 8
        self.assertTrue(self.end.terminal)

    def session(self, *huds):
        s = VisionSession(Reader(None, ""), execute=False, advisor=True, iterations=10,
                          mode="efc", recorder=Recorder())
        s.state = self.board
        for h in huds:
            s.reader.hud = h
            s._note_round3_hud(None)
        return s

    def test_last_round_recorded_from_the_hud_after_the_clash(self):
        s = self.session(hud(self.end))
        s._end_match()
        self.assertEqual(len(s.recorder.rounds), 1)
        before, after, spent, marks = s.recorder.rounds[0]
        self.assertEqual((before, after), (self.board, self.end))
        self.assertEqual((spent[0][2], spent[1][1]), (0, 1))
        self.assertTrue(marks["final"])
        self.assertEqual(marks["unread"], ())
        us, them = (p.life for p in self.end.players)
        self.assertEqual(s.recorder.results, ["victory" if us > them else "defeat"])

    def test_clash_screen_with_bids_taken_but_no_damage_is_not_a_result(self):
        # The clash screen: pillz already lowered, lives still the board's.
        clash = dict(hud(self.end), our_life=self.board.players[0].life,
                     opponent_life=self.board.players[1].life)
        s = self.session(clash)
        s._end_match()
        self.assertEqual((s.recorder.rounds, s.recorder.results), ([], []))

    def test_a_result_read_on_screen_must_agree(self):
        us, them = (p.life for p in self.end.players)
        s = self.session(hud(self.end))
        s._end_match("defeat" if us > them else "victory")
        self.assertEqual(s.recorder.rounds, [])

    def test_readings_that_fit_different_bids_record_nothing(self):
        other = resolve(self.board, Move(2, 2), Move(1, 1))
        self.assertNotEqual(hud(other), hud(self.end))
        s = self.session(hud(self.end), hud(other))
        s._end_match()
        self.assertEqual((s.recorder.rounds, s.recorder.results), ([], []))

    def test_recorded_once(self):
        s = self.session(hud(self.end))
        s._end_match("victory" if self.end.players[0].life > self.end.players[1].life else "defeat")
        s._finished = False
        s._end_match()
        self.assertEqual(len(s.recorder.rounds), 1)


    def test_last_round_recorded_from_the_result_screen_lives(self):
        # Live, 21 Dec 2026: no HUD after the clash, only the result screen's
        # lives; bids that several fits leave open are stored unread.
        lives = tuple(p.life for p in self.end.players)
        s = self.session()
        s._end_match(None, lives)
        self.assertEqual(len(s.recorder.rounds), 1)
        before, after, spent, marks = s.recorder.rounds[0]
        self.assertEqual(before, self.board)
        self.assertEqual(tuple(p.life for p in after.players), lives)
        self.assertEqual(s.recorder.results, ["victory" if lives[0] > lives[1] else "defeat"])
        self.assertTrue(marks["final"])
        for side, card in ((0, 2), (1, 1)):
            others = [k for k in range(4) if k != card]
            self.assertTrue(all(spent[side][k] is None for k in others))
            self.assertEqual(spent[side][card] is None, side in marks["unread"])
        self.assertTrue(marks["unread"])

    def test_the_hud_settles_bids_the_result_screen_leaves_open(self):
        lives = tuple(p.life for p in self.end.players)
        s = self.session(hud(self.end))
        s._end_match(None, lives)
        before, after, spent, marks = s.recorder.rounds[0]
        self.assertEqual((spent[0][2], spent[1][1], marks["unread"]), (0, 1, ()))

    def test_result_screen_lives_that_disagree_with_the_hud_record_nothing(self):
        us, them = (p.life for p in self.end.players)
        s = self.session(hud(self.end))
        s._end_match(None, (us + 1, them))
        self.assertEqual(s.recorder.rounds, [])

    def test_the_result_comes_from_the_lives_when_the_round_cannot_be_rebuilt(self):
        s = self.session()
        s._end_match(None, (3, 9))        # no last round gives these
        self.assertEqual((s.recorder.rounds, s.recorder.results), ([], ["defeat"]))


class ResultScreenLivesTests(unittest.TestCase):
    """Ours on the top row, each number read three times larger; the digit
    reader (the loser's white number) must not disagree (live, 21 Dec 2026:
    15 and 2, then 0 and 7)."""

    def reader(self, words, digits):
        from PIL import Image
        from urban_rivals.vision import CanvasReader, RecognitionError
        rows = iter(words)

        class OCR:
            def detect(self, array, detail):
                return [(None, w, .99) for w in next(rows)], None

        class Stub(CanvasReader):
            def __init__(self):
                self.ocr = OCR()

            def number(self, image, box, kind="number"):
                d = digits[CanvasReader.RESULT_LIVES.index(box)]
                if d is None:
                    raise RecognitionError("unreadable")
                return d
        return Stub(), Image.new("RGB", (1318, 744))

    def test_each_life_read_larger_with_the_gg_button_beside_it(self):
        r, image = self.reader([["15"], ["2", "GG"]], [None, 2])
        self.assertEqual(r.result_lives(image), (15, 2))

    def test_a_lone_digit_the_digit_reader_also_reads(self):
        r, image = self.reader([["0"], ["7"]], [0, None])
        self.assertEqual(r.result_lives(image), (0, 7))

    def test_readers_that_disagree_or_read_nothing_give_nothing(self):
        r, image = self.reader([["0"], ["7"]], [1, None])
        self.assertIsNone(r.result_lives(image))
        r, image = self.reader([[], ["7"]], [None, None])
        self.assertIsNone(r.result_lives(image))
        r, image = self.reader([["12", "3"], ["7"]], [None, None])
        self.assertIsNone(r.result_lives(image))


class FinalRoundAfterTheirLeadTests(unittest.TestCase):
    def test_round_4_worked_out_on_the_stake_panel_is_recorded(self):
        # They lead round 4 (no board is read): the round-4 board is the one
        # the stake panel left, and the HUD after the clash settles round 4.
        board = resolve(WE_LEAD, Move(1, 1), Move(1, 3))
        s = VisionSession(Reader(hud(board), "CHARLIE", "GOLF"), execute=False, advisor=True,
                          iterations=10, mode="efc", recorder=Recorder())
        s.state = WE_LEAD
        s._note_round3_hud(None)
        self.assertIsNotNone(s._last_round_lead(None))
        end = resolve(board, Move(2, 0), Move(2, 4))
        s.reader.hud = hud(end)
        s._note_round3_hud(None)
        s._end_match()
        self.assertEqual(len(s.recorder.rounds), 2)
        before, after, spent, marks = s.recorder.rounds[1]
        self.assertEqual((before, after), (board, end))
        self.assertEqual(OURS[2].name, "Charlie")
        self.assertEqual((spent[0][2], spent[1][2]), (0, 4))
        self.assertTrue(marks["final"])


if __name__ == "__main__":
    unittest.main()
