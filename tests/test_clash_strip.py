"""The strips of pillz on the clash screen settle the last round's bids.

clash_strips.png: the two strip areas (ours, theirs) of 16 live frames of 23 Dec
2026, one frame a row; nothing else of the frames is in it."""
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from urban_rivals.clash_strip import AREAS, read, versus
from urban_rivals.engine import Move, Player, State, resolve
from urban_rivals.recorder import MatchRecorder
from urban_rivals.session_report import report
from urban_rivals.vision import CanvasReader, RecognitionError, VisionSession

from tests.test_final_round import Recorder, hud
from tests.test_last_round_lead import OURS, THEIRS, Reader

SHEET = Path(__file__).parent / "fixtures" / "clash_strips.png"
# The middle of six frames of 23 and 24 Dec 2026, one below the other; no names.
VERSUS = SHEET.with_name("clash_versus.jpg")
# (capsules, whole) by eye, ours then theirs. Ours of the fourth is whole too:
# art behind its left end hides the rim, so it only counts as "at least".
SEEN = [
    ((6, True), (3, False)),      # theirs still counts, its "?" slot close to the last capsule
    (None, None),                 # before the first capsule
    ((6, True), (2, False)),      # a third capsule still growing
    ((6, False), (5, True)),
    ((9, True), (6, False)),      # the "?" is fading
    ((8, True), (6, False)),
    ((5, True), (6, True)),
    ((1, True), (3, False)),
    (None, None),
    ((1, True), (1, True)),
    ((6, False), (6, False)),
    ((5, True), (1, True)),
    ((11, True), (8, False)),     # eleven are drawn smaller
    ((8, True), (9, True)),
    ((11, True), (11, False)),
    (None, None),                 # the stake panel
]


def frame(row):
    """A 1318x744 black board with one frame's strips in their places."""
    board = Image.new("RGB", (1318, 744))
    if row == "vs":
        with Image.open(VERSUS) as sheet:
            board.paste(sheet.crop((0, 0, 490, 190)), (410, 270))
    elif row is not None:
        with Image.open(SHEET) as sheet:
            for side, (x1, x2, y1, y2) in enumerate(AREAS):
                board.paste(sheet.crop((side * 458, row * 40, side * 458 + x2 - x1, row * 40 + 40)), (x1, y1))
    return board


class StripTests(unittest.TestCase):
    def test_strips_of_live_frames(self):
        for row, seen in enumerate(SEEN):
            with self.subTest(row=row):
                self.assertEqual(read(frame(row)), seen)

    def test_nothing_on_an_empty_board(self):
        self.assertEqual(read(frame(None)), (None, None))
        self.assertFalse(versus(frame(None)))

    def test_vs_is_told_from_the_round_title(self):
        # VS; VS in two white flashes; "ROUND 4"; "ROUND 1"; the clash just over.
        with Image.open(VERSUS) as sheet:
            for row, there in enumerate((True, True, True, False, False, False)):
                board = Image.new("RGB", (1318, 744))
                board.paste(sheet.crop((0, 190 * row, 490, 190 * row + 190)), (410, 270))
                with self.subTest(row=row):
                    self.assertIs(versus(board), there)


FIVE_SIX = 6      # the row with our 4 pillz and their 5, both strips whole


class ClashBidTests(unittest.TestCase):
    """What the clash screen adds to the result screen's lives."""

    def session(self, board, frames):
        s = VisionSession(Reader(None, ""), execute=False, advisor=True, iterations=10,
                          mode="efc", recorder=Recorder())
        s.state = board
        for h, row in frames:
            s.reader.hud = h
            s._note_round3_hud(frame(row))
        return s

    def board(self, ours, theirs, lives=(9, 8)):
        # Our Charlie (5/4) against their Foxtrot (7/3).
        return State((Player(OURS, lives[0], ours, (0, 1, 3)), Player(THEIRS, lives[1], theirs, (0, 2, 3))),
                     leader=0, round=4, day=True)

    def play(self, board, ours, theirs, frames):
        """Record from the clash frames and the result screen's lives alone."""
        end = resolve(board, ours, theirs)
        self.assertTrue(end.terminal)
        s = self.session(board, frames)
        s._end_match(None, tuple(p.life for p in end.players))
        self.assertEqual(len(s.recorder.rounds), 1)
        _, _, spent, marks = s.recorder.rounds[0]
        return (spent[0][2], spent[1][1]), marks, s

    def at(self, board, ours, theirs):
        """The HUD on the clash screen: the board's lives, these pillz."""
        return dict(hud(board), our_pillz=ours, opponent_pillz=theirs)

    def test_whole_strips_give_both_bids(self):
        board = self.board(9, 9)
        shown = self.at(board, 5, 4)
        bids, marks, _ = self.play(board, Move(2, 4), Move(1, 5), [(shown, FIVE_SIX)])
        self.assertEqual(bids, (4, 5))
        self.assertEqual(marks["unread"], ())
        self.assertEqual(marks["clash_read"], (0, 1))

    def test_without_the_clash_screen_the_bids_stay_unread(self):
        bids, marks, _ = self.play(self.board(9, 9), Move(2, 4), Move(1, 5), [])
        self.assertEqual(bids, (None, None))
        self.assertNotIn("clash_read", marks)

    def test_a_strip_still_counting_and_the_pillz_gone_twice(self):
        # Live, twice: six capsules and a "?" seen, then the HUD at 0. Of 6
        # pillz five or more are on the card, so no Fury, and all six are gone.
        board = self.board(5, 6)
        frames = [(self.at(board, 0, 1), 10), (self.at(board, 0, 0), None), (self.at(board, 0, 0), None)]
        bids, marks, _ = self.play(board, Move(2, 5), Move(1, 6), frames)
        self.assertEqual(bids[1], 6)
        self.assertIs(marks["fury_known"][1], False)

    def test_pillz_gone_on_one_reading_only_settle_nothing(self):
        board = self.board(5, 7)
        frames = [(self.at(board, 0, 1), 10), (self.at(board, 0, 0), 10)]
        bids, marks, _ = self.play(board, Move(2, 5), Move(1, 7), frames)
        self.assertIsNone(bids[1])

    def test_pillz_left_when_the_clash_is_over_give_the_bid(self):
        # Live, 24 Dec 2026: "VS" gone, lives as before, their 3 pillz too:
        # they paid none. No strip of theirs was ever full on a frame.
        board = self.board(5, 3)
        frames = [(self.at(board, 0, 3), 1), (self.at(board, 0, 3), "vs"), (self.at(board, 0, 3), None)]
        bids, marks, _ = self.play(board, Move(2, 5), Move(1, 0), frames)
        self.assertEqual(bids, (5, 0))
        self.assertEqual((marks["fury_known"][1], marks["clash_read"]), (False, (0, 1)))

    def test_pillz_after_the_damage_do_not_give_the_bid(self):
        # An ability may have given or taken some by then.
        board = self.board(5, 3)
        hurt = dict(self.at(board, 0, 2), opponent_life=7)     # their life still falling
        bids, _, _ = self.play(board, Move(2, 5), Move(1, 0), [(self.at(board, 0, 3), "vs"), (hurt, None)])
        self.assertIsNone(bids[1])

    def test_our_pillz_on_the_stake_panel_are_not_a_bid(self):
        # MAX pressed, then lowered: only the HUD from the clash on counts.
        board = self.board(9, 9)
        panel = self.at(board, 0, 9)
        shown = self.at(board, 5, 4)
        bids, _, _ = self.play(board, Move(2, 4), Move(1, 5), [(panel, None), (panel, None), (shown, FIVE_SIX)])
        self.assertEqual(bids, (4, 5))

    def test_our_strip_below_what_we_paid_has_to_be_seen_twice(self):
        # Fury (as live, eleven capsules and 13 pillz gone), or caught filling up.
        board = self.board(7, 9)
        shown = self.at(board, 0, 4)
        for times, ours in ((1, None), (2, 4)):
            bids, _, _ = self.play(board, Move(2, 4, True), Move(1, 5), [(shown, FIVE_SIX)] * times + [(shown, None)])
            self.assertEqual(bids, (ours, 5))

    def test_a_strip_that_contradicts_the_lives_is_not_used(self):
        # Eleven capsules cannot be on a card with 9 pillz.
        board = self.board(9, 9)
        bids, _, _ = self.play(board, Move(2, 4), Move(1, 5), [(self.at(board, 5, 4), 14)])
        self.assertEqual(bids, (None, None))

    def test_strips_of_another_round_are_not_used(self):
        board = self.board(9, 9)
        other = dict(self.at(board, 5, 4), our_life=12)
        bids, _, _ = self.play(board, Move(2, 4), Move(1, 5), [(other, FIVE_SIX)])
        self.assertEqual(bids, (None, None))

    def test_the_row_marks_the_side_the_clash_screen_settled(self):
        board = self.board(9, 9)
        end = resolve(board, Move(2, 4), Move(1, 5))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "matches.jsonl"
            s = self.session(board, [(self.at(board, 5, 4), FIVE_SIX)])
            s.recorder = MatchRecorder(path)
            s._end_match(None, tuple(p.life for p in end.players))
            row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((row["pillz"], row["clash_read"], row["final"], row["replays"]), ([4, 5], [0, 1], True, True))


class DrawTests(unittest.TestCase):
    def ended(self, theirs):
        s = VisionSession(Reader(None, ""), execute=False, advisor=True, iterations=10,
                          mode="efc", recorder=Recorder())
        # Our Charlie takes 4 of their lives, or their Foxtrot 3 of ours.
        s.state = State((Player(OURS, 9, 9, (0, 1, 3)), Player(THEIRS, theirs, 0, (0, 2, 3))),
                        leader=0, round=4, day=True)
        s._end_match(None, (9, 9))
        return s.recorder

    def test_equal_lives_after_the_last_round_are_a_draw(self):
        # Live, twice on 23 Dec 2026: "DRAW", 9 to 9, and no result row.
        recorder = self.ended(theirs=13)
        self.assertEqual((len(recorder.rounds), recorder.results), (1, ["draw"]))

    def test_a_match_left_at_equal_lives_is_no_draw(self):
        recorder = self.ended(theirs=9)
        self.assertEqual((recorder.rounds, recorder.results), ([], []))

    def test_the_report_counts_draws(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [{"type": "result", "time": 1000 + 900 * i, "match": str(i), "result": r}
                    for i, r in enumerate(("victory", "draw", "defeat"))]
            (Path(folder) / "matches.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            self.assertIn("- Won 1, lost 1, drew 1", report(folder, now=4000))


class KnockOutTests(unittest.TestCase):
    """A knock-out before round 4 leaves several cards a side; the titles on
    the clash screen say which two met (live, 24 Dec 2026, 08:07)."""

    class Titles(Reader):
        ours, theirs, round_seen = "BRAVO", "ECHO", 2

        def clash_cards(self, image, hands, used):
            return CanvasReader.clash_cards(self, image, hands, used)

        def text(self, image, box, minimum=.8):
            return self.ours if box[0] > .5 else self.theirs

    # Our Delta (7/5) is played, their Hotel too; they are nearly out of life.
    BOARD = State((Player(OURS, 9, 9, (3,)), Player(THEIRS, 2, 9, (3,))), leader=1, round=2, day=True)

    def play(self, **reader):
        s = VisionSession(self.Titles(None, ""), execute=False, advisor=True, iterations=10,
                          mode="efc", recorder=Recorder())
        for name, value in reader.items():
            setattr(s.reader, name, value)
        s.state = self.BOARD
        s.reader.hud = dict(hud(self.BOARD), our_pillz=5, opponent_pillz=4)
        s._note_round3_hud(frame(FIVE_SIX))
        s._end_match("victory", (9, 0))
        return s.recorder

    def test_the_titles_name_the_cards(self):
        recorder = self.play()
        self.assertEqual(recorder.results, ["victory"])
        (_, after, spent, marks), = recorder.rounds
        self.assertEqual([p.used[-1] for p in after.players], [1, 0])
        self.assertEqual((spent[0][1], spent[1][0]), (4, 5))
        self.assertEqual(marks["clash_read"], (0, 1))

    def test_nothing_is_recorded_without_both_titles(self):
        self.assertEqual(self.play(theirs="").rounds, [])

    def test_titles_of_a_later_round_are_not_used(self):
        self.assertEqual(self.play(round_seen=3).rounds, [])


class ResultScreenTests(unittest.TestCase):
    """Two result screens of 24 Dec 2026 ended the run as a sign-in screen."""

    def step(self, words):
        board = ClashBidTests().board(9, 9)
        s = ClashBidTests().session(board, [])
        s.reader.raised = words                 # the whole screen's text
        s.reader.result_lives = lambda image: tuple(
            p.life for p in resolve(board, Move(2, 9), Move(1, 0)).players)
        return s, s.step(None)

    def test_battle_log_before_a_name_is_no_sign_in(self):
        s, result = self.step("VICTORY BATTLE LOG In-Example 238 pts PLAY AGAIN")
        self.assertIn("match ended", result["status"])
        self.assertEqual((len(s.recorder.rounds), s.recorder.results), (1, ["victory"]))

    def test_a_sign_in_screen_still_stops(self):
        for words in ("LOG IN", "BATTLE LOG Log in", "PLAY AS GUEST"):
            with self.subTest(words=words), self.assertRaisesRegex(RecognitionError, "sign-in"):
                self.step(words)


class NightClockTests(unittest.TestCase):
    def test_the_moon_of_a_live_frame(self):
        # From the PNG the live reader saw: its moon fills more pixels than the
        # one on the saved JPEG.
        board = Image.new("RGB", (1318, 744))
        with Image.open(SHEET.with_name("clock_moon.png")) as clock:
            board.paste(clock, (1050, 0))
        self.assertIs(CanvasReader()._day(board), False)


if __name__ == "__main__":
    unittest.main()
