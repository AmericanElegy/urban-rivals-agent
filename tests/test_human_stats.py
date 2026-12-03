"""Bid summary over recorded round rows (urban_rivals.human_stats)."""
import unittest

from urban_rivals.human_stats import report, summarize


def row(rnd, pillz, before, fury=(False, False), we_led=True, played=(0, 0), match="m"):
    hand = [{"name": n, "power": p, "damage": 3, "stars": 3, "clan": "X"} for n, p in (("A", 8), ("B", 5), ("C", 6), ("D", 2))]
    return {"type": "round", "match": match, "round": rnd, "we_led": we_led, "hands": [hand, hand],
            "before": [{"life": 12, "pillz": before[0]}, {"life": 12, "pillz": before[1]}],
            "after": [{"life": 12, "pillz": 0}, {"life": 12, "pillz": 0}],
            "played": list(played), "pillz": list(pillz), "fury": list(fury), "winner": 0}


class HumanStatsTests(unittest.TestCase):
    def test_opponent_bids_by_round_and_role(self):
        rows = [row(1, (5, 3), (12, 12), we_led=True, played=(0, 1)),
                row(2, (2, 9), (7, 9), fury=(False, None), we_led=False, played=(1, 0), match="n"),
                {"type": "result", "match": "m", "result": "victory"},
                row(1, (4, None), (12, 12))]          # opponent bid unread: skipped
        s = summarize(rows, side=1)
        self.assertEqual((s["rows"], s["matches"]), (2, 2))
        self.assertEqual(s["bid_by_round"], {1: 3, 2: 9})
        self.assertEqual(s["share_by_round"], {1: .25, 2: 1.0})
        # The opponent follows when we lead.
        self.assertEqual((s["bid_leading"], s["bid_following"]), (9, 3))
        self.assertEqual(s["fury"], {"no": 1, "unknown": 1})
        self.assertEqual(s["all_in"], 1)
        self.assertEqual(s["played_strongest"], 1)      # card 0 (power 8) once
        self.assertIn("Opponents (real players): 2 rounds from 2 matches", report(rows))

    def test_no_rows(self):
        self.assertEqual(summarize([]), {"rows": 0, "matches": 0})
        self.assertIn("0 rounds", report([]))


if __name__ == "__main__":
    unittest.main()
