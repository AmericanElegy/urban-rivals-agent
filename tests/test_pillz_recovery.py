import unittest

from urban_rivals.engine import Card, Move, Player, State, parse_effect, resolve


def card(name, ability="", bonus="", power=5, clan=None):
    return Card(name,power,3,3,clan or name,parse_effect(ability),parse_effect(bonus))


def state(recovering,opponent):
    allies=(card("ally",clan=recovering.clan),card("filler a"),card("filler b"))
    enemies=(card("enemy ally",clan=opponent.clan),card("filler c"),card("filler d"))
    return State((Player((recovering,)+allies),Player((opponent,)+enemies)),leader=0)


class PillzRecoveryTests(unittest.TestCase):
    def test_defeat_recovers_fraction_of_full_attack_allocation(self):
        vortex=card("vortex",bonus="Defeat: Recover 2 Pillz Out Of 3",clan="Vortex")
        winner=card("winner",power=9)
        result=resolve(state(vortex,winner),Move(0,2),Move(0,1))
        self.assertEqual(result.players[0].pillz,12)  # 12 - 2 + floor(3*2/3)

    def test_minimum_one_applies_to_free_pill(self):
        vortex=card("vortex",bonus="Defeat: Recover 2 Pillz Out Of 3",clan="Vortex")
        result=resolve(state(vortex,card("winner",power=9)),Move(0,0),Move(0,0))
        self.assertEqual(result.players[0].pillz,13)

    def test_fury_pillz_count_as_spent(self):
        # Live, 14 Dec 2026: X-0DUS bet 4 + Fury from 7 pillz, lost, and had 5.
        vortex=card("vortex",bonus="Defeat: Recover 2 Pillz Out Of 3",clan="Vortex")
        s=state(vortex,card("enemy",power=9))
        out=resolve(s,Move(0,4,True),Move(0,6))
        self.assertEqual(out.players[0].pillz,s.players[0].pillz-7+5)

    def test_recovery_does_not_trigger_on_victory(self):
        vortex=card("vortex",bonus="Defeat: Recover 2 Pillz Out Of 3",power=9,clan="Vortex")
        result=resolve(state(vortex,card("loser",power=1)),Move(0,2),Move(0,0))
        self.assertEqual(result.players[0].pillz,10)

    def test_stop_bonus_blocks_recovery(self):
        vortex=card("vortex",bonus="Defeat: Recover 2 Pillz Out Of 3",clan="Vortex")
        stopper=card("stopper","Stop Opp. Bonus",power=9)
        result=resolve(state(vortex,stopper),Move(0,2),Move(0,1))
        self.assertEqual(result.players[0].pillz,10)

    def test_plain_recover_pays_on_a_win_only(self):
        # Videos: Porcusite ("Unison: Recover 1 Pillz Out Of 2") won with 9 and
        # got 5 back, four such wins in all; it lost with 4 and got nothing.
        for text in ("Recover 1 Pillz Out Of 2", "Reprisal: Recover 1 Pillz Out Of 2"):
            strong=resolve(state(card("p",text,power=9),card("e",power=1)),Move(0,9),Move(0,0)).players[0].pillz
            self.assertEqual(strong,8 if text.startswith("Rec") else 3)     # we lead: no Reprisal
        weak=resolve(state(card("p","Recover 1 Pillz Out Of 2",power=1),card("e",power=9)),Move(0,4),Move(0,4))
        self.assertEqual(weak.players[0].pillz,8)

    def test_unison_counts_an_oculus_that_joined(self):
        # Live, 23 Dec 2026: Pinscherite, two La Junta and an Oculus.
        mine=tuple(card(n,"Unison: Defeat: +2 Pillz",clan="La Junta",power=1) for n in "abc")+(
            card("Oculus card",bonus="Infiltrated",clan="Oculus"),)
        theirs=tuple(card(n,power=9,clan="Other") for n in "wxyz")
        for hand,left in ((mine,12),(mine[:3]+(card("Stranger"),),10)):
            out=resolve(State((Player(hand),Player(theirs))),Move(0,2),Move(0,2))
            self.assertEqual(out.players[0].pillz,left)

    def test_combined_or_player_targeted_variants_remain_rejected(self):
        for text in ("Support: Recover 1 Pillz Out Of 2",
                     "Unison: Recover 1 Players Pillz Out Of 2"):
            with self.subTest(text=text),self.assertRaises(ValueError):
                parse_effect(text)
