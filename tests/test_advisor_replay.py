import unittest

from urban_rivals.advisor_replay import diff, match_frames


def line(frame, rnd=None, run="r", status="Advisor: ..."):
    entry = {"frame": frame, "run_id": run, "status": status}
    if rnd is not None:
        entry["round"] = rnd
    return entry


class MatchFramesTests(unittest.TestCase):
    def test_starts_after_the_previous_matchs_later_round(self):
        readings = [line("a", 3), line("b", 4), line("c"), line("d", 1), line("x", 2, run="other"),
                    line("e", 2), line("f"), line("g", 3), line("h", 3)]
        self.assertEqual([r["frame"] for r in match_frames(readings, "g")], ["c", "d", "e", "f", "g"])

    def test_starts_after_a_match_ended_status(self):
        readings = [line("a", 1), line("b", status="Advisor: match ended; waiting for the next match"),
                    line("c", 1), line("d", 2)]
        self.assertEqual([r["frame"] for r in match_frames(readings, "d")], ["c", "d"])

    def test_unknown_frame(self):
        with self.assertRaises(ValueError):
            match_frames([line("a", 1)], "z")


class DiffTests(unittest.TestCase):
    def test_names_each_differing_field(self):
        live = {"round": 3, "players": [{"life": 9, "hand": ["A 7/4"]}, {"pillz": 7}]}
        replay = {"round": 3, "players": [{"life": 10, "hand": ["A 7/4"]}, {"pillz": 7}]}
        self.assertEqual(diff(live, replay), ["players[0].life: live 9, replay 10"])
        self.assertEqual(diff(live, live), [])


if __name__ == "__main__":
    unittest.main()
