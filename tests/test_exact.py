import random
import unittest
from dataclasses import replace

import numpy as np

from urban_rivals import exact
from urban_rivals.engine import PERSISTENT, Card, Move, Persistent, Player, State, legal_moves, parse_effect, resolve
from urban_rivals.star_catalog import StarCatalog


def every_card():
    catalog = StarCatalog()
    return [evo.card for name in sorted(catalog._by_name) for evo in catalog._by_name[name]
            if evo.ability_parsed and evo.bonus_parsed]


def board(rng, cards, by_clan, round_no):
    """A random board: hands with clan bonuses, running effects, any life."""
    players = []
    for side in range(2):
        clan = rng.choice(sorted(by_clan))
        hand = [rng.choice(by_clan[clan]) for _ in range(2)] + [rng.choice(cards) for _ in range(2)]
        rng.shuffle(hand)
        effects = {}
        for _ in range(rng.choice((0, 0, 1, 2))):
            kind = rng.choice(sorted(PERSISTENT))
            what, slot, _now = PERSISTENT[kind]
            sign = 1 if kind in ("heal", "regen", "dope", "repair", "rebirth") else -1
            effects[slot] = Persistent(kind, slot, sign * rng.randint(1, 3) if what != "pillz" else 0,
                                       sign * rng.randint(1, 3) if what != "life" else 0,
                                       0 if sign > 0 else rng.randint(0, 4),
                                       rng.randint(8, 16) if sign > 0 else 10000, rng.randrange(2))
        players.append(Player(tuple(hand), rng.randint(1, 16), rng.randint(0, 12),
                              tuple(rng.sample(range(4), round_no - 1)),
                              None if round_no == 1 else rng.random() < .5,
                              tuple(effects[s] for s in sorted(effects)), 14, 12))
    return State(tuple(players), rng.randrange(2), round_no, rng.random() < .5)


class SameAsTheEngineTests(unittest.TestCase):
    """The bid tables and engine.resolve must give the same boards."""

    @classmethod
    def setUpClass(cls):
        cls.cards = every_card()
        cls.by_clan = {}
        for c in cls.cards:
            cls.by_clan.setdefault(c.clan, []).append(c)

    def compare(self, state):
        i, j = [next(c for c in range(4) if c not in p.used) for p in state.players]
        a, b = (legal_moves(state, side, card) for side, card in ((0, i), (1, j)))
        pairs = [(x, y) for x in a for y in b]
        col = lambda values: np.array(list(values), np.int32)
        life = [np.full(len(pairs), p.life, np.int32) for p in state.players]
        pillz = [np.full(len(pairs), p.pillz, np.int32) for p in state.players]
        bid = [col(x[s].pillz for x in pairs) for s in range(2)]
        fury = [col(x[s].fury for x in pairs) for s in range(2)]
        try:
            expected = [resolve(state, *pair) for pair in pairs]
        except ValueError:
            return False                     # refused pairings are guessed; see below
        seen = 0
        for at, l, z, after in exact.outcomes(state, i, j, life, pillz, bid, fury):
            for k, where in enumerate(at):
                got = replace(after, players=tuple(
                    replace(p, life=int(l[s][k]), pillz=int(z[s][k])) for s, p in enumerate(after.players)))
                self.assertEqual(got, expected[where], (state, pairs[where]))
                seen += 1
        self.assertEqual(seen, len(pairs))
        return True

    def test_random_boards_of_real_cards(self):
        rng = random.Random(1)
        done = sum(self.compare(board(rng, self.cards, self.by_clan, rng.randint(1, 4))) for _ in range(500))
        self.assertGreater(done, 400)

    def test_bet_and_resource_abilities(self):
        # The abilities that make one pairing depend on the numbers.
        rng = random.Random(2)
        odd = [c for c in self.cards if any(
            e.condition.startswith("bet_") or e.multiplier in exact.LIFE | exact.PILLZ
            for e in c.ability + c.bonus)]
        self.assertGreater(len(odd), 20)
        done = 0
        for _ in range(250):
            s = board(rng, self.cards, self.by_clan, 1)
            hands = [(rng.choice(odd),) + p.hand[1:] for p in s.players]
            done += self.compare(replace(s, players=tuple(
                replace(p, hand=h) for p, h in zip(s.players, hands))))
        self.assertGreater(done, 180)


def plain(name, power, damage, ability=""):
    return Card(name, power, damage, 3, "Plain", parse_effect(ability), ())


class SolverTests(unittest.TestCase):
    def test_known_games(self):
        ok = np.ones((1, 3), bool)
        rps = np.array([[[.5, 0, 1], [1, .5, 0], [0, 1, .5]]])
        p, q, v, err = exact.solve(rps, ok, ok)
        self.assertAlmostEqual(float(v[0]), .5, delta=.01)
        self.assertLess(float(err[0]), .01)
        np.testing.assert_allclose(p[0], [1/3] * 3, atol=.02)

    def test_a_masked_move_is_never_played(self):
        m = np.array([[[.2, .4], [.9, .9]]])
        p, _, v, _ = exact.solve(m, np.array([[True, False]]), np.ones((1, 2), bool))
        self.assertEqual(p[0].tolist(), [1, 0])
        self.assertAlmostEqual(float(v[0]), .2, places=5)

    def last_round(self, mine, theirs, leader=0):
        filler = tuple(plain(f"F{i}", 5, 1) for i in range(3))
        return State(tuple(Player((c,) + filler, life, pillz, (1, 2, 3), True)
                           for c, life, pillz in (mine, theirs)), leader, 4, True)

    def test_round_four(self):
        big, small = plain("Big", 8, 5), plain("Small", 5, 5)
        self.assertEqual(exact.win_chance(self.last_round((big, 5, 9), (small, 5, 2))), 1)
        self.assertEqual(exact.win_chance(self.last_round((small, 5, 2), (big, 5, 9))), 0)
        # Behind by more than any damage: lost whatever the bids.
        self.assertEqual(exact.win_chance(self.last_round((big, 1, 12), (small, 12, 0))), 0)

    def test_the_two_seats_mirror(self):
        rng = random.Random(3)
        cards = every_card()
        by_clan = {}
        for c in cards:
            by_clan.setdefault(c.clan, []).append(c)
        from urban_rivals.value_model import mirrored
        for _ in range(6):
            s = board(rng, cards, by_clan, 3)
            self.assertAlmostEqual(exact.win_chance(s), 1 - exact.win_chance(mirrored(s)), delta=.02)

    def test_a_refused_pairing_is_guessed(self):
        swap = plain("Swap", 7, 4, "Power Exchange")
        self.assertTrue(0 <= exact.win_chance(self.last_round((swap, 5, 5), (swap, 5, 5))) <= 1)


HABIT_BIDS = {f"{left}{who}": [.9, .1, 0, 0, 0, 0] for left in (2, 3, 4) for who in "LF"}


class HabitTests(unittest.TestCase):
    def test_every_pillz_count_gives_a_full_table(self):
        habit = exact.Habit.from_policy({"bids": HABIT_BIDS, "fury": .1}, .5)
        for left in (1, 2, 3):
            table = exact._habit_table(habit, 9, left, True)
            np.testing.assert_allclose(table.sum(1), 1, atol=1e-5)
            amount, fury = exact.bids(9)
            for have in range(10):      # nobody bids pillz they don't have
                self.assertEqual(table[have][amount + 3 * fury > have].sum(), 0)

    def test_a_careless_opponent_is_worth_more(self):
        cards = tuple(plain(f"P{i}", 7, 4) for i in range(4))
        s = State((Player(cards, 8, 8, (0, 1), False), Player(cards, 8, 8, (0, 1), True)), 0, 3, True)
        chances = [exact.win_chance(s, exact.Habit.from_policy({"bids": HABIT_BIDS, "fury": 0}, share))
                   for share in (0, .3, .9)]
        self.assertLess(chances[0] + .02, chances[1])
        self.assertLess(chances[1] + .02, chances[2])


class PlannerUsesItTests(unittest.TestCase):
    def setUp(self):
        from urban_rivals import planner
        self.planner = planner
        planner.plan.cache_clear()
        self.addCleanup(planner.plan.cache_clear)

    def test_round_three_plan_is_the_exact_answer_from_either_seat(self):
        from unittest import mock
        from urban_rivals.value_model import mirrored
        rng = random.Random(8)
        cards = every_card()
        by_clan = {}
        for c in cards:
            by_clan.setdefault(c.clan, []).append(c)
        with mock.patch.object(self.planner, "_habit", return_value=None):
            for _ in range(5):
                s = replace(board(rng, cards, by_clan, 3), leader=0)
                p = self.planner.plan(s, 0)
                self.assertAlmostEqual(p.win_probability, exact.win_chance(s), delta=.02)
                self.assertAlmostEqual(sum(p.probabilities), 1, places=4)
                self.assertTrue(all(m in legal_moves(s, 0) for m in p.moves))
                q = self.planner.plan(mirrored(s), 1)
                self.assertAlmostEqual(q.win_probability, p.win_probability, delta=.02)

    def test_fury_can_be_left_out_and_the_answer_needs_the_lead(self):
        cards = tuple(plain(f"P{i}", 7, 4) for i in range(4))
        s = State((Player(cards, 8, 8, (0, 1), False), Player(cards, 8, 8, (0, 1), True)), 1, 3, True)
        p = self.planner.plan(s, 0, 2, False)
        self.assertFalse(any(m.fury for m in p.moves))
        self.assertEqual(p.lead_card, 2)


class RoundTwoModelTests(unittest.TestCase):
    def test_inputs_cover_every_pair(self):
        from urban_rivals import round_two
        rng = random.Random(4)
        cards = every_card()
        by_clan = {}
        for c in cards:
            by_clan.setdefault(c.clan, []).append(c)
        s = replace(board(rng, cards, by_clan, 2), day=True)
        b, pairs = round_two.template_inputs(s)
        self.assertEqual(pairs.shape[:2], (3, 3))
        self.assertTrue(np.isfinite(pairs).all())
        self.assertEqual((b.shape, b[0]), ((13,), 0))
        self.assertEqual(round_two.template_inputs(s, swapped=True)[0][0], 1)

    def test_reachable_boards_are_real_results(self):
        from urban_rivals import round_two
        cards = tuple(plain(f"P{i}", 7, 4) for i in range(4))
        start = State((Player(cards, 14, 12), Player(cards, 12, 12)), 0, 1, True)
        found = {(replace(after, players=tuple(replace(p, life=int(l[k][n]), pillz=int(z[k][n]))
                                               for k, p in enumerate(after.players))))
                 for after, l, z in round_two.reachable(start, 1, 2) for n in range(l.shape[1])}
        real = {resolve(start, a, b) for a in legal_moves(start, 0, 1) for b in legal_moves(start, 1, 2)}
        self.assertEqual(found, {s for s in real if not s.terminal})


if __name__ == "__main__":
    unittest.main()
