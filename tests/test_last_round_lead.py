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
    def __init__(self, hud, title):
        self.hud, self.title = hud, title

    def read_resources(self, image):
        return dict(self.hud)

    def text(self, image, box, minimum=.8):
        return self.title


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

    def test_only_after_a_round_3_board(self):
        s = self.session(self.free)
        s.state = None
        self.assertIsNone(s._last_round_lead(None))


if __name__ == "__main__":
    unittest.main()
