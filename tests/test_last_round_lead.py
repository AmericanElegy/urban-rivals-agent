import unittest

from urban_rivals.engine import Card, Move, Player, State, resolve
from urban_rivals.vision import VisionSession


def card(name, power, damage):
    return Card(name=name, power=power, damage=damage, stars=3, clan="Test")


OURS = (card("Alpha", 6, 3), card("Bravo", 8, 2), card("Charlie", 5, 4), card("Delta", 7, 5))
THEIRS = (card("Echo", 6, 4), card("Foxtrot", 7, 3), card("Golf", 5, 5), card("Hotel", 8, 2))
# After round 2: our Alpha and Delta, their Echo and Hotel are played; they lead round 3.
ROUND3 = State((Player(OURS, 9, 8, (0, 3)), Player(THEIRS, 8, 7, (0, 3))), leader=1, round=3, day=True)


class Reader:
    def __init__(self, hud, title, raised=""):
        self.hud, self.title, self.raised = hud, title, raised

    def read_resources(self, image):
        return dict(self.hud)

    def text(self, image, box, minimum=.8):
        # The raised card's title band, above the panel.
        return self.raised if box[1] < .08 else self.title


class Recorder:
    def __init__(self):
        self.rounds = []

    def round(self, match_id, mode, before, after, spent, **marks):
        self.rounds.append((before, after, spent, marks))
        return {}


class LastRoundLeadTests(unittest.TestCase):
    def setUp(self):
        # Round 3 as it happened: our Bravo with 1 pill against their Golf with 6.
        self.after = resolve(ROUND3, Move(1, 1), Move(2, 6))
        self.assertEqual((self.after.round, self.after.leader), (4, 0))
        p0, p1 = self.after.players
        self.free = {"our_life": p0.life, "opponent_life": p1.life,
                     "opponent_pillz": p1.pillz, "our_pillz": p0.pillz}

    def session(self, hud, title="CHARLIE"):
        s = VisionSession(Reader(hud, title), execute=False, advisor=True, iterations=10, mode="efc")
        s.state = ROUND3
        s.observed = 2       # their round-3 lead (Golf), read on the round-3 board
        return s

    def test_round_4_bid_is_advised_from_the_stake_panel(self):
        # Leading round 4 with one card, the game opens the stake panel at
        # once; its HUD already has our stake (here 4) taken off.
        panel = dict(self.free, our_pillz=self.free["our_pillz"] - 4)
        s = self.session(panel)
        s.reader.hud = self.free          # a frame before the panel opened
        s._note_round3_hud(None)
        s.reader.hud = panel
        result = s._last_round_lead(None)
        self.assertIsNotNone(result)
        self.assertEqual(result["round"], 4)
        rec = result["recommendation"]
        self.assertEqual(OURS[rec["card_index"]].name, "Charlie")
        self.assertLessEqual(rec["pillz"] + 3 * rec["fury"], self.free["our_pillz"])

    def test_the_panel_of_round_3_is_not_taken_for_round_4(self):
        # Live, 28 Dec 2026: the numbers fitted a round 3 of 0 bets.
        for label, advised in (("ROUND 3/4", False), ("ROUND 4/4", True), ("", True)):
            s = self.session(self.free)
            s._note_round3_hud(None)
            read = s.reader.text
            s.reader.text = lambda image, box, minimum=.8: label if box == s.PANEL_ROUND else read(image, box, minimum)
            self.assertEqual(s._last_round_lead(None) is not None, advised, label)

    def test_no_advice_when_our_pillz_before_the_stake_are_unknown(self):
        panel = dict(self.free, our_pillz=0)
        self.assertIsNone(self.session(panel)._last_round_lead(None))

    def test_no_advice_when_the_panel_names_another_card(self):
        s = self.session(self.free, title="ALPHA")
        s._note_round3_hud(None)
        self.assertIsNone(s._last_round_lead(None))

    def test_no_advice_while_their_round_3_card_is_unknown(self):
        # Without their lead card, Foxtrot or Golf both fit the HUD and leave
        # different last rounds: no advice rather than a guess.
        s = self.session(self.free)
        s.observed = None
        s._note_round3_hud(None)
        self.assertIsNone(s._last_round_lead(None))

    def reveal(self, s, raised):
        # The round-3 reveal: both cards raised, lives still the board's.
        p0, p1 = ROUND3.players
        s.reader.hud, s.reader.raised = dict(self.free, our_life=p0.life, opponent_life=p1.life), raised
        s._note_round3_hud(None)
        s.reader.hud, s.reader.raised = self.free, ""
        s._note_round3_hud(None)

    def test_their_round_3_card_raised_on_the_reveal_settles_the_board(self):
        # Live, 21 Dec 2026: Cesare raised on the reveal; the HUD alone fitted two boards.
        s = self.session(self.free)
        s.observed = None
        self.reveal(s, "GOLF")
        result = s._last_round_lead(None)
        self.assertIsNotNone(result)
        self.assertEqual(len(s._lead_boards[1]), 1)
        self.assertEqual(OURS[result["recommendation"]["card_index"]].name, "Charlie")

    def test_a_reveal_naming_a_card_already_played_settles_nothing(self):
        s = self.session(self.free)
        s.observed = None
        self.reveal(s, "ECHO")
        self.assertIsNone(s._last_round_lead(None))

    def test_only_after_a_round_3_board(self):
        s = self.session(self.free)
        s.state = None
        self.assertIsNone(s._last_round_lead(None))


# The same hands, but we lead round 3, so they lead round 4 (live, 16 Dec 2026).
WE_LEAD = State((Player(OURS, 9, 8, (0, 3)), Player(THEIRS, 8, 7, (0, 3))), leader=0, round=3, day=True)


class TheyLeadRoundFourTests(unittest.TestCase):
    def setUp(self):
        # Round 3: our Bravo with 1 pill, their Foxtrot with 3; Golf is left.
        self.after = resolve(WE_LEAD, Move(1, 1), Move(1, 3))
        self.assertEqual((self.after.round, self.after.leader), (4, 1))
        p0, p1 = self.after.players
        self.hud = {"our_life": p0.life, "opponent_life": p1.life,
                    "opponent_pillz": p1.pillz, "our_pillz": p0.pillz}

    def session(self, raised):
        s = VisionSession(Reader(self.hud, "CHARLIE", raised), execute=False, advisor=True,
                          iterations=10, mode="efc", recorder=Recorder())
        s.state = WE_LEAD
        s._note_round3_hud(None)
        return s

    def test_their_raised_last_card_is_their_lead(self):
        s = self.session("GOLF")
        result = s._last_round_lead(None)
        self.assertIsNotNone(result)
        self.assertEqual(result["round"], 4)
        self.assertEqual(result["board"]["leader"], 1)
        self.assertEqual(result["board"]["observed"], 2)          # Golf
        self.assertEqual(OURS[result["recommendation"]["card_index"]].name, "Charlie")

    def test_round_3_is_recorded_once_when_it_is_the_only_fit(self):
        s = self.session("GOLF")
        s._last_round_lead(None)
        s.reader.title = "CHARLIE "                # a new reading, past the cache
        s._last_round_lead(None)
        self.assertEqual(len(s.recorder.rounds), 1)
        before, after, spent, marks = s.recorder.rounds[0]
        self.assertEqual(after, self.after)
        self.assertEqual((spent[0][1], spent[1][1]), (1, 3))
        self.assertTrue(marks["filled"])

    def test_no_advice_when_the_raised_card_contradicts_the_hud(self):
        # Foxtrot raised would mean Golf played round 3, which the HUD rules out.
        self.assertIsNone(self.session("FOXTROT")._last_round_lead(None))


if __name__ == "__main__":
    unittest.main()
