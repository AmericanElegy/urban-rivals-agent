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


if __name__ == "__main__":
    unittest.main()
