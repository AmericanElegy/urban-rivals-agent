"""Cards whose official wording once left the Advisor without their ability
(most confirmed on recorded rounds, 13 Dec 2026)."""
import unittest

from urban_rivals.engine import Effect, parse_effect
from urban_rivals.star_catalog import StarCatalog


class OfficialWordingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = StarCatalog()

    def top(self, name):
        return self.catalog.evolutions(name)[-1]

    def test_every_oculus_clan_list_is_found(self):
        for name, clans in (("Dark Fridlia", "Bangers|Dominion|Pussycats|Tolvack|Ulu Watu"),
                            ("Dark Majestic", "Berzerk|Freaks|Paradox|Tolvack|Ulu Watu"),
                            ("Dark Mandrak", "Pussycats|Sakrohm|Skeelz|Tolvack|Vortex"),
                            ("Dark Radden", "Cosmohnuts|Dominion|La Junta|Oblivion|Roots")):
            card = self.top(name)
            self.assertTrue(card.ability_parsed, name)
            self.assertTrue(card.ability_text.startswith(f"Infiltrates({clans}):"), card.ability_text)

    def test_clan_lists_with_typos_name_real_clans(self):
        # "Sakrohm o Vortex" left Synapsburg without an ability in a Vortex
        # hand; seven recorded rounds replay only with it.
        for name, clans in (("Synapsburg", "GHEIST|Hive|Riots|Sakrohm|Vortex"),
                            ("Phalloide Ld", "Cosmohnuts|Freaks|Raptors|Riots|Skeelz"),
                            ("Dark Blaaster", "Bangers|Fang Pi Clang|GhosTown|La Junta")):
            self.assertTrue(self.top(name).ability_text.startswith(f"Infiltrates({clans}):"), self.top(name).ability_text)

    def test_life_lost_slash_is_not_a_day_night_pair(self):
        card = self.catalog.evolutions("Wachtmann")[-2]
        self.assertEqual(card.ability_text, "Infiltrates(Frozn|Jungo|Komboka|Roots|Ulu Watu|Zenith): +1 Attack Per Life Lost")
        self.assertTrue(card.ability_parsed)

    def test_short_forms(self):
        self.assertEqual(parse_effect("Asy. : Copy: Opp. Ability"), parse_effect("Asymmetry: Copy: Opp. Ability"))
        self.assertEqual({e.stat for e in parse_effect("Copy: Opp. Pow. And Dam.")}, {"copy_power", "copy_damage"})
        self.assertEqual(parse_effect("Growth: Opp. Attack +2"), (Effect("attack", 2, True, multiplier="growth"),))

    def test_digits_read_as_letters_in_a_title(self):
        self.assertEqual(self.catalog.resolve("LLACEOI", 3, 7, 4).name, "L Lace01")
        self.assertEqual(self.catalog.resolve("X-ODUS", 4, 7, 6).name, "X-0DUS")
        self.assertEqual(self.catalog.resolve("Pastor").name, "Pastor")

    def test_only_known_cards_are_left_without_their_ability(self):
        left = {e.name for evos in self.catalog._by_name.values() for e in evos if not (e.ability_parsed and e.bonus_parsed)}
        self.assertLessEqual(left, {"Nemo Cr", "Wendy", "Jed LeRouge", "Gheistling", "Igniss", "BeatsGPT", "Hekate", "Kate",
                                    "Eklore", "Morphun", "Mr Big Duke", "Fractal", "Administrator", "Genesis"})


if __name__ == "__main__":
    unittest.main()
