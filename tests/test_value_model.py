import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from urban_rivals import planner, value_model
from urban_rivals.engine import Card, Move, Player, State, parse_effect, resolve
from urban_rivals.selfplay import _chunk


def card(name, power, damage, clan="X", ability="", bonus=""):
    return Card(name, power, damage, 3, clan, parse_effect(ability), parse_effect(bonus))


HAND = (card("A", 7, 4, "X", bonus="Poison 2, Min 3"), card("B", 6, 3, "X", bonus="Poison 2, Min 3"),
        card("C", 8, 2, "Y", ability="+2 Life"), card("D", 5, 5, "Y"))


def write_model(path, bias=0.0, weight_on_life_gap=0.0):
    """A tiny 1-layer model: logit = bias + w * (life gap feature)."""
    w = np.zeros((value_model.WIDTH, 1), np.float32)
    w[8, 0] = weight_on_life_gap          # (life0 - life1) / 20
    np.savez(path, mean=np.zeros(value_model.WIDTH, np.float32), std=np.ones(value_model.WIDTH, np.float32),
             layers=1, feature_version=value_model.FEATURE_VERSION, width=value_model.WIDTH,
             w0=w, b0=np.array([bias], np.float32))


class FeatureTests(unittest.TestCase):
    def test_width_and_order_independence(self):
        s = State((Player(HAND), Player(HAND[::-1])))
        self.assertEqual(len(value_model.features(s)), value_model.WIDTH)
        swapped = State((Player(HAND[::-1]), Player(HAND)))
        self.assertEqual(value_model.features(s)[value_model.GLOBAL_WIDTH:],
                         value_model.features(swapped)[value_model.GLOBAL_WIDTH:])

    def test_mirror_swaps_seats_and_running_effects(self):
        s = resolve(State((Player(HAND), Player(HAND))), Move(0, 3), Move(3, 0))
        m = value_model.mirrored(s)
        self.assertEqual((m.players[0].life, m.players[1].life), (s.players[1].life, s.players[0].life))
        self.assertEqual(m.leader, 1 - s.leader)
        self.assertEqual(len(m.players[0].effects), len(s.players[1].effects))


class ModelTests(unittest.TestCase):
    def test_numpy_model_and_terminal_override(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m.npz"
            write_model(path, weight_on_life_gap=40.0)
            m = value_model.ValueModel(path)
            ahead = State((Player(HAND, life=14), Player(HAND, life=6)))
            behind = State((Player(HAND, life=6), Player(HAND, life=14)))
            p_ahead, p_behind = m.predict([ahead, behind])
            self.assertGreater(p_ahead, .9)
            self.assertLess(p_behind, .1)

    def test_lone_clan_card_does_not_pin_the_odds(self):
        # Live 2026-12-12: self-play always deals two cards of each clan, so
        # "strongest card has its bonus" never varied (spread 1e-6). A lone
        # Schredder made it -1,000,000 and every win chance 0%.
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m.npz"
            slot = value_model.GLOBAL_WIDTH + value_model.CARD_WIDTH - 1
            mean, std = np.zeros(value_model.WIDTH, np.float32), np.ones(value_model.WIDTH, np.float32)
            mean[slot], std[slot] = 1, 1e-6
            w = np.zeros((value_model.WIDTH, 1), np.float32)
            w[slot, 0] = .01
            np.savez(path, mean=mean, std=std, layers=1, feature_version=value_model.FEATURE_VERSION,
                     width=value_model.WIDTH, w0=w, b0=np.zeros(1, np.float32))
            lone = HAND[:2] + (card("C", 9, 2, "Y"), card("D", 5, 5, "Z"))
            state = State((Player(lone), Player(HAND)))
            self.assertEqual(value_model.features(state)[slot], 0)
            self.assertAlmostEqual(value_model.ValueModel(path).predict([state])[0], .5)

    def test_planner_uses_model_when_installed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m.npz"
            write_model(path, weight_on_life_gap=40.0)
            os.environ["UR_AGENT_VALUE_MODEL"] = str(path)
            try:
                planner.plan.cache_clear()
                p = planner.plan(State((Player(HAND), Player(HAND))), 0)
                self.assertTrue(0 <= p.win_probability <= 1)
                self.assertAlmostEqual(sum(p.probabilities), 1, places=5)
            finally:
                os.environ.pop("UR_AGENT_VALUE_MODEL")
                planner.plan.cache_clear()

    def test_rollouts_can_be_forced(self):
        os.environ["UR_AGENT_VALUE"] = "rollouts"
        try:
            self.assertIsNone(value_model.load())
        finally:
            os.environ.pop("UR_AGENT_VALUE")

    def test_wrong_layout_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.npz"
            np.savez(path, feature_version=999, width=3)
            self.assertIsNone(value_model.load(path))


class SelfPlayTests(unittest.TestCase):
    def test_chunk_records_both_seats(self):
        xs, ys = _chunk((3, 20))
        self.assertTrue(len(xs))
        self.assertEqual(xs.shape, (len(ys), value_model.WIDTH))
        self.assertEqual(len(xs) % 2, 0)
        self.assertTrue(all(abs(ys[i] + ys[i + 1] - 1) < 1e-9 for i in range(0, len(ys), 2)))

    def test_model_plays_itself_and_duels_on_both_seats(self):
        from urban_rivals.selfplay import duel
        saved = {k: os.environ.get(k) for k in ("UR_AGENT_VALUE", "UR_AGENT_VALUE_MODEL")}
        try:
            with tempfile.TemporaryDirectory() as d:
                a, b = str(Path(d) / "a.npz"), str(Path(d) / "b.npz")
                write_model(a, weight_on_life_gap=8.0)
                write_model(b)
                xs, ys = _chunk((4, 3, a))
                self.assertTrue(len(xs))
                self.assertEqual(len(xs) % 2, 0)
                result = duel(a, b, deals=2, workers=1)
                self.assertLessEqual(result["deals"], 2)
                self.assertTrue(0 <= result["score_a"] <= 1 or result["deals"] == 0)
        finally:
            planner.plan.cache_clear()
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


@unittest.skipUnless(__import__("importlib").util.find_spec("torch"), "PyTorch not installed")
class TrainingTests(unittest.TestCase):
    def test_short_training_run_writes_a_loadable_model(self):
        from urban_rivals.train_value import train
        xs, ys = _chunk((5, 200))
        with tempfile.TemporaryDirectory() as d:
            data, out = Path(d) / "d.npz", Path(d) / "m.npz"
            np.savez(data, x=xs, y=ys)
            result = train(str(data), str(out), epochs=1, hidden=16, batch=256, device="cpu")
            self.assertEqual(result["device"], "cpu")
            self.assertIsNotNone(value_model.ValueModel(out))

    def test_training_over_shards_keeps_the_best_epoch(self):
        from urban_rivals.train_value import train
        with tempfile.TemporaryDirectory() as d:
            for i in range(3):
                xs, ys = _chunk((10 + i, 100))
                np.savez(Path(d) / f"shard-{i}.npz", x=xs, y=ys)
            out = Path(d) / "m.npz"
            result = train(d, str(out), epochs=3, hidden=16, batch=256, device="cpu")
            self.assertEqual(result["shards"], 3)
            self.assertEqual(result["best"]["val_loss"],
                             min(h["val_loss"] for h in result["history"]))
            self.assertIsNotNone(value_model.ValueModel(out))

    def test_improve_promotes_only_a_model_that_wins_head_to_head(self):
        from urban_rivals.selfplay import improve
        saved = {k: os.environ.get(k) for k in ("UR_AGENT_VALUE", "UR_AGENT_VALUE_MODEL")}
        try:
            with tempfile.TemporaryDirectory() as d:
                write_model(Path(d) / "value_model.npz")
                before = (Path(d) / "value_model.npz").read_bytes()
                lines = []
                history = improve(1, games=6, shards=2, workers=1, epochs=1, deals=2,
                                  folder=d, log=lines.append)
                self.assertEqual(len(history), 1)
                self.assertTrue((Path(d) / "value_model-gen0.npz").exists())
                self.assertTrue((Path(d) / "selfplay-gen1" / "shard-02.npz").exists())
                live = (Path(d) / "value_model.npz").read_bytes()
                self.assertEqual(live != before, history[0]["promoted"])
            with tempfile.TemporaryDirectory() as d:
                # A generation promoted before the run was stopped is not redone.
                write_model(Path(d) / "value_model.npz")
                write_model(Path(d) / "value_model-gen1.npz")
                lines = []
                self.assertEqual(improve(1, games=6, shards=2, workers=1, epochs=1, deals=2,
                                         folder=d, log=lines.append), [])
                self.assertIn("gen 1 already done; skipping", lines)
                self.assertFalse((Path(d) / "selfplay-gen1").exists())
        finally:
            planner.plan.cache_clear()
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class HumanOpponentTests(unittest.TestCase):
    def setUp(self):
        from urban_rivals import human_policy
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: os.environ.get(k) for k in ("UR_AGENT_VALUE", "UR_AGENT_VALUE_MODEL",
                                                     "UR_AGENT_HUMAN_POLICY")}
        policy = Path(self.tmp.name) / "human_policy.json"
        human_policy.save(human_policy.fit([]), policy)
        os.environ["UR_AGENT_HUMAN_POLICY"] = str(policy)

    def tearDown(self):
        planner.plan.cache_clear()
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_games_against_the_human_style_opponent_record_only_the_model_seat(self):
        from urban_rivals.selfplay import HUMAN, duel, generate
        d = Path(self.tmp.name)
        write_model(d / "a.npz", weight_on_life_gap=8.0)
        out = generate(4, str(d / "h.npz"), workers=1, seed=3, model=str(d / "a.npz"), opponent=HUMAN)
        # At most 4 rounds per match and one seat: a self-play match records both.
        self.assertTrue(0 < out["positions"] <= 16)
        result = duel(str(d / "a.npz"), HUMAN, deals=2, workers=1)
        self.assertTrue(0 <= result["score_a"] <= 1)

    @unittest.skipUnless(__import__("importlib").util.find_spec("torch"), "PyTorch not installed")
    def test_improve_against_the_human_style_opponent_reports_every_yardstick(self):
        from urban_rivals.selfplay import improve
        d = Path(self.tmp.name) / "run"
        d.mkdir()
        write_model(d / "value_model.npz")
        history = improve(1, games=6, shards=2, workers=1, epochs=1, deals=2, folder=str(d),
                          log=lambda m: None, opponent="human")
        self.assertEqual(history[0]["opponent"], "human")
        for key in ("score_a", "vs_human_style", "old_model_vs_human_style"):
            self.assertIn(key, history[0])
        self.assertTrue((d / "vshuman-gen1" / "shard-02.npz").exists())

    @unittest.skipUnless(__import__("importlib").util.find_spec("torch"), "PyTorch not installed")
    def test_training_reads_several_folders_and_validates_on_the_newest(self):
        from urban_rivals.selfplay import generate
        from urban_rivals.train_value import train
        d = Path(self.tmp.name)
        for name in ("old", "new"):
            (d / name).mkdir()
            for k in (1, 2):
                generate(20, str(d / name / f"shard-0{k}.npz"), workers=1, seed=k)
        out = train([str(d / "old"), str(d / "new")], str(d / "m.npz"), epochs=1)
        self.assertTrue((d / "m.npz").exists())
        self.assertIn("best", out)


class PracticeHandTests(unittest.TestCase):
    def test_hands_come_from_recorded_matches(self):
        import json
        import random
        import tempfile
        from pathlib import Path
        from urban_rivals.selfplay import HandPool
        card = lambda name, power, damage, stars: {"name": name, "power": power, "damage": damage, "stars": stars}
        ours = [card("Felynn", 8, 4, 3), card("Fowl", 7, 4, 3), card("Rodsey", 8, 1, 2), card("Tuck", 7, 4, 3)]
        theirs = [card("Moriadanov", 8, 1, 2), card("Dr Sheleto", 6, 3, 2), card("Pr Vronkxxt", 9, 2, 3), card("X-0DUS", 7, 6, 4)]
        odd = [card("No Such Card", 9, 9, 5)] + ours[1:]
        rows = [{"type": "round", "match": m, "round": 1, "hands": hands, "before": [{"life": 14, "pillz": 12}] * 2}
                for m, hands in (("a", [ours, theirs]), ("b", [ours, odd]))]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "matches.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            pool = HandPool(path)
        known = pool.hands[False] + pool.hands[True]
        self.assertEqual({frozenset(c.name for c in h) for h in known},
                         {frozenset(c["name"] for c in ours), frozenset(c["name"] for c in theirs)})
        pool.hands = {False: known, True: known}
        rng, lone = random.Random(1), 0
        for _ in range(200):
            for player in pool.deal(rng):
                self.assertEqual((player.life, player.pillz, player.start_life), (14, 12, 14))
                self.assertEqual(len({c.name for c in player.hand}), 4)
                clans = [c.clan for c in player.hand]
                lone += any(clans.count(c) == 1 for c in clans)
        self.assertGreater(lone, 50)        # a lone-clan card: never dealt before
        self.assertTrue(all(p.hand in known for _ in range(20) for p in pool.deal(rng, test=True)))

    def test_without_matches_the_old_random_hands(self):
        import random
        from urban_rivals.selfplay import HandPool
        player = HandPool("no such file")
        self.assertEqual([p.life for p in player.deal(random.Random(1))], [12, 12])


if __name__ == "__main__":
    unittest.main()


class PromotionRuleTests(unittest.TestCase):
    """The promotion rule, checked against the real Dec 8 round results."""

    def test_ties_and_regressions_are_not_promoted(self):
        from urban_rivals.selfplay import should_promote
        # Round 1: a clear head-to-head win is promoted.
        self.assertTrue(should_promote("self", {"score_a": .556, "ci95": .037}))
        # Rounds 2 and 3: statistical ties are not.
        self.assertFalse(should_promote("self", {"score_a": .515, "ci95": .036}, .548, .764, .751))
        self.assertFalse(should_promote("self", {"score_a": .506, "ci95": .035}, .538, .79, .801))
        # Round 4 (human opponent): worse on every test.
        self.assertFalse(should_promote("human", {"score_a": .441, "ci95": .035}, .477, .744, .769))
        # Better vs the human-style opponent and not worse head-to-head.
        self.assertTrue(should_promote("human", {"score_a": .49, "ci95": .035}, .52, .80, .77))
        # Losing to the first model blocks promotion either way.
        self.assertFalse(should_promote("self", {"score_a": .60, "ci95": .03}, .48))
