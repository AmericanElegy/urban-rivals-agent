"""Notes on opponents met before, and the last round's bet."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from urban_rivals.engine import Card, Move, Player, State, parse_effect
from urban_rivals.mode_policy import best_last_bet
from urban_rivals.players import PlayerBook, name_key, same_player, usual
from urban_rivals.vision import VisionSession

OURS = tuple(Card(n, 7, 4, 3, "A") for n in ("Alfa", "Bravo", "Charlie", "Delta"))
THEIRS = tuple(Card(n, 7, 4, 3, "B") for n in ("Echo", "Foxtrot", "Golf", "Hotel"))


def row(match, round_no, we_led, card, bid, fury=False, **more):
    hands = [[{"name": c.name} for c in h] for h in (OURS, THEIRS)]
    return {"type": "round", "match": match, "mode": more.pop("mode", "efc"), "round": round_no, "we_led": we_led, "hands": hands,
            "played": [0, card], "pillz": [1, bid], "fury": [False, fury],
            "before": [{"life": 14, "pillz": 12}, {"life": 14, "pillz": 12}], **more}


class PlayerBookTests(unittest.TestCase):
    def book(self, *rows):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        (Path(folder.name) / "matches.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return PlayerBook(folder.name)

    def state(self, leader):
        return State((Player(OURS, 14, 12), Player(THEIRS, 14, 12)), leader=leader, round=1, day=True)

    def test_what_they_usually_bet_on_the_card_and_in_the_turn(self):
        book = self.book(row("m1", 1, False, 0, 4), row("m1", 2, True, 1, 0), {"type": "result", "match": "m1", "result": "defeat"},
                         row("m2", 1, False, 0, 6, True), {"type": "result", "match": "m2", "result": "victory"},
                         row("m3", 1, False, 0, 5), {"type": "result", "match": "m3", "result": "draw"},
                         row("other", 1, False, 0, 9))
        for m, name in (("m1", "N0V4"), ("m2", "NOV4"), ("m3", "n0v4"), ("other", "Somebody")):
            book.note(m, name, "Club")
        self.assertEqual(book.about("N0V4", "Club", self.state(1), 0)["lines"],
                         ["Met 3 times before: you won 1, lost 1, drew 1",
                          "Echo: usually about 5 (4, 6 + Fury, 5)",
                          "Round 1, leading: usually about 5 (4, 6 + Fury, 5)"])
        # We lead: every card they may answer with, and their answers.
        self.assertEqual(book.about("N0V4", "Club", self.state(0))["lines"][1:],
                         ["Echo: usually about 5 (4, 6 + Fury, 5)", "Foxtrot: bet 0 last time"])
        self.assertIsNone(book.about("Stranger", "Club", self.state(1), 0))
        self.assertEqual(book.history("N0V4", "Club", but="m3")["met"], 2)          # not the match under way
        # A round logged meanwhile must not make the advice wait for a new reading.
        with mock.patch.object(PlayerBook, "_lines", side_effect=AssertionError):
            book.rounds_path.write_text("", encoding="utf-8")
            self.assertEqual(book.history("N0V4", "Club")["met"], 3)

    def test_a_streamer_is_known_from_their_videos(self):
        videos = [row(f"v{i}", 1, True, 2, 3, source="Mini__Macho - A video") for i in range(3)]
        lines = self.book(*videos).about("MINI MACHO", "", self.state(1), 0)["lines"]
        self.assertEqual(lines[0], "3 rounds seen in their videos")
        self.assertEqual(lines[1], "Round 1, leading: usually about 1 (1, 1, 1)")   # their own side of the video

    def test_the_games_own_ai_is_not_a_player_met(self):
        book = self.book(row("ai", 1, False, 0, 4, mode="training"), row("m1", 1, False, 0, 6))
        for m in ("ai", "m1"):
            book.note(m, "N0V4", "Club")
        self.assertEqual(book.history("N0V4", "Club")["met"], 1)

    def test_names(self):
        self.assertEqual(name_key("DEMO-(A B C)"), name_key("demo (abc)"))
        self.assertTrue(same_player(("E5XAMPLE", "The Club"), ("5XAMPLE", "The Club")))
        self.assertFalse(same_player(("E5XAMPLE", "The Club"), ("5XAMPLE", "Elsewhere")))
        self.assertFalse(same_player(("Demu", ""), ("Demi", "")))
        self.assertIsNone(self.book().about("★", "", self.state(1), 0))
        self.assertEqual(usual([(3, False), (0, False)]), "bet 3, 0")


class SessionNoteTests(unittest.TestCase):
    def session(self, *names):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        seen = list(names)
        s = VisionSession(SimpleNamespace(opponent_name=lambda image: seen.pop(0)), advisor=True, mode="efc",
                          players=PlayerBook(folder.name))
        s.state = State((Player(OURS, 14, 12), Player(THEIRS, 14, 12)), leader=0, round=1, day=True)
        return s

    def test_two_frames_must_agree_on_the_name(self):
        s = self.session(None, ("PLAYER", ""), ("PLAYER7Z", ""), ("PLAYER7Z", ""), ("never asked", ""))
        for _ in range(6):
            s.note_opponent(None)
        self.assertEqual([r["name"] for r in s.players._lines(s.players.names_path)], ["PLAYER7Z"])
        first = s.session_id
        advice = {"status": "x", "recommendation": {"pillz": 2}}
        self.assertEqual(s._with_rival(advice), advice)                 # a stranger: no note
        s.session_id = "another match"
        self.assertEqual(s._with_rival(advice)["recommendation"]["rival"]["lines"], ["Met 1 time before: you won 0, lost 0"])
        self.assertNotIn("rival", advice["recommendation"])
        self.assertNotEqual(first, s.session_id)

    def test_no_note_is_kept_on_the_games_ai(self):
        s = self.session()          # a name asked for would raise
        s._versus_ai = True
        s.note_opponent(None)
        self.assertEqual(list(s.players._lines(s.players.names_path)), [])
        s._next_match()
        self.assertFalse(s._versus_ai)

    def test_a_note_never_costs_the_advice(self):
        s = self.session()
        s._rival = ("PLAYER7Z", "")
        s.players = SimpleNamespace(about=lambda *a, **k: 1 / 0)
        advice = {"status": "x", "recommendation": {"pillz": 2}}
        self.assertEqual(s._with_rival(advice), advice)


class LastBetTests(unittest.TestCase):
    """Live, 26 Dec 2026: C-Ortez 5 + Fury against Saitamurai, 4 life to 10."""

    def setUp(self):
        ortez = Card("C-Ortez", 8, 8, 5, "V")
        sai = Card("Saitamurai", 7, 5, 4, "F", ability=parse_effect("-5 Opp Power And Damage, Min 5"),
                   bonus=parse_effect("Damage +2"))
        self.state = State((Player(OURS[:3] + (ortez,), 4, 10, (0, 1, 2)),
                            Player(THEIRS[:1] + (sai,) + THEIRS[2:], 10, 6, (0, 2, 3))), leader=0, round=4, day=True)

    def test_a_bet_that_also_beats_more_replies_is_taken(self):
        self.assertEqual(best_last_bet(self.state, 0, Move(3, 5, True), None), Move(3, 7, True))
        self.assertEqual(best_last_bet(self.state, 0, Move(3, 7, True), None), Move(3, 7, True))

    def test_earlier_rounds_keep_the_solvers_bet(self):
        early = State((Player(OURS, 14, 12), Player(THEIRS, 14, 12)), leader=0, round=1, day=True)
        self.assertEqual(best_last_bet(early, 0, Move(1, 3), None), Move(1, 3))


if __name__ == "__main__":
    unittest.main()
