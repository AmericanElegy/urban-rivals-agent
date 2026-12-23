"""Decks put together from recorded hands, and the deck check built on them."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from urban_rivals import deck_check
from urban_rivals.decks import first_hands, from_hands
from urban_rivals.engine import Player, State
from urban_rivals.star_catalog import StarCatalog
from urban_rivals.value_model import FEATURE_VERSION, WIDTH, ValueModel

DECK = "Dr Sheleto 2, Moriadanov 2, XU52 5, Synapsburg 3, Dregn Cr 4, Pr Vronkxxt 3, Scylla Cr 2, X-0DUS 4"


def hand(text):
    return [{"name": n, "stars": int(s), "clan": "x"} for n, s in (c.strip().rsplit(" ", 1) for c in text.split(","))]


class DeckTests(unittest.TestCase):
    def test_a_swapped_card_makes_a_second_version(self):
        hands = [("m1", hand("A 4, B 4, C 3, D 3")), ("m2", hand("E 3, F 3, G 3, H 2")), ("m3", hand("A 4, E 3, G 3, H 2")),
                 ("m4", hand("A 4, B 4, C 3, I 2")), ("m5", hand("E 3, F 3, G 3, I 2")), ("m6", hand("A 4, B 4, D 3, I 2")),
                 ("m7", hand("A 4, B 4, D 3, G 3"))]
        first, second = from_hands("v", hands)
        self.assertEqual((sorted(first.cards), first.stars), (list("ABCDEFGH"), 25))
        self.assertEqual(sorted(second.cards), list("ABCDEFGI"))
        self.assertEqual(second.matches, ["m4", "m5", "m6", "m7"])    # m7 fits both: the one being played

    def test_stars_over_the_cap_are_another_deck(self):
        decks = from_hands("v", [("m1", hand("A 5, B 5, C 5, D 5")), ("m2", hand("A 5, E 5, F 5, G 5"))])
        self.assertEqual([d.stars for d in decks], [20, 20])

    def test_one_misread_star_does_not_count(self):
        decks = from_hands("v", [("m1", hand("A 4, B 4")), ("m2", hand("A 2, B 4")), ("m3", hand("A 4, C 1"))])
        self.assertEqual(decks[0].cards["A"][0], 4)

    def test_one_hand_per_match_in_playing_order(self):
        rows = [{"type": "round", "match": m, "source": "v", "t": t, "hands": [hand(h), hand("Z 1")]}
                for m, t, h in (("b", 9, "B 1"), ("a", 2, "A 1"), ("a", 5, "A 1"))]
        rows += [{"type": "result", "match": "a"}, {"type": "round", "match": "c", "time": 1, "hands": [hand("C 1"), []]}]
        self.assertEqual([m for m, _ in first_hands(rows)["v"]], ["a", "b"])
        self.assertEqual(list(first_hands(rows, live=True)), [""])


class DeckCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = StarCatalog()
        cls.deck = deck_check.parse_deck(DECK, cls.catalog)

    def test_reads_a_typed_deck(self):
        self.assertEqual(sum(c.stars for c in self.deck), 25)
        for wrong in ("X-0DUS 4", DECK.replace("XU52 5", "XU52 1"), DECK.replace("XU52 5", "XU52"), DECK.replace("XU52", "Nobody")):
            with self.assertRaises(ValueError):
                deck_check.parse_deck(wrong, self.catalog)

    def model(self):
        rng = np.random.default_rng(3)
        std = rng.uniform(.5, 2, WIDTH)
        std[40] = 1e-6      # an input that never varied in training
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "m.npz"
            np.savez(path, feature_version=FEATURE_VERSION, width=WIDTH, layers=3, mean=rng.normal(size=WIDTH), std=std,
                     w0=rng.normal(size=(WIDTH, 8)) / 9, b0=rng.normal(size=8), w1=rng.normal(size=(8, 8)), b1=rng.normal(size=8),
                     w2=rng.normal(size=(8, 1)), b2=rng.normal(size=1))
            return ValueModel(path)

    def test_fast_score_is_the_models_own(self):
        model, foes = self.model(), [tuple(self.deck[4:]), tuple(self.deck[:4])]
        table = deck_check.Scorer(model, foes).deck(self.deck)
        self.assertEqual(table.shape, (70, 2))
        mine = tuple(self.deck[i] for i in deck_check.HANDS[17])
        states = [State((Player(mine, 14, 12, start_life=14, start_pillz=12), Player(foes[1], 14, 12, start_life=14, start_pillz=12)),
                        leader=leader, day=day) for leader in (0, 1) for day in (False, True)]
        self.assertAlmostEqual(float(table[17, 1]), sum(model.predict(states)) / 4, places=4)

    def test_swaps_keep_the_cap_the_clans_and_no_doubles(self):
        scorer = deck_check.Scorer(self.model(), [tuple(self.deck[:4])])
        pool = deck_check.parse_deck("Balixto 2, Sarah 3, Marina 4, XU52 5, C-Ortez 5, Dark Sylth 3, Rekt Ld 3, Vona 4", self.catalog)
        for gain, i, new in deck_check.swaps(scorer, self.deck, pool, top=50):
            self.assertGreater(gain, 0)
            self.assertEqual(new.stars, self.deck[i].stars)     # the deck is at 25 already
            self.assertNotIn(new.name, ("Marina", "XU52"))

    def test_a_swap_is_ranked_on_the_same_deals(self):
        """Hands score by their stars here: a stronger card gains, on its own deals only."""
        stronger = [*self.deck[:-1], self.catalog.evolutions("XU52")[-1].card]
        asked = []

        class Inline:
            def __init__(self, **_): pass
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def map(self, _job, jobs, chunksize=1):
                asked.extend(jobs)
                return [sum(c.stars for c in j[0]) / 20 for j in jobs]
        with mock.patch.object(deck_check, "ProcessPoolExecutor", Inline), \
                mock.patch("urban_rivals.round_two.load", return_value=object()):
            same, better = deck_check.rank([self.deck, stronger], [tuple(self.deck[:4])], deals=40)
            self.assertLess(len(asked), 80)         # a deal without the changed card is valued once
            self.assertEqual((same["gain"], better["deals"]), (0, 40))
            changed = sum(self.deck[-1] in j[0] for j in asked)
            self.assertAlmostEqual(better["gain"], better["chance"] - same["chance"])
            self.assertGreater(better["gain"], 0)
            self.assertGreater(changed, 0)
            pool = deck_check.parse_deck("Balixto 2, Sarah 3, Marina 4, XU52 5, C-Ortez 5, Dark Sylth 3, Rekt Ld 3, Vona 4", self.catalog)
            self.assertEqual(deck_check.solved_swaps(self.deck, pool, [tuple(self.deck[:4])]), [])   # equal stars gain nothing

    def test_a_card_not_dealt_changes_nothing(self):
        other = [*self.deck[:-1], self.catalog.evolutions("Vona")[-1].card]
        played = []
        with mock.patch.object(deck_check, "_match", lambda rng, state: played.append(state) or rng.random()):
            for seed in range(12):
                played.clear()
                a, b = deck_check._deal((seed, [self.deck, other], [tuple(self.deck[:4])]))
                names = [c.name for c in played[0].players[0].hand]
                self.assertEqual(len(played), 2 if "X-0DUS" in names else 1)
                self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
