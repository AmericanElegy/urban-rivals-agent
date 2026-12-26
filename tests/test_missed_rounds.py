"""Rounds of the 23 Dec 2026 session left incomplete though the screen showed
them: a bet between two digits, a round finished just before they left, a raised
card not read, our bet already gone from a round-4 board. Fixtures show no names."""
import unittest
from pathlib import Path
from types import SimpleNamespace

from urban_rivals.engine import Card, Move, Player, State, parse_effect, resolve
from urban_rivals.vision import CanvasReader, ROUND_SHOWN, VisionSession, opponents_turn

from tests.test_final_round import Recorder as PlainRecorder, hud
from tests.test_last_round_lead import ROUND3, Reader

try:
    import cv2  # noqa: F401
    import numpy as np
    import rapidocr_onnxruntime  # noqa: F401
    from PIL import Image
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False

class Recorder(PlainRecorder):
    def finish(self, match_id, mode, result, left=False):
        self.results.append((result, left))


FIXTURES = Path(__file__).parent / "fixtures"
FRAMES = FIXTURES / "frames"


class BannerTests(unittest.TestCase):
    def test_the_slash_read_as_a_one(self):
        self.assertEqual(ROUND_SHOWN.search("ROUND214·YOURTURN·01:56")[1], "2")
        self.assertEqual(ROUND_SHOWN.search("ROUND 3/4 · YOUR TURN · 01:34")[1], "3")
        self.assertIsNone(ROUND_SHOWN.search("ROUND 4"))

    def test_the_o_read_as_a_zero(self):
        self.assertTrue(opponents_turn("ROUND2/4·0PPONENT'STURN·02:02"))
        self.assertTrue(opponents_turn("ROUND2/4·0PP0NENT'STURN·02:02"))
        self.assertFalse(opponents_turn("ROUND 2/4 YOUR TURN 02:02"))


class StopRuleTests(unittest.TestCase):
    def test_a_bonus_stop_ability_beats_an_ability_stop_ability(self):
        # X-0DUS (Courage: Stop Opp. Ability) was "STOPPED!" by Brainda's bonus
        # and her Power +3 stayed: 6 pillz made 48. Nine recorded rounds only
        # replay this way, none only the other way.
        ours = Card("Ours", 7, 6, 4, "A", ability=parse_effect("Courage: Stop Opp. Ability"))
        theirs = Card("Theirs", 5, 8, 5, "B", ability=parse_effect("Power +3"), bonus=parse_effect("Stop Opp. Ability"))
        plain = Card("Plain", 5, 5, 3, "C")
        mate = Card("Mate", 5, 5, 3, "B")
        for leader in (0, 1):
            state = State((Player((ours, plain, plain, plain), 10, 11), Player((theirs, mate, plain, plain), 14, 8)),
                          leader=leader, round=1, day=False)
            detail = {}
            resolve(state, Move(0, 6), Move(0, 5), detail)
            self.assertEqual(detail["attack"], (49, 48))


class SessionTests(unittest.TestCase):
    def session(self, state, reader=None):
        s = VisionSession(reader or Reader(None, ""), execute=False, advisor=True, iterations=10,
                          mode="efc", recorder=Recorder())
        s.state = state
        return s

    def round_one(self):
        """Round 1, ours to lead, and the board after it."""
        start = State(tuple(Player(p.hand, 14, 12) for p in ROUND3.players), leader=0, round=1, day=True)
        return start, resolve(start, Move(0, 3), Move(1, 2))

    def board(self, state):
        spent = ((3, None, None, None), (None, 2, None, None))
        return SimpleNamespace(state=state, observed_card=None, spent=spent)

    def test_they_leave_while_their_turn_stands_over_the_next_board(self):
        start, after = self.round_one()
        asked = []
        reader = Reader(hud(start), "")
        reader.opponents_board = lambda image, previous, busy: asked.append(previous) or self.board(after)
        s = self.session(start, reader)
        self.assertTrue(s.look_ahead("frame"))
        self.assertFalse(s.look_ahead("next frame"))        # read once
        self.assertEqual(asked, [start])
        s._end_match("victory", tuple(p.life for p in after.players), left=True)
        (before, seen, spent, marks), = s.recorder.rounds
        self.assertEqual(s.recorder.results, [("victory", True)])
        self.assertEqual((before, seen, marks), (start, after, {"single_read": True}))

    def test_that_round_is_not_written_twice(self):
        # Live, 26 Dec 2026: the HUD had shown its end as well.
        start, after = self.round_one()
        s = self.session(start, Reader(None, ""))
        s._next_board = (start, self.board(after))
        s._final_huds = (start, {tuple(hud(after)[k] for k in ("our_life", "opponent_life", "our_pillz", "opponent_pillz"))})
        s._clash_pair = lambda: (0, 1)
        s._end_match("victory", tuple(p.life for p in after.players), left=True)
        self.assertEqual(len(s.recorder.rounds), 1)

    def paused(self, titles, seconds=90):
        start, _ = self.round_one()
        reader = Reader(hud(start), "")
        reader.CARD_ROWS, reader.CENTERS = ((.5,), (.1,)), CanvasReader.CENTERS
        shown = {(side, x): name for side, row in enumerate(titles) for x, name in zip(reader.CENTERS, row)}
        reader.raised_title = lambda image, x, score: ""
        reader.title = lambda image, box, score: shown[(1, min(reader.CENTERS, key=lambda c: abs(c - box[0] - .055)))]
        reader.card_name = lambda image, x, y, side, score: shown[(0, x)]
        s = self.session(start, reader)
        s.pictures_missed(seconds)
        return s, s.session_id

    def test_a_pause_in_the_pictures_keeps_the_match(self):
        # Live, 26 Dec 2026: 97 s in another window, and round 3 and the result were lost.
        names = [[c.name for c in p.hand] for p in ROUND3.players]
        s, match = self.paused([names[0], names[1][:2] + ["", "x"]])        # two unread
        self.assertFalse(s._after_pause(None, False))                       # their turn: wait
        self.assertTrue(s._after_pause(None, True))
        self.assertEqual((s.session_id, s._pause), (match, None))
        self.assertIsNotNone(s.state)

    def test_another_match_after_a_pause_starts_afresh(self):
        names = [[c.name for c in p.hand] for p in ROUND3.players]
        s, match = self.paused([names[0], ["Akem", "Lavey", "Marina", "Drava"]])
        self.assertTrue(s._after_pause(None, True))
        self.assertNotEqual(s.session_id, match)
        self.assertIsNone(s.state)
        s, match = self.paused([["", "", "", ""], ["", "", "", ""]])        # cards still moving
        self.assertEqual([s._after_pause(None, True) for _ in range(3)], [False, False, True])
        self.assertNotEqual(s.session_id, match)

    def test_what_the_advice_does_in_this_round(self):
        from urban_rivals.mode_policy import round_outlook
        big, small = Card("Big", 8, 8, 5, "A"), Card("Small", 7, 4, 3, "B")
        huracan = Card("Magistrado", 7, 4, 3, "B", ability=parse_effect("+1 Attack Per Life Left"))
        def said(theirs, bid, observed=0, state_round=2):
            players = Player((big,) * 4, 10, 12, (3,)), Player((theirs,) * 4, 17, 7, (3,))
            return round_outlook(State(players, leader=1, round=state_round, day=False), 0, Move(0, bid), observed)
        self.assertEqual(said(huracan, 0), "expect to lose it, saving pillz")       # 8 against 24
        self.assertEqual(said(small, 0), "wins only if they bet 0")                  # 8 against 7
        self.assertEqual(said(small, 2), "wins if they bet 2 or less")               # 24 against 21
        self.assertEqual(said(small, 12), "wins, whatever they bet")

    def test_a_round_already_recorded_is_not_written_again(self):
        start, after = self.round_one()
        s = self.session(start)
        s._next_board = (start, self.board(after))
        s._recorded = (s.session_id, 1)
        s._end_match("victory", None, left=True)
        self.assertEqual(s.recorder.rounds, [])
        s = self.session(after)                             # of an earlier round
        s._next_board = (start, self.board(after))
        s._end_match("victory", None, left=True)
        self.assertEqual(s.recorder.rounds, [])

    def test_a_round_four_they_never_played_is_not_made_up(self):
        # One of us must lose life in this one, yet a last round could leave
        # the lives as they were; they left before it.
        board = resolve(ROUND3, Move(1, 1), Move(2, 6))
        lives = tuple(p.life for p in board.players)
        s = self.session(board)
        s._record_final = lambda *a: self.fail("nothing was played")
        s._end_match("victory", lives, left=True)
        self.assertEqual(s.recorder.rounds, [])

    def test_a_round_four_board_with_our_bet_gone(self):
        # Worked out on the stake panel with 5 pillz; the board that flashed up
        # after "Confirm" showed 0, and the last round then fitted nothing.
        known = resolve(ROUND3, Move(1, 1), Move(2, 6))
        paid = State((Player(known.players[0].hand, known.players[0].life, 0, known.players[0].used),
                      known.players[1]), known.leader, 4, known.day)
        s = self.session(ROUND3)
        s._lead_boards = (ROUND3, [known])
        self.assertTrue(s._bet_just_placed(SimpleNamespace(state=paid, observed_card=None)))
        self.assertTrue(s._bet_just_placed(SimpleNamespace(state=paid, observed_card=None)))
        self.assertFalse(s._bet_just_placed(SimpleNamespace(state=known, observed_card=None)))
        # Then the clash and its result still give round 4.
        end = resolve(known, Move(2, known.players[0].pillz), Move(1, 1))
        s.reader.hud = hud(end)
        s._note_round3_hud(None)
        s._end_match()
        self.assertEqual([(r[0], r[1]) for r in s.recorder.rounds], [(known, end)])

    def test_the_result_says_that_they_left(self):
        import json, tempfile
        from urban_rivals.recorder import MatchRecorder
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.jsonl"
            MatchRecorder(path).finish("a", "efc", "victory", left=True)
            MatchRecorder(path).finish("b", "efc", "victory")
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([r.get("left") for r in rows], [True, None])


class LateBoardTests(unittest.TestCase):
    """The player was quicker than the frames: a round has no board of its own,
    yet the next board prints its bets."""

    def setUp(self):
        self.start = State(tuple(Player(p.hand, 14, 12, start_life=14, start_pillz=12) for p in ROUND3.players),
                           leader=0, round=1, day=True)
        self.second = resolve(self.start, Move(0, 3), Move(1, 2))
        self.third = resolve(self.second, Move(1, 4), Move(3, 1))
        self.assertEqual((self.second.leader, self.third.leader, self.third.round), (1, 0, 3))

    def session(self, state=None, bars=None):
        reader = Reader(None, "")
        reader.CENTERS = (0, 1, 2, 3)
        reader.printed_lead = lambda image, x, side: (bars or {}).get((side, x))
        s = VisionSession(reader, execute=False, advisor=True, iterations=10, mode="efc", recorder=Recorder())
        s.state = state
        return s

    def board(self, state, bids, observed=None):
        spent = [[None] * 4, [None] * 4]
        for (side, card), bid in bids.items():
            spent[side][card] = bid
        # A board by itself knows neither who won before nor what still runs.
        bare = State(tuple(Player(p.hand, p.life, p.pillz, p.used) for p in state.players),
                     state.leader, state.round, state.day)
        from dataclasses import make_dataclass
        Board = make_dataclass("Board", ("state", "spent", "observed_card"))
        return Board(bare, tuple(map(tuple, spent)), observed)

    def opening(self, s):
        s.reader.hud = {"our_life": 14, "opponent_life": 14, "our_pillz": 12, "opponent_pillz": 12}
        s._note_opening(None)

    def test_round_one_from_the_round_two_board(self):
        s = self.session(bars={(0, 0): True, (1, 1): False})
        self.opening(s)
        board = s._catch_up(None, self.board(self.second, {(0, 0): 3, (1, 1): 2}))
        (before, after, spent, marks), = s.recorder.rounds
        self.assertEqual((before, after, marks), (self.start, self.second, {"filled": True}))
        self.assertEqual((spent[0][0], spent[1][1]), (3, 2))
        self.assertEqual([p.last_won for p in board.state.players], [p.last_won for p in self.second.players])

    def test_round_one_needs_its_opening_a_label_and_the_leader(self):
        bars, both = {(0, 0): True}, {(0, 0): 3, (1, 1): 2}
        s = self.session(bars=bars)                         # the opening never seen
        s._catch_up(None, self.board(self.second, both))
        self.assertEqual(s.recorder.rounds, [])
        for bars, bids in ((bars, {}), ({}, both), ({(0, 0): True, (1, 1): True}, both)):
            s = self.session(bars=bars)
            self.opening(s)
            s._catch_up(None, self.board(self.second, bids))
            self.assertEqual(s.recorder.rounds, [], (bars, bids))

    def test_two_rounds_between_two_boards(self):
        bars = {(0, 0): True, (0, 1): False, (1, 1): False, (1, 3): True}
        bids = {(0, 0): 3, (1, 1): 2, (0, 1): 4, (1, 3): 1}
        s = self.session(self.start, bars)
        s._catch_up(None, self.board(self.third, bids))
        self.assertEqual([(r[0], r[1], r[3]) for r in s.recorder.rounds],
                         [(self.start, self.second, {"filled": True}), (self.second, self.third, {"filled": True})])

    def test_a_board_nothing_leads_to_records_nothing(self):
        bars = {(0, 0): True, (0, 1): False, (1, 1): False, (1, 3): True}
        s = self.session(self.start, bars)
        s._catch_up(None, self.board(self.third, {(0, 0): 9, (1, 1): 2, (0, 1): 4, (1, 3): 1}))
        self.assertEqual(s.recorder.rounds, [])

    def test_the_panel_caught_while_it_opens(self):
        # Its title band still held other words; the clash had named the cards.
        after = resolve(ROUND3, Move(1, 1), Move(2, 6))
        s = self.session(ROUND3)
        s.observed, s.reader.title = 2, "ALPHA"
        s.reader.clash_cards = lambda image, hands, used: (1, 2)
        s._clash_screen = lambda image: (True, (None, None))
        s.reader.hud = dict(hud(after), our_life=ROUND3.players[0].life, opponent_life=ROUND3.players[1].life)
        s._note_round3_hud(None)
        s.reader.hud = hud(after)
        s._note_round3_hud(None)
        self.assertIsNotNone(s._last_round_lead(None))
        self.assertEqual(s.recorder.rounds[0][:2], (ROUND3, after))

    def test_a_round_three_bid_left_open_is_stored_unread(self):
        after = resolve(ROUND3, Move(1, 1), Move(2, 6))
        s = self.session(ROUND3)
        s._record_round3([(Move(1, 1), Move(2, 6), after), (Move(1, 1), Move(2, 3, True), after)])
        (before, seen, spent, marks), = s.recorder.rounds
        self.assertEqual((before, seen), (ROUND3, after))
        self.assertEqual(marks["unread"], (1,))

    def test_the_clash_screen_settles_a_round_three_bid(self):
        after = resolve(ROUND3, Move(1, 1), Move(2, 6))
        start = tuple(p.life for p in ROUND3.players)
        s = self.session(ROUND3)
        s.reader.round_seen = 4                             # the stake panel of round 4 is open
        s._clash_reads = (ROUND3, [(start, tuple(p.pillz for p in after.players), ((2, True), (7, True)), True)])
        s._record_round3([(Move(1, 1), Move(2, 6), after), (Move(1, 1), Move(2, 3, True), after)])
        (_, _, spent, marks), = s.recorder.rounds
        self.assertEqual((spent[0][1], spent[1][2]), (1, 6))
        self.assertEqual((marks["clash_read"], marks["fury_known"]), ((1,), (False, False)))
        self.assertNotIn("unread", marks)

    def test_clash_titles_that_contradict_their_lead_are_not_used(self):
        s = self.session(ROUND3)
        s.state = State(ROUND3.players, 1, 3, ROUND3.day)
        s._clash_pairs = (s.state, {(1, 2)})
        for led, pair in ((None, (1, 2)), (2, (1, 2)), (1, None)):
            s.observed = led
            self.assertEqual(s._clash_pair(), pair)


class ResultScreenTests(unittest.TestCase):
    def step(self, text):
        reader = Reader({"our_life": 9, "opponent_life": 8, "our_pillz": 8, "opponent_pillz": 7}, text, text)
        reader.board = lambda *a, **k: None
        reader.round_scene = lambda *a: False
        reader.stake_hint = lambda *a: False
        s = VisionSession(reader, execute=False, advisor=True, iterations=10, mode="efc", recorder=Recorder())
        s.state = ROUND3
        return s, s._step(Image.new("RGB", (1318, 744)))

    @unittest.skipUnless(HAVE_OCR, "local OCR not installed")
    def test_battle_log_and_a_name_do_not_ask_for_a_login(self):
        s, answer = self.step("VICTORY PLAY AGAIN BATTLE LOG Inthis")
        self.assertIn("match ended", answer["status"])
        self.assertEqual(s.recorder.results, [("victory", False)])
        from urban_rivals.vision import RecognitionError
        with self.assertRaises(RecognitionError):
            self.step("LOGIN PLAY AS GUEST")

    @unittest.skipUnless(HAVE_OCR, "local OCR not installed")
    def test_the_opponent_left_box_ends_the_match(self):
        s, answer = self.step("OPPONENT LEFT")
        self.assertIn("match ended", answer["status"])
        self.assertEqual(s.recorder.results, [("victory", True)])


@unittest.skipUnless(HAVE_OCR, "local OCR not installed")
class ReadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from urban_rivals.vision import Catalog, LocalOCR
        cls.catalog, cls.ocr = Catalog(allow_star_fallback=True), LocalOCR()

    def reader(self):
        from urban_rivals.vod import AdvisorReader
        return AdvisorReader(ocr=self.ocr, catalog=self.catalog)

    def whole(self, name, corner):
        """A crop put back at its place on an otherwise black board."""
        board = Image.new("RGB", (1318, 744))
        board.paste(Image.open(FRAMES / name).convert("RGB"), corner)
        return board

    def test_bets_that_win_by_little(self):
        # Three 23 Dec labels and the bold x6 that went into the log as 1 pill
        # with Fury, all unread before; then two never to be read: an 8 that
        # is right by too little, and a real 9, which looks like an 8.
        from urban_rivals.bet_label import leaning, read
        with np.load(FIXTURES / "bet_labels_slim.npz") as data:
            windows, numbers = data["windows"], data["numbers"].tolist()
        for window, number in zip(windows, numbers):
            self.assertIn(read(window), (number, None))
            self.assertIn(leaning(window), (number, None))
        self.assertEqual([leaning(w) for w in windows[:3]], numbers[:3])
        self.assertEqual(read(windows[3]), 6)
        self.assertEqual((read(windows[5]), leaning(windows[5])), (None, None))
        self.assertIsNone(leaning(np.zeros((55, 96, 3), np.uint8)))

    def test_a_shimmering_foil_card_is_in_hand(self):
        reader, board = self.reader(), self.whole("crop_foil_in_hand.png", (685, 89))
        self.assertTrue(reader.played_marker(board, reader.CENTERS[2], 1))
        self.assertIsNone(reader.played_pillz(board, reader.CENTERS[2], 1))

    def test_a_raised_title_on_the_reveal_and_behind_the_panel(self):
        plain = Card("Plain", 5, 5, 3, "C")
        hand = (plain, plain, Card("Tortuga", 8, 5, 4, "Piranas"), Card("Ursula", 6, 5, 3, "Piranas"))
        for name, raised in (("crop_raised_on_reveal.png", {2}), ("crop_raised_behind_panel.png", {3})):
            self.assertEqual(self.reader().raised_names(self.whole(name, (659, 37)), hand, (0, 1)), raised, name)

    def test_the_board_under_opponents_turn(self):
        # They left seconds later: round 1 (6 pillz against 5) was not recorded.
        reader = self.reader()
        def show(name):
            reader.capture = Image.open(FRAMES / name).convert("RGB")
            return reader.capture.resize((1318, 744))
        first = reader.board(show("browser_dec26_before_they_left.jpg"), allow_mid_match=True).state
        self.assertEqual((first.round, first.leader), (1, 0))
        kept = (reader.initial_hand, reader._leads_seen, reader.round_seen)
        image = show("browser_dec26_opponents_turn_r2.jpg")
        self.assertIsNone(reader.board(image, first, allow_mid_match=True))     # no advice from it
        self.assertIsNone(reader.opponents_board(image, first, lambda: True))   # a new frame waits
        found = reader.opponents_board(image, first)
        self.assertEqual((found.state.round, found.state.leader, found.observed_card), (2, 1, None))
        self.assertEqual([(p.life, p.pillz, p.used) for p in found.state.players], [(14, 6, (3,)), (8, 7, (3,))])
        self.assertEqual((found.spent[0][3], found.spent[1][3]), (6, 5))
        self.assertEqual((reader.initial_hand, reader._leads_seen, reader.round_seen), kept)
        later = SimpleNamespace(round=2, leader=0)
        self.assertIsNone(reader.opponents_board(image, later))                 # not the round after it

    def test_a_bid_no_label_gave_is_marked_or_left_unread(self):
        from unittest import mock
        reader = self.reader()
        def show(name):
            reader.capture = Image.open(FRAMES / name).convert("RGB")
            return reader.capture.resize((1318, 744))
        first = reader.board(show("browser_dec26_before_they_left.jpg"), allow_mid_match=True).state
        image = show("browser_dec26_opponents_turn_r2.jpg")
        printed = CanvasReader.printed_bet
        # Ours was 6, and nothing else fits. Theirs was 5, or 2 with Fury in a
        # round they lost: only a label that leans to one of them settles it.
        for side, looks_like, bids, inferred, doubtful in (
                (0, None, (6, 5), (0,), ()), (0, 4, (None, 5), (), (0,)),
                (1, None, (6, None), (), ()), (1, 5, (6, 5), (1,), ()), (1, 3, (6, None), (), ())):
            with mock.patch.object(CanvasReader, "printed_bet",
                                   lambda r, i, x, which: None if which == side else printed(r, i, x, which)), \
                    mock.patch.object(CanvasReader, "leaning_bet", lambda r, i, x, which: looks_like):
                found = reader.opponents_board(image, first)
            seen = (found.spent[0][3], found.spent[1][3]), found.inferred, found.doubtful
            self.assertEqual(seen, (bids, inferred, doubtful), (side, looks_like))

    def test_night_on_a_lossless_frame(self):
        # The moon is 185 pixels there and 171 in a saved JPEG; the limit was
        # 180, so live every night of 23-24 Dec 2026 stayed unread.
        self.assertTrue(self.reader()._night_moon(self.whole("crop_night_lossless.png", (1000, 0))))

    def test_both_cards_named_on_the_clash_screen(self):
        plain = Card("Plain", 5, 5, 3, "C")
        ours = (plain, Card("Forty2", 6, 5, 3, "Jungo"), plain, plain)
        theirs = (plain, plain, plain, Card("Skinny Bob Ld", 7, 5, 4, "Rescue"))
        reader, clash = self.reader(), self.whole("crop_clash_titles.png", (118, 115))
        self.assertEqual(reader.clash_cards(clash, (ours, theirs), ((0,), (0,))), (1, 3))
        self.assertIsNone(reader.clash_cards(clash, (ours, theirs), ((1,), (0,))))      # played before
        self.assertIsNone(reader.clash_cards(self.whole("crop_night_lossless.png", (1000, 0)), (ours, theirs), ((), ())))

    def test_a_faint_title_that_spells_a_card_with_these_numbers(self):
        # "OZZY" scored under the limit at every look: 17 s without advice.
        reader = self.reader()
        reader.capture = Image.open(FRAMES / "browser_dec26_faint_ozzy.jpg").convert("RGB")
        board = reader.board(reader.capture.resize((1318, 744)), allow_mid_match=True)
        self.assertEqual([c.name for c in board.state.players[1].hand], ["Esmeralda", "Evil Robin", "Ozzy", "Slash"])
        self.assertEqual((board.state.players[1].hand[2].power, board.state.players[1].hand[2].damage), (4, 1))

    def test_our_lifted_card_over_the_banner_is_not_a_new_round(self):
        # It hid "ROUND 3/4": a round-4 board was made up from the same life
        # and pillz, and rounds 3 and 4 were lost.
        reader = self.reader()
        def show(name):
            reader.capture = Image.open(FRAMES / name).convert("RGB")
            return reader.capture.resize((1318, 744))
        board = reader.board(show("browser_dec26_round3_before_lift.jpg"), allow_mid_match=True).state
        self.assertEqual(board.round, 3)
        self.assertIsNone(reader.board(show("browser_dec26_round3_card_lifted.jpg"), board, allow_mid_match=True))


if __name__ == "__main__":
    unittest.main()
