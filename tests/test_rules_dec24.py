"""Rules corrected on 24 Dec 2026, each from recorded rounds or the official
card texts (named in the test or beside the rule in the engine)."""
import contextlib
import io
import json
import pickle
import random
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import test_exact
from test_mechanics_port import FILLER, card, start
from urban_rivals import __main__ as command, engine, exact, planner, round_two
from urban_rivals.engine import Card, Move, Persistent, Player, State, parse_effect, resolve
from urban_rivals.star_catalog import NIGHT_HALVES, StarCatalog
from urban_rivals.value_model import mirrored
from urban_rivals.vision import Catalog
from urban_rivals.vod import VodScanner

CATALOG = StarCatalog()


def met(mine, theirs, my_bid=0, their_bid=0, extra=()):
    """The players after one round of two cards given as (power, damage,
    ability, bonus), both bonuses on. `extra` joins our hand."""
    hands = []
    for side, (power, damage, ability, bonus) in enumerate((mine, theirs)):
        c = card(f"C{side}", power, damage, f"Clan{side}", ability, bonus)
        hands.append((c, c) + (tuple(extra) if side == 0 else (c,) * len(extra)))
    return resolve(State(tuple(Player(h) for h in hands)), Move(0, my_bid), Move(0, their_bid)).players


def hand(*names):
    return tuple(CATALOG.resolve(name, stars).card for name, stars in names)


def table(mine, theirs, leader=0, day=True):
    """Round 1 between two hands of (name, stars)."""
    return State((Player(hand(*mine)), Player(hand(*theirs))), leader, 1, day)


def attack(state, *moves):
    seen = {}
    resolve(state, *moves, seen)
    return seen["attack"][0]


def plain(k, power=6, damage=4, text=""):
    """A card without a clan partner."""
    return card("P", power, damage, f"Clan{k}", text)


class StopTests(unittest.TestCase):
    def test_a_bonus_stops_an_opposing_stop_ability_first(self):
        # Alexei v Catchred, live: 12 - 8 + 2 Pillz.
        a, b = met((6, 5, "Stop Opp. Ability", "-2 Opp Power, Min 1"), (7, 4, "+2 Pillz", "Stop Opp. Ability"), 4, 8)
        self.assertEqual((a.life, b.pillz), (10, 6))

    def test_an_ability_stops_an_opposing_stop_bonus_first(self):
        # Shifou v Kochar: 3 + 2 Damage.
        _, b = met((8, 3, "Stop Opp. Bonus", "Damage +2"), (7, 2, "", "Stop Opp. Bonus"), 3, 1)
        self.assertEqual(b.life, 9)
        # Two bonuses still stop each other; the ability does not matter.
        _, b = met((8, 3, "Damage +1", "Stop Opp. Bonus"), (7, 2, "", "Stop Opp. Bonus"))
        self.assertEqual(b.life, 10)

    def test_a_stopped_stop_bonus_does_not_reach_the_stopper(self):
        # XU-Dr0ne v Smokey Cr: 12 - 7, the +3 Pillz were stopped.
        a, b = met((7, 2, "Stop Opp. Bonus", "Stop Opp. Ability"), (7, 3, "+3 Pillz", "Stop Opp. Bonus"), 2, 7)
        self.assertEqual((a.life, b.pillz), (11, 5))

    def test_a_team_effect_survives_a_stop(self):
        # Bengal with Timber: only the card's own ability goes.
        timber = card("Timber", 6, 5, "Leader", "Team: +1 Damage")
        for own in ("Power +3", "Damage +3"):
            _, b = met((9, 2, own, ""), (6, 5, "Stop Opp. Ability", ""), 3, 0, (timber,))
            self.assertEqual(b.life, 11)

    def test_a_copied_stop_effect_waits_for_a_stop(self):
        # Maslo v Curie: nothing stopped Maslo's ability, so no +4 Damage.
        _, b = met((8, 2, "", "Copy: Opp. Ability"), (7, 4, "Stop: Damage +4", ""))
        self.assertEqual(b.life, 12)


class EndOfRoundTests(unittest.TestCase):
    def test_the_order_does_not_depend_on_the_seat(self):
        lola = card("Lola Cr", 6, 3, ability="Defeat: +3 Life, Max. 10")
        oxen = card("Oxen", 7, 3, "Y", ability="-3 Opp. Life, Min 5")
        self.assertEqual(resolve(start((lola,), (oxen,), life=14), Move(0, 0), Move(0, 2)).players[0].life, 8)
        self.assertEqual(resolve(start((oxen,), (lola,), life=14), Move(0, 2), Move(0, 0)).players[1].life, 8)

    def test_cancel_life_only_silences_a_new_poison_or_heal_this_round(self):
        for text, target, after, later in (("Poison 1, Min 0", 1, 12, 11), ("Heal 1, Max. 20", 0, 12, 13)):
            s = start((card("P", 9, 0, ability=text), FILLER),
                      (card("C", 1, 0, "Y", ability="Cancel Opp. Life Modif."), FILLER))
            one = resolve(s, Move(0, 0), Move(0, 0))
            self.assertEqual(one.players[target].life, after)
            self.assertEqual(resolve(one, Move(1, 0), Move(1, 0)).players[target].life, later)

    def test_perfect_when_one_pill_fewer_loses_the_tie(self):
        horatio = card("Dr Horatio", 8, 0, ability="Perfect: +2 Life")
        for stars, life in ((2, 14), (4, 12)):      # fewer stars win a tie
            s = start((horatio,), (card("Opp", 8, 0, "Y", stars=stars),))
            self.assertEqual(resolve(s, Move(0, 3), Move(0, 2)).players[0].life, life)
        self.assertEqual(resolve(s, Move(0, 4), Move(0, 2)).players[0].life, 12)

    def test_perfect_goes_by_the_margin_even_at_a_minimum(self):
        # Galahad v Bella Ld, on video (match d396c2b2, round 3): 10 v 7 shows
        # PERFECT, though without its pill the "Min 8" still beat the 7.
        galahad = card("Galahad", 6, 0, ability="Attack +10", bonus="Perfect: +2 Life", stars=2)
        bella = card("Bella Ld", 7, 0, "Y", ability="-12 Opp Attack, Min 8", stars=3)
        for bid, life in ((0, 14), (1, 14), (2, 12)):
            s = start((galahad, galahad), (bella, bella))
            self.assertEqual(resolve(s, Move(0, bid), Move(0, 0)).players[0].life, life, bid)

    def test_perfection_and_fatal_killshot_keep_their_condition(self):
        self.assertEqual(set(parse_effect("Infiltrates(GHEIST): Fatal Killshot")[0].gates),
                         {"killshot", "infiltrates:GHEIST"})
        for text, enough, not_it in (("Perfection", 0, 9), ("Fatal Killshot", 1, 0)):
            s = start((card("K", 9, 1, ability=text),), (card("Opp", 5, 0, "Y"),))
            self.assertEqual(resolve(s, Move(0, enough), Move(0, 0)).players[1].life, 0)
            self.assertEqual(resolve(s, Move(0, not_it), Move(0, 0)).players[1].life, 11)

    def test_rebirth_returns_to_one_life(self):
        nemo = CATALOG.resolve("Nemo Cr", 3).card
        killer = card("Killer", 9, 9, "Y")
        one = resolve(start((nemo, FILLER), (killer, killer), life=5), Move(0, 0), Move(0, 0))
        self.assertEqual(one.players[0].life, 1)
        self.assertEqual(resolve(one, Move(1, 0), Move(1, 0)).players[0].life, 1)     # for the rest of the match
        s = start((nemo,), (card("Glibon Cr", 9, 0, "Y", ability="Perfection"),))
        self.assertEqual(resolve(s, Move(0, 0), Move(0, 0)).players[0].life, 1)
        # A later Regen replaces it; above 1 Life it does nothing.
        s = start((nemo, card("G", 1, 0, ability="Defeat: Regen 1, Max. 15")), (FILLER, killer), life=5)
        one = resolve(s, Move(0, 0), Move(0, 0))
        self.assertEqual(one.players[0].life, 5)
        self.assertEqual(resolve(one, Move(1, 0), Move(1, 0)).players[0].life, 0)

    def test_rebirth_comes_after_the_drains(self):
        nemo = CATALOG.resolve("Nemo Cr", 3).card
        for text in ("Poison 1, Min 0", "Toxin 1, Min 0", "Corrosion 1, Min 0"):
            effect = parse_effect(text)[0]
            slot = engine.PERSISTENT[effect.stat][1]
            running = Persistent(effect.stat, slot, -1, 0, 0, 10000, 1)
            for damage, life, left in ((9, 5, 1), (9, 1, 1), (0, 5, 4), (4, 5, 0), (0, 1, 0)):
                s = start((nemo, FILLER), (card("K", 9, damage, "Y"), FILLER), life=life)
                s = replace(s, players=(replace(s.players[0], effects=(running,)), s.players[1]))
                after = resolve(s, Move(0, 0), Move(0, 0)).players[0]
                self.assertEqual(after.life, left, (text, damage, life))       # the last two: the drain's own doing
                self.assertEqual({e.kind for e in after.effects}, {"rebirth", effect.stat})
                self.assertTrue(test_exact.SameAsTheEngineTests("compare").compare(s))
            # Started in the same round, by the card that knocks out.
            s = start((nemo, FILLER), (card("K", 9, 9, "Y", ability=text), FILLER), life=5)
            self.assertEqual(resolve(s, Move(0, 0), Move(0, 0)).players[0].life, 1, text)
            self.assertTrue(test_exact.SameAsTheEngineTests("compare").compare(s))


class LeaderTests(unittest.TestCase):
    REST = [("Peeps", 1), ("Dookor", 3)]
    THEIRS = [("Peeps", 1), ("Dookor", 3), ("Yolow", 2), ("Gravelsnout", 2)]
    RATSKY = [("Ratsky", 3), ("Yolow", 2), ("Dookor", 3), ("Peeps", 1)]        # leaves our Attack alone

    def test_memento_leaves_bonuses_alone(self):
        for third in (("Memento", 3), ("Rad", 5)):
            s = table([("Brok", 5), ("Avalanche", 1), third, ("Esmy&Thorcal Cr", 3)], self.RATSKY)
            self.assertEqual(attack(s, Move(0, 1), Move(0, 0)), 14)     # Frozn's Revenge is off
        s = table([("Esmy&Thorcal Cr", 3), ("Avalanche", 1), ("Memento", 3), ("Brok", 5)], self.RATSKY)
        self.assertEqual(attack(s, Move(0, 0), Move(0, 0)), 10)         # its own "Confidence: Power +4" is on

    def test_memento_goes_by_where_a_copied_effect_was_printed(self):
        def power(mine, theirs, *third, leader=1):
            """Our Attack without pillz: the card's Power after everything."""
            s = table([mine, mine, *third], theirs, leader)
            return attack(s, Move(0, 0), Move(0, 0))
        memento, none = [("Memento", 3), ("Peeps", 1)], [("Rad", 5), ("Peeps", 1)]
        # Ali (7, Oblivion: "Copy: Opp. Ability") plays second to "Courage: Power +3".
        award = [("A Award Cr", 3), ("Peeps", 1), ("Dookor", 3), ("Yolow", 2)]
        self.assertEqual(power(("Ali", 2), award, *memento), 10)
        self.assertEqual(power(("Ali", 2), award, *none), 7)
        # "Copy: Opp. Bonus" fetches Frozn's "Revenge: Power And Damage +2": still a bonus.
        copier = card("Copier", 7, 3, ability="Copy: Opp. Bonus")
        frozn = CATALOG.resolve("Brok", 5).card
        for third in ("Memento", 3), ("Rad", 5):
            for lost, total in ((None, 7), (True, 9)):
                s = State((Player((copier, *hand(third))), Player((frozn, frozn))), 0, 1, True)
                s = replace(s, players=(replace(s.players[0], last_won=None if lost is None else False), s.players[1]))
                self.assertEqual(attack(s, Move(0, 0), Move(0, 0)), total, (third, lost))

    def test_memento_frees_a_second_condition(self):
        def won(first, mate, leader=0, day=True):
            return resolve(table([(first, 2), mate] + self.REST, self.THEIRS, leader, day), Move(0, 8), Move(0, 0)).players
        # Graou "Day: Courage: +3 Life", played second.
        self.assertEqual(won("Graou", ("Memento", 3), 1)[0].life, 17)
        self.assertEqual(won("Graou", ("Rad", 5), 1)[0].life, 14)
        self.assertEqual(won("Graou", ("Memento", 3), 1, False)[0].life, 14)    # the clock still counts
        # Helsa "Conf.: Vict. Or Def.: -2 Opp. Life" in round 1.
        self.assertEqual(won("Helsa", ("Rad", 5))[1].life - won("Helsa", ("Memento", 3))[1].life, 2)

    def test_two_leaders_switch_off_hand_wide_abilities(self):
        for second, on in (("Rad", 5), True), (("Timber", 5), False):
            h = hand(("Solomon", 5), second, ("Ratsky", 1), ("Peeps", 1))
            self.assertEqual(bool(engine.passives(h, "tie_break")), on)
        # Jax Draven, 9 x 2; Sentinel's Attack +8 only by Robert Cobb's Bypass.
        for second, total in (("Rad", 5), 26), (("Solomon", 5), 18):
            s = table([("Jax Draven", 5), ("Robert Cobb", 5), second, ("Ratsky", 1)], self.RATSKY)
            self.assertEqual(attack(s, Move(0, 1), Move(0, 0)), total)

    def test_solomon_wins_the_match_on_equal_life(self):
        rest = [("Rad", 5), ("Ratsky", 1), ("Peeps", 1)]
        solomon, none, two = [("Solomon", 5)] + rest, [("Brok", 5)] + rest, [("Solomon", 5), ("Timber", 5)] + rest[:2]
        for mine, theirs, value in ((solomon, none, 1), (none, solomon, 0), (solomon, solomon, .5),
                                    (none, none, .5), (two, none, .5)):
            s = State(tuple(Player(hand(*h), 5, 0, (0, 1, 2, 3), True) for h in (mine, theirs)), 0, 5, True)
            self.assertEqual((planner._final(s), exact.win_chance(s), engine.evaluate(s)),
                             (value, value, (2 * value - 1) * 10000))
            shown = {1: "victory", .5: "draw", 0: "defeat"}
            self.assertEqual([VodScanner._outcome(r, s) for r in shown.values()], [v == value for v in shown])
        # And through the bid tables: round 4, no pillz.
        for lives in ((9, 9), (9, 8), (8, 9), (9, 10)):
            s = State(tuple(Player(hand(*h), life, 0, (0, 1, 2), True)
                            for h, life in zip((solomon, none), lives)), 0, 4, True)
            self.assertAlmostEqual(exact.win_chance(s), planner._final(resolve(s, Move(3, 0), Move(3, 0))), places=4)

    def test_simulate_counts_solomons_win_on_equal_life(self):
        one = lambda **c: [{"stars": 5, "clan": "X", "ability": "", **c}]
        for ability, tally in (("Tie-break", [2, 0, 0]), ("", [0, 0, 2])):
            players = [{"hand": one(name="Solomon", power=9, damage=5, ability=ability), "life": 9, "pillz": 0},
                       {"hand": one(name="Foe", power=1, damage=0), "life": 14, "pillz": 0}]
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "state.json"
                path.write_text(json.dumps({"players": players, "leader": 0, "round": 1, "day": True}))
                said = io.StringIO()
                with mock.patch("sys.argv", ["ur", "simulate", str(path), "--games", "2"]), contextlib.redirect_stdout(said):
                    command.main()
            last = json.loads(said.getvalue().splitlines()[-1])
            self.assertEqual([last[k] for k in ("wins", "losses", "draws")], tally)

    def test_hazard_removes_the_printed_abilities(self):
        # Two recorded rounds: Yolow won beside Administrator and got no
        # pillz ("Degrowth: +1 Pillz").
        foe = [("Ratsky", 1), ("Peeps", 1), ("Dookor", 3), ("Rad", 5)]
        for third, mate, pillz in ((("Dookor", 3), ("Administrator", 2), 5), (("Dookor", 3), ("Administrator", 1), 9),
                                   (("Dookor", 3), ("Brok", 5), 9), (("Timber", 5), ("Administrator", 2), 9)):
            s = table([("Yolow", 2), ("Gravelsnout", 2), third, mate], foe)
            self.assertEqual(resolve(s, Move(0, 7), Move(0, 0)).players[0].pillz, pillz)

    def test_morphun_gives_a_pill_before_rounds_two_to_four(self):
        morphun = CATALOG.resolve("Morphun", 5).card
        for round_no, life, left in ((1, 14, 9), (2, 14, 9), (3, 14, 9), (4, 14, 8), (1, 4, 8)):
            used = tuple(range(5 - round_no, 4))            # at 4 life the match is over
            s = State((Player((plain(0, 7), morphun, plain(1), plain(2)), 14, 9, used),
                       Player(tuple(plain(k) for k in range(4)), life, 9, used)), 0, round_no, True)
            self.assertEqual([p.pillz for p in resolve(s, Move(0, 1), Move(0, 1)).players], [left, 8])

    def test_eklore_takes_a_pill_down_to_four(self):
        eklore, morphun = hand(("Eklore", 5), ("Morphun", 5))
        for have, second, left in ((12, plain(1), 11), (5, plain(1), 4), (4, plain(1), 4), (2, plain(1), 2),
                                   (12, morphun, 12)):       # two Leaders cancel each other
            s = State((Player((plain(0), eklore, second, plain(2)), 14, 9),
                       Player(tuple(plain(k) for k in range(4)), 14, have)), 0, 1, True)
            self.assertEqual([p.pillz for p in resolve(s, Move(0, 0), Move(0, 0)).players], [9, left])

    def test_mr_big_duke_cancels_for_both_players(self):
        def play(stars, mine, theirs):
            duke, seen = CATALOG.resolve("Mr Big Duke", stars).card, {}
            s = State((Player((plain(0, 6, 4, mine), duke, plain(1), plain(2))),
                       Player((plain(0, 7 if stars == 1 else 6, 4, theirs), plain(1), plain(2), plain(3)))), 0, 1, True)
            after = resolve(s, Move(0, 1), Move(0, 0), seen)
            return seen["attack"], [(p.life, p.pillz) for p in after.players]
        self.assertEqual(play(1, "Power +3", "-2 Opp Power, Min 1")[0], (12, 7))
        for stars, mine, theirs in ((2, "+3 Life", "Defeat: +2 Life"), (3, "+3 Pillz", "Defeat: +2 Pillz"),
                                    (4, "Damage +3", "")):
            self.assertEqual(play(stars, mine, theirs)[1], [(14, 11), (10, 12)])


class CardDataTests(unittest.TestCase):
    OTHER = Card("Other", 5, 3, 3, "Plain")

    def played(self, c, day, bid=5, reply=3, other=OTHER):
        """(life, pillz) of both players after `c` met a plain card."""
        s = State((Player((c, other, other, other)), Player((other,) * 4)), 0, 1, day)
        return tuple(x for p in resolve(s, Move(0, bid), Move(0, reply)).players for x in (p.life, p.pillz))

    def test_igniss_copies_only_against_oculus_or_sakrohm(self):
        igniss = CATALOG.resolve("Igniss", 3, 8, 5).card
        for clan, damage in (("Oculus", 2), ("Sakrohm", 2), ("Hive", 5), ("Vortex", 5)):
            theirs = tuple(Card("X" + c, 7, 2, 3, c) for c in ("Junkz", clan, "Junkz", "Junkz"))
            after = resolve(State((Player((igniss,) * 4), Player(theirs)), 0, 1, True), Move(0, 5), Move(0, 0))
            self.assertEqual(after.players[1].life, 14 - damage, clan)

    def test_day_abilities_change_at_night(self):
        nox, mkali, lyra = hand(("Nox Ld", 4), ("MKali", 4), ("Lyra", 3))
        self.assertEqual(self.played(nox, True), (14, 7, 10, 7))
        self.assertEqual(self.played(nox, False), (14, 9, 10, 9))      # +2 Pillz
        self.assertEqual(self.played(nox, False, 1, 0), (14, 12, 10, 12))      # 11 + 2, Max. 12
        self.assertEqual(self.played(mkali, True), (14, 9, 8, 9))
        self.assertEqual(self.played(mkali, False), (16, 7, 8, 9))     # +2 Life
        self.assertEqual(self.played(lyra, False), (14, 7, 9, 9))      # -2 Opp. Life

    def test_the_live_catalog_knows_the_night_half_too(self):
        live = Catalog(allow_star_fallback=True)
        for (name, stars, power, damage), text in NIGHT_HALVES.items():
            for c in (CATALOG.resolve(name, stars, power, damage).card, live.identify(name, False, (power, damage, stars))):
                self.assertEqual((c.stars, c.power, c.damage), (stars, power, damage))
                for e in parse_effect(text):
                    self.assertIn(e, c.ability, name)

    def test_crook_cr_costs_the_opponent_at_night(self):
        crook, other = CATALOG.resolve("Crook Cr", 5).card, Card("Other", 7, 3, 3, "Plain")
        for bid, reply, night, day in ((5, 0, (14, 7, 5, 11), (15, 8, 6, 12)), (0, 5, (11, 12, 13, 6), (12, 13, 14, 7))):
            self.assertEqual(self.played(crook, False, bid, reply, other), night)
            self.assertEqual(self.played(crook, True, bid, reply, other), day)


class SolvedBoardsTests(unittest.TestCase):
    def test_boards_solved_under_other_rules_are_refused(self):
        s = State((Player(tuple(plain(k) for k in range(4)), 14, 9, (0,), True),
                   Player(tuple(plain(k) for k in range(4)), 14, 9, (0,), False)), 1, 2, True)
        rows = [(s, exact.np.array([[14], [14], [9], [9]]), exact.np.array([.5]))]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test-00000.pkl"
            for rules in ({}, {"rules": "persistent-suite-v3"}):
                path.write_bytes(pickle.dumps({"share": .25, "rows": rows, **rules}))
                (Path(folder) / f"test-00000-v{round_two.VERSION}.npz").write_bytes(b"inputs of the old rules")
                with self.assertRaisesRegex(ValueError, "other rules"):
                    round_two._inputs_of(path)
                with self.assertRaisesRegex(ValueError, "other rules"):
                    round_two.generate(0, 1, folder)
            path.write_bytes(pickle.dumps({"rules": engine.ENGINE_REVISION, "share": .25, "rows": rows}))
            for _ in range(2):                              # made, then read back
                self.assertEqual(round_two._inputs_of(path)["value"].tolist(), [.5])
            with mock.patch.object(round_two, "ENGINE_REVISION", "next"), self.assertRaises(ValueError):
                round_two._inputs_of(path)


class EveryRuleTests(unittest.TestCase):
    """Random boards of the cards these rules are about."""

    @classmethod
    def setUpClass(cls):
        cls.cards = [c for c in test_exact.every_card() if c.clan == "Leader" or any(
            e.stat.startswith(("stop_", "protect_", "copy_", "cancel_life", "cancel_pillz")) or e.stat in ("ko", "rebirth")
            or {"stop", "perfect", "killshot", "night"} & {e.condition, *e.gates} for e in c.ability + c.bonus)]
        cls.by_clan = {}
        for c in cls.cards:
            cls.by_clan.setdefault(c.clan, []).append(c)

    def boards(self, seed, count):
        rng = random.Random(seed)
        for _ in range(count):
            yield rng, test_exact.board(rng, self.cards, self.by_clan, rng.randint(1, 4))

    def test_the_bid_tables_agree_with_the_engine(self):
        compare = test_exact.SameAsTheEngineTests("compare").compare
        self.assertGreater(sum(compare(s) for _, s in self.boards(5, 120)), 90)

    def test_the_two_seats_mirror(self):
        done = 0
        for rng, s in self.boards(6, 3000):
            moves = [rng.choice(engine.legal_moves(s, side)) for side in range(2)]
            try:
                after = resolve(s, *moves)
            except ValueError:
                continue
            self.assertEqual(resolve(mirrored(s), *moves[::-1]), mirrored(after), (s, moves))
            done += 1
        self.assertGreater(done, 2500)


if __name__ == "__main__":
    unittest.main()
