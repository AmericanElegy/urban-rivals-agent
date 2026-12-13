import unittest
from unittest import mock

from urban_rivals import real_check

# Round 1 of a recorded video match (the engine replays it: replays=True).
ROW = __import__("json").loads(r"""{"type": "round", "match": "m1", "mode": "efc", "round": 1, "we_led": true, "day": true, "hands": [[{"name": "Felynn", "power": 8, "damage": 4, "stars": 3, "clan": "Jungo"}, {"name": "Jean", "power": 8, "damage": 1, "stars": 2, "clan": "Jungo"}, {"name": "C-Ortez", "power": 8, "damage": 8, "stars": 5, "clan": "Vortex"}, {"name": "X-0DUS", "power": 7, "damage": 6, "stars": 4, "clan": "Vortex"}], [{"name": "Peeler", "power": 7, "damage": 6, "stars": 4, "clan": "Junkz"}, {"name": "Romana Cr", "power": 7, "damage": 4, "stars": 3, "clan": "Junkz"}, {"name": "Travis Ld", "power": 8, "damage": 3, "stars": 3, "clan": "Junkz"}, {"name": "Veenyle Cr", "power": 6, "damage": 1, "stars": 2, "clan": "Junkz"}]], "used": [[], []], "before": [{"life": 14, "pillz": 12}, {"life": 14, "pillz": 12}], "after": [{"life": 14, "pillz": 5, "last_won": true}, {"life": 8, "pillz": 9, "last_won": false}], "played": [3, 1], "pillz": [7, 3], "fury": [false, false], "winner": 0, "replays": true}""")


class RealCheckTests(unittest.TestCase):
    def test_rebuilds_replayed_rounds_only(self):
        unverified = dict(ROW, match="m2", replays=False)
        boards = real_check.boards([ROW, unverified])
        self.assertEqual(len(boards), 1)
        row, state = boards[0]
        self.assertEqual((state.leader, state.round), (0, 1))
        self.assertEqual([(p.life, p.pillz) for p in state.players], [(14, 12), (14, 12)])
        self.assertEqual(state.players[1].hand[0].name, "Peeler")

    def test_later_rounds_keep_the_start_and_running_effects(self):
        # "Per life lost" counts from round 1, and a Poison still runs.
        poison = {"kind": "poison", "slot": "poison", "life": -1, "pillz": 0, "minimum": 3, "maximum": 10000, "owner": 1}
        second = dict(ROW, round=2, we_led=False, used=[[3], [1]], played=[0, 0],
                      before=[dict(ROW["after"][0], effects=[poison]), ROW["after"][1]])
        _, state = real_check.boards([ROW, second])[1]
        self.assertEqual([(p.life, p.start_life, p.start_pillz) for p in state.players], [(14, 14, 12), (8, 14, 12)])
        self.assertEqual([len(p.effects) for p in state.players], [1, 0])

    def test_scores_agreement_against_the_real_moves(self):
        # The planner "picks" card 3 for both sides: our real card was 3 (won
        # the round), theirs was 1.
        view = lambda state, side, observed: ({3: 1.0}, 5.0, 3)
        with mock.patch.object(real_check, "advisor_view", view):
            out = real_check.check([ROW], {"m1": "victory"})
        self.assertEqual(out["by"]["all"]["moves"], 2)
        self.assertEqual(out["by"]["all"]["card_agreement"], .5)
        self.assertEqual(out["by"]["all"]["random_agreement"], .25)
        self.assertEqual(out["by"]["all"]["mean_bid_gap"], 2.0)   # |5-7| and |5-3|
        self.assertEqual(out["round_win_when_card_agreed"], {"rounds": 1, "won": 1.0})
        self.assertEqual(out["round_win_when_card_differed"], {"rounds": 1, "won": 0.0})
        self.assertEqual(out["video_player_match_wins"], {"mostly agreed": {"matches": 1, "won": 1.0}})


if __name__ == "__main__":
    unittest.main()
