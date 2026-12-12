"""Rollout policy fitted to recorded real moves (urban_rivals.human_policy)."""
import os
import random
import unittest
from unittest import mock

from urban_rivals import human_policy, planner
from urban_rivals.engine import Card, Player, State

HAND = [{"name": n, "power": p, "damage": 3, "stars": 3, "clan": "X"} for n, p in (("A", 8), ("B", 5), ("C", 6), ("D", 2))]


def row(match, rnd, played, bid, have, we_led, used):
    return {"type": "round", "match": match, "round": rnd, "we_led": we_led, "hands": [HAND, HAND],
            "used": [used, used], "before": [{"life": 12, "pillz": have}, {"life": 12, "pillz": have}],
            "after": [{"life": 12, "pillz": 0}, {"life": 12, "pillz": 0}],
            "played": [0, played], "pillz": [0, bid], "fury": [False, False], "winner": 0}


def habitual_matches(n):
    """Opponents who always play their strongest card left and bid ~half."""
    rows = []
    for m in range(n):
        have = 12
        used = []
        for rnd, card in ((1, 0), (2, 2), (3, 1)):
            bid = have // 2
            rows.append(row(f"m{m}", rnd, card, bid, have, we_led=bool(m % 2), used=list(used)))
            used.append(card)
            have -= bid
    return rows


class HumanPolicyTests(unittest.TestCase):
    def test_share_bins(self):
        self.assertEqual([human_policy.share_bin(k, 10) for k in (0, 1, 2, 3, 5, 9, 10)], [0, 1, 1, 2, 3, 5, 5])
        self.assertEqual(human_policy.bin_bids(10, 1), [1, 2])

    def test_baseline_bid_probabilities_sum_to_one(self):
        for have, left in ((12, 4), (5, 3), (0, 2), (1, 2)):
            self.assertAlmostEqual(sum(human_policy.baseline_bid_probs(have, left)), 1.0)

    def test_fitted_policy_beats_rollouts_on_habitual_players(self):
        result = human_policy.compare(habitual_matches(40))
        self.assertGreater(result["human"]["card"], result["rollout"]["card"])
        self.assertGreater(result["human"]["bid"], result["rollout"]["bid"])
        self.assertEqual(result["human"]["card_moves"], result["human"]["moves"])

    def test_rows_without_used_cards_only_score_round_one_card_choice(self):
        rows = habitual_matches(4)
        for r in rows:
            del r["used"]
        ll = human_policy.log_likelihood(rows, human_policy.fit(rows))
        self.assertEqual((ll["moves"], ll["card_moves"]), (12, 4))

    def test_bid_larger_than_the_pillz_read_is_skipped(self):
        rows = habitual_matches(4)
        misread = row("bad", 2, 1, 6, 5, True, [0])
        self.assertEqual(human_policy.fit(rows + [misread]), human_policy.fit(rows))

    def test_samples_are_legal(self):
        model = human_policy.fit(habitual_matches(10))
        cards = tuple(Card(c["name"], c["power"], c["damage"], c["stars"], c["clan"]) for c in HAND)
        state = State((Player(cards, 12, 7, used=(0,)), Player(cards, 12, 7, used=(0,))), leader=1, round=2, day=True)
        rng = random.Random(1)
        for _ in range(200):
            move = human_policy.sample(model, rng, state, 1)
            self.assertIn(move.card, (1, 2, 3))
            self.assertLessEqual(move.pillz + 3 * move.fury, 7)

    def test_bids_only_model_keeps_default_card_choice(self):
        model = human_policy.bids_only(human_policy.fit(habitual_matches(10)))
        self.assertEqual(human_policy.card_probs(model, None, [1, 2, 3], 3), [1 / 3] * 3)
        rows = habitual_matches(10)
        ll, base = human_policy.log_likelihood(rows, model), human_policy.log_likelihood(rows)
        self.assertAlmostEqual(ll["card"], base["card"])
        self.assertGreater(ll["bid"], base["bid"])
        cards = tuple(Card(c["name"], c["power"], c["damage"], c["stars"], c["clan"]) for c in HAND)
        state = State((Player(cards, 12, 7, used=(0,)), Player(cards, 12, 7, used=(0,))), leader=1, round=2, day=True)
        rng = random.Random(2)
        self.assertEqual({human_policy.sample(model, rng, state, 1).card for _ in range(200)}, {1, 2, 3})

    def test_planner_uses_it_only_when_enabled(self):
        planner._HUMAN_POLICY.clear()
        with mock.patch.dict(os.environ, {"UR_AGENT_ROLLOUT": ""}):
            self.assertIsNone(planner._human_policy())
        planner._HUMAN_POLICY.clear()
        with mock.patch.dict(os.environ, {"UR_AGENT_ROLLOUT": "human"}), \
                mock.patch.object(human_policy, "load", return_value={"fury": 0}):
            self.assertEqual(planner._human_policy(), {"fury": 0})
        planner._HUMAN_POLICY.clear()


if __name__ == "__main__":
    unittest.main()
