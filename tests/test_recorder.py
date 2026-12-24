from dataclasses import replace
import json
import tempfile
import unittest
from pathlib import Path

from urban_rivals.engine import Card, Move, Player, State, parse_effect, resolve
from urban_rivals.recorder import MatchRecorder, infer_fury, load_rounds, row_effects
from urban_rivals.vision import Board, VisionSession


def card(name, power, damage, clan="X"):
    return Card(name, power, damage, 3, clan, (), ())


OURS = (card("A", 7, 4), card("B", 6, 3), card("C", 8, 2), card("D", 5, 5))
THEIRS = (card("E", 6, 4, "Y"), card("F", 7, 3, "Y"), card("G", 5, 5, "Y"), card("H", 8, 2, "Y"))
START = State((Player(OURS, 12, 12), Player(THEIRS, 12, 12)), leader=0, day=True)


class RecorderTests(unittest.TestCase):
    def test_round_entry_and_fury_inference(self):
        after = resolve(START, Move(0, 3), Move(2, 4, True))       # they bid 4 + Fury
        spent = ((3, None, None, None), (None, None, 4, None))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "matches.jsonl")
            entry = rec.round("m1", "efc", START, after, spent)
            rec.finish("m1", "efc", "victory")
            rows = load_rounds(Path(d) / "matches.jsonl")
            lines = (Path(d) / "matches.jsonl").read_text().splitlines()
        self.assertEqual(entry["played"], [0, 2])
        self.assertEqual(entry["pillz"], [3, 4])
        self.assertEqual(entry["fury"], [False, True])
        self.assertEqual(entry["winner"], 0)                       # 7*4=28 beats 5*5=25
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(lines[-1])["result"], "victory")

    def test_an_unread_bid_of_a_rebuilt_final_round_is_never_inferred(self):
        # The engine's own `after` would name the bid it was built with; the
        # bid the readings left open must stay unknown (live, 21 Dec 2026).
        after = resolve(START, Move(0, 3), Move(2, 1))
        spent = ((3, None, None, None), (None, None, None, None))
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round(
                "m1", "efc", START, after, spent, final=True, fury_known=(False, False), unread=(1,))
        self.assertEqual((entry["pillz"], entry["fury"]), ([3, None], [False, False]))
        self.assertEqual([p["pillz"] for p in entry["after"]], [after.players[0].pillz, None])
        self.assertEqual([p["life"] for p in entry["after"]], [p.life for p in after.players])
        self.assertNotIn("bid_inferred", entry)
        self.assertTrue(entry["final"])

    def test_running_poison_is_kept_in_the_row(self):
        # The board never shows a running Poison; the row must keep it so the
        # next round can be replayed.
        poisoner = Card("P", 8, 2, 3, "X", parse_effect("Poison 2, Min 3"), ())
        start = State((Player((poisoner,) + OURS[1:], 12, 12), Player(THEIRS, 12, 12)), leader=0, day=True)
        after = resolve(start, Move(0, 5), Move(0, 0))
        self.assertTrue(after.players[1].effects)
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round("m1", "efc", start, after, ((5, None, None, None), (0, None, None, None)))
            row = json.loads((Path(d) / "m.jsonl").read_text().splitlines()[0])
        self.assertNotIn("effects", entry["before"][1])
        self.assertEqual(row_effects(row["after"][1]), after.players[1].effects)
        self.assertEqual(row_effects(row["after"][0]), ())

    def test_previous_round_winner_is_kept_in_the_row(self):
        # Revenge/Confidence depend on the previous round, which the board doesn't show.
        start = replace(START, players=(replace(START.players[0], last_won=False),
                                        replace(START.players[1], last_won=True)))
        after = resolve(start, Move(0, 3), Move(2, 1))
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round("m1", "efc", start, after, ((3, None, None, None), (1, None, None, None)))
        self.assertEqual([p["last_won"] for p in entry["before"]], [False, True])
        self.assertEqual([p.get("last_won") for p in entry["after"]], [after.players[0].last_won, after.players[1].last_won])

    def test_day_inferred_only_when_one_of_day_or_night_fits(self):
        # Clock not read (older client): a Day card's result pins it down.
        sun = Card("S", 4, 3, 3, "X", parse_effect("Day: Power +5"), ())
        start = State((Player((sun,) + OURS[1:], 12, 12), Player(THEIRS, 12, 12)), leader=0)
        spent = ((2, None, None, None), (3, None, None, None))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            day = rec.round("m1", "vod", start, resolve(replace(start, day=True), Move(0, 2), Move(0, 3)), spent)
            night = rec.round("m2", "vod", start, resolve(replace(start, day=False), Move(0, 2), Move(0, 3)), spent)
            plain = rec.round("m3", "vod", START, resolve(START, Move(0, 3), Move(2, 1)), ((3, None, None, None), (None, None, 1, None)))
        self.assertEqual((day["day"], day["day_inferred"]), (True, True))     # 9*3=27 beats 6*4=24
        self.assertEqual((night["day"], night["day_inferred"]), (False, True))  # 4*3=12 loses
        self.assertNotIn("day_inferred", plain)

    def test_row_says_whether_the_engine_replays_it(self):
        after = resolve(START, Move(0, 3), Move(2, 1))
        # 12 life read as 14: no confusable digit explains it.
        misread = replace(after, players=(replace(after.players[0], life=14), after.players[1]))
        spent = ((3, None, None, None), (None, None, 1, None))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            self.assertIs(rec.round("m1", "vod", START, after, spent)["replays"], True)
            self.assertIs(rec.round("m2", "vod", START, misread, spent)["replays"], False)
            self.assertIsNone(rec.round("m3", "vod", START, after, ((None,) * 4, (None,) * 4))["replays"])

    def test_one_unread_bid_inferred_when_only_one_replays(self):
        # Live, 17 Dec 2026: the opponent's "x6" badge was not read.
        after = resolve(START, Move(0, 3), Move(2, 5))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            theirs = rec.round("m1", "vod", START, after, ((3, None, None, None), (None,) * 4))
            ours = rec.round("m2", "vod", START, after, ((None,) * 4, (None, None, 5, None)))
            read = rec.round("m3", "vod", START, after, ((3, None, None, None), (None, None, 5, None)))
        self.assertEqual((theirs["pillz"], theirs["bid_inferred"], theirs["replays"]), ([3, 5], 1, True))
        # Ours: 0 with Fury leaves the same pillz and still loses, so not ours.
        self.assertEqual(ours["pillz"], [None, 5])
        self.assertNotIn("bid_inferred", ours)
        self.assertNotIn("bid_inferred", read)

    def test_bids_the_board_reader_worked_out_are_marked(self):
        after = resolve(START, Move(0, 3), Move(2, 5))
        spent = ((3, None, None, None), (None, None, 5, None))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            one = rec.round("m1", "vod", START, after, spent, inferred=(1,))
            both = rec.round("m2", "vod", START, after, spent, inferred=(0, 1))
            # A label that contradicts the only fit: that bid stays unread.
            doubted = rec.round("m3", "vod", START, after, ((3, None, None, None), (None,) * 4), unread=(1,))
        self.assertEqual((one["pillz"], one["bid_inferred"], both["bid_inferred"]), ([3, 5], 1, [0, 1]))
        self.assertEqual((doubted["pillz"], doubted["after"][1]["pillz"]), ([3, None], after.players[1].pillz))
        self.assertNotIn("bid_inferred", doubted)

    def test_confusable_digit_corrected_when_one_swap_replays(self):
        # A starting "12" read "17" (seen on video): only 7->2 replays the round.
        after = resolve(START, Move(0, 0), Move(3, 5))                   # they win: life stays 12
        misread = replace(after, players=(after.players[0], replace(after.players[1], life=17)))
        spent = ((0, None, None, None), (None, None, None, 5))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            entry = rec.round("m1", "vod", START, misread, spent)
            clean = rec.round("m2", "vod", START, after, spent)
        self.assertEqual(entry["after"][1]["life"], 12)
        self.assertEqual(entry["corrected"], {"field": "after[1].life", "read": 17, "used": 12})
        self.assertIs(entry["replays"], True)
        self.assertNotIn("corrected", clean)

    def test_pillz_read_right_is_not_swapped_to_suit_the_engine(self):
        # Porcusite gave 5 pillz back on video (3 -> 8) but not in today's card
        # list. The 8 was read right: "8" -> "3" must not be assumed.
        after = resolve(START, Move(0, 9), Move(2, 1))                   # 3 left
        shown = replace(after, players=(replace(after.players[0], pillz=8), after.players[1]))
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round(
                "m1", "vod", START, shown, ((9, None, None, None), (None, None, 1, None)), pillz_seen=())
        self.assertEqual((entry["after"][0]["pillz"], entry["replays"]), (8, False))
        self.assertNotIn("corrected", entry)

    def test_small_missing_pillz_is_not_taken_for_a_bet(self):
        # An ability or a changed card takes 1-2 pillz too: such a gap is a bet
        # only when we lead next and the fuller count was on the HUD.
        theirs_lead = replace(START, leader=1)
        for start, seen, put_back in ((theirs_lead, {9}, True), (theirs_lead, (), False), (START, {9}, False)):
            after = resolve(start, Move(0, 3), Move(2, 1))               # 9 left
            short = replace(after, players=(replace(after.players[0], pillz=8), after.players[1]))
            with tempfile.TemporaryDirectory() as d:
                entry = MatchRecorder(Path(d) / "m.jsonl").round(
                    "m1", "vod", start, short, ((3, None, None, None), (None, None, 1, None)), pillz_seen=seen)
            self.assertEqual(("corrected" in entry, entry["after"][0]["pillz"]), (put_back, 9 if put_back else 8))

    def test_misread_bid_badge_corrected(self):
        # Badge "x8" (bid 7) read "x3", "x6" read "x5", "x11" read "x1".
        for bid, read in ((7, 2), (5, 4), (10, 0)):
            after = resolve(START, Move(0, 1), Move(2, bid))
            with tempfile.TemporaryDirectory() as d:
                entry = MatchRecorder(Path(d) / "m.jsonl").round("m1", "vod", START, after, ((1, None, None, None), (None, None, read, None)))
            self.assertEqual(entry["pillz"], [1, bid])
            self.assertEqual(entry["corrected"], {"field": "bid[1]", "read": read, "used": bid})
        # "x2" is read reliably: a bid of 2 that would fit is not assumed.
        after = resolve(START, Move(0, 6), Move(2, 2))
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round("m1", "vod", START, after, ((6, None, None, None), (None, None, 1, None)))
        self.assertEqual((entry["pillz"], entry["replays"]), ([6, 1], False))

    def test_poison_from_a_misread_bid_is_dropped_with_it(self):
        # Video, 13 Dec 2026: our bid 7 was first read as 2, so the Poison of
        # the card we beat seemed to be running, in this row and the next.
        poisoner = Card("P", 7, 2, 3, "Y", (), parse_effect("Poison 2, Min 3"))
        start = State((Player(OURS, 14, 12), Player((poisoner,) + THEIRS[1:], 14, 12)), leader=0, day=True)
        seen = resolve(start, Move(0, 7), Move(0, 6))
        poison = resolve(start, Move(0, 2), Move(0, 6)).players[0].effects
        self.assertTrue(poison and not seen.players[0].effects)
        wrong = replace(seen, players=(replace(seen.players[0], effects=poison), seen.players[1]))
        with tempfile.TemporaryDirectory() as d:
            rec = MatchRecorder(Path(d) / "m.jsonl")
            first = rec.round("m1", "vod", start, wrong, ((2, None, None, None), (6, None, None, None)))
            later = resolve(seen, Move(1, 1), Move(2, 0))
            later = replace(later, players=(replace(later.players[0], effects=poison), later.players[1]))
            second = rec.round("m1", "vod", wrong, later, ((7, 1, None, None), (6, None, 0, None)))
        self.assertEqual(first["corrected"]["used"], 7)
        self.assertNotIn("effects", first["after"][0])
        self.assertNotIn("effects", second["before"][0])
        self.assertIs(second["replays"], True)

    def test_bet_added_back_when_before_was_read_after_it(self):
        after = resolve(START, Move(0, 7), Move(2, 1))
        early = replace(START, players=(replace(START.players[0], pillz=5), START.players[1]))   # 12 - 7
        with tempfile.TemporaryDirectory() as d:
            entry = MatchRecorder(Path(d) / "m.jsonl").round("m1", "vod", early, after, ((7, None, None, None), (None, None, 1, None)))
        self.assertEqual(entry["before"][0]["pillz"], 12)
        self.assertEqual(entry["corrected"], {"field": "before[0].pillz", "read": 5, "used": 12})

    def test_unknown_fury_when_life_does_not_pin_it(self):
        # The loser's Fury never shows in life/pillz beyond its cost, so the
        # cost alone identifies it; without a pillz read nothing is inferred.
        after = resolve(START, Move(0, 3), Move(2, 1))
        self.assertEqual(infer_fury(START, Move(0, 3), Move(2, 1), after), (False, False))

    def test_session_records_each_round_transition(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        boards = iter([Board(START, None, 60, ((None,) * 4, (None,) * 4)),
                       Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))])

        class Reader:
            CENTERS = (.221, .406, .591, .776)
            def text(self, image, box, minimum=.85):
                return "ROUND YOUR TURN"
            def board(self, image, previous=None, submitted=None, allow_mid_match=False):
                return next(boards)

        class Recorder:
            def __init__(self):
                self.rounds, self.finished = [], []
            def round(self, *args):
                self.rounds.append(args)
            def finish(self, *args):
                self.finished.append(args)

        rec = Recorder()
        session = VisionSession(Reader(), execute=False, advisor=True, iterations=10, recorder=rec)
        session.step(None)
        session.step(None)
        self.assertEqual(len(rec.rounds), 1)
        self.assertEqual(rec.rounds[0][3].round, 2)


if __name__ == "__main__":
    unittest.main()
