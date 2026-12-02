"""Rules from the official per-card descriptions (data/card_reference.json)
that the desktop engine did not model yet: Corrupt, Repair, Heal/Regen slot,
KO is final, Perfection/Sinister Symmetry/Fatal Killshot, Tie-break, Bypass,
Remove Ability Conditions, and Infiltrates clan lists in both phrasings."""
import unittest

from urban_rivals.card_text import clan_lists
from urban_rivals.engine import Card, Move, Player, State, parse_effect, resolve


def card(name, power, damage, clan="X", ability="", bonus="", stars=3):
    return Card(name, power, damage, stars, clan, parse_effect(ability), parse_effect(bonus))


FILLER = card("Filler", 1, 0, "Y")


def start(mine, theirs, life=12, pillz=12, **extra):
    n = max(len(mine), len(theirs))
    mine = tuple(mine) + (FILLER,) * (n - len(mine))
    theirs = tuple(theirs) + (FILLER,) * (n - len(theirs))
    return State((Player(mine, life, pillz), Player(theirs, life, pillz)), **extra)


class PortedMechanicTests(unittest.TestCase):
    def test_corrupt_costs_own_life_win_or_lose(self):
        nega = card("Nega", 1, 8, ability="Corrupt 2 Min. 5")
        after = resolve(start((nega,), (card("Strong", 9, 0, "Y"),)), Move(0, 0), Move(0, 0))
        self.assertEqual(after.players[0].life, 10)

    def test_repair_regenerates_life_and_pillz(self):
        repair = card("R", 9, 0, ability="Repair 1, Max. 14")
        after = resolve(start((repair, FILLER), (FILLER, FILLER), life=12, pillz=12), Move(0, 2), Move(0, 0))
        self.assertEqual((after.players[0].life, after.players[0].pillz), (13, 11))

    def test_regen_replaces_heal(self):
        heal = card("H", 9, 0, ability="Heal 1, Max. 20")
        regen = card("G", 9, 0, ability="Regen 2, Max. 20")
        s = start((heal, regen, FILLER), (FILLER,) * 3)
        r2 = resolve(resolve(s, Move(0, 0), Move(0, 0)), Move(1, 0), Move(1, 0))
        self.assertEqual(len(r2.players[0].effects), 1)
        self.assertEqual(r2.players[0].life, 14)   # Regen 2 only; replaced Heal did not tick

    def test_ko_is_final(self):
        mina = card("Mina", 1, 0, ability="Defeat: +3 Life")
        after = resolve(start((mina, FILLER), (card("Killer", 9, 9, "Y"), FILLER), life=5),
                        Move(0, 0), Move(0, 0))
        self.assertEqual(after.players[0].life, 0)

    def test_perfection_and_symmetry_ko(self):
        glibon = card("Glibon", 8, 0, ability="Perfection")
        self.assertEqual(resolve(start((glibon,), (FILLER,)), Move(0, 0), Move(0, 0)).players[1].life, 0)
        sinister = card("Sin", 9, 0, ability="Sinister Symmetry")
        s = start((FILLER, sinister), (FILLER, FILLER))
        self.assertEqual(resolve(s, Move(1, 0), Move(1, 0)).players[1].life, 0)
        self.assertEqual(resolve(s, Move(1, 0), Move(0, 0)).players[1].life, 12)

    def test_tie_break(self):
        solomon = card("Solomon", 5, 1, ability="Tie-break", stars=5)
        s = start((solomon,), (card("Opp", 5, 0, "Y", stars=1),), leader=1)
        self.assertTrue(resolve(s, Move(0, 0), Move(0, 0)).players[0].last_won)

    def test_bypass_turns_on_lone_bonus(self):
        lone = card("Lone", 1, 0, "Q", bonus="+20 Attack")
        hub = card("Hub", 1, 0, "W", ability="Bypass")
        s = start((lone, hub), (card("Opp", 9, 0, "Y"), FILLER))
        self.assertTrue(resolve(s, Move(0, 0), Move(0, 0)).players[0].last_won)

    def test_remove_ability_conditions(self):
        brave = card("Brave", 1, 0, "Q", ability="Courage: Attack +20")
        hub = card("Hub", 1, 0, "W", ability="Remove Ability Conditions")
        s = start((brave, hub), (card("Opp", 9, 0, "Y"), FILLER), leader=1)
        self.assertTrue(resolve(s, Move(0, 0), Move(0, 0)).players[0].last_won)

    def test_infiltrates_list_in_both_phrasings(self):
        lists = clan_lists("https://www.urban-rivals.com/game/characters/?id_perso=2606", "ability")
        self.assertEqual(lists["infiltrates"], ("Bangers", "Junkz", "Montana", "Pussycats", "Tolvack", "Uppers"))


if __name__ == "__main__":
    unittest.main()
