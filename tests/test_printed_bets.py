"""Since 13 Dec 2026 the game prints each bet on the played card ("x6 ROUND 1")
over a bar: yellow for the card played first, blue for the answer."""
import unittest
from pathlib import Path

try:
    import cv2  # noqa: F401
    import rapidocr_onnxruntime  # noqa: F401
    from PIL import Image
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False

FRAMES = Path(__file__).parent / "fixtures" / "frames"


@unittest.skipUnless(HAVE_OCR, "local OCR not installed")
class PrintedBetTests(unittest.TestCase):
    def test_round_three_shows_the_bets_of_rounds_one_and_two(self):
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader()
        reader.capture = Image.open(FRAMES / "printed_bets.jpg").convert("RGB")
        board = reader.capture.resize((1318, 744))
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual(bets, [[None, 5, None, 4], [None, 6, 5, None]])
        led = [[reader.printed_lead(board, x, side) if bet is not None else None
                for x, bet in zip(reader.CENTERS, bets[side])] for side in (0, 1)]
        self.assertEqual(led, [[None, False, None, True], [None, False, True, None]])

    def test_a_played_card_with_gold_behind_its_stars(self):
        # Live, 16 Dec 2026: the gold statue behind the opponent's leftmost
        # card lit its star test, so Krudo&Kravian (bet 7, round 2) looked
        # unplayed and round 3 got no advice. Player names are blacked out.
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader()
        reader.capture = Image.open(FRAMES / "statue_behind_played_card.jpg").convert("RGB")
        board = reader.capture.resize((1318, 744))
        self.assertFalse(reader.grey_card(board, reader.CENTERS[0], 1))
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual(bets[1][0], 7)
        self.assertEqual([b is not None for b in bets[0]], [False, True, True, False])
        self.assertEqual([b is not None for b in bets[1]], [True, False, True, False])

    def board(self, name):
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(catalog=Catalog(allow_star_fallback=True))
        reader.capture = Image.open(FRAMES / name).convert("RGB")
        return reader, reader.capture.resize((1318, 744))

    # Live, 23 Dec 2026, on a 1318-wide capture; player names are blacked out.
    def test_a_played_card_among_coloured_scenery(self):
        # Blue and red scenery beside Omicron (round 1, x4) passed for its stat
        # icons, and Kusm's art for a pill marker: 38 s of round 3 without advice.
        reader, board = self.board("browser_dec26_played_among_scenery.jpg")
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual([b is not None for b in bets[0]], [True, False, False, True])
        self.assertEqual([b is not None for b in bets[1]], [True, False, False, True])
        self.assertEqual((bets[0][0], bets[0][3], bets[1][3]), (5, 0, 3))

    def test_an_ld_card_in_hand_has_white_stars_and_pink_icons(self):
        reader, board = self.board("browser_dec26_ld_in_hand.jpg")
        bets = [[reader.played_pillz(board, x, side) for x in reader.CENTERS] for side in (0, 1)]
        self.assertEqual([b is not None for b in bets[0]], [True, False, True, False])
        self.assertEqual([b is not None for b in bets[1]], [True, False, False, True])
        self.assertEqual((bets[0][0], bets[0][2], bets[1][3]), (6, 0, 2))

    def test_a_purple_lead_without_a_readable_marker_is_in_hand(self):
        # Dark Eloxia, their lead: "count is unreadable" on 36 frames in a row.
        reader, board = self.board("browser_dec26_purple_lead.jpg")
        self.assertIsNone(reader.played_pillz(board, reader.CENTERS[0], 1))
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.observed_card), (2, 0))
        self.assertEqual([p.used for p in found.state.players], [(2,), (3,)])

    def test_a_title_is_never_read_upside_down(self):
        # "RHIZOM NOEL" came out as "ON NOZIH": no advice in all of round 1.
        reader, board = self.board("browser_dec26_title_upside_down.jpg")
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual(found.state.players[1].hand[2].name, "Rhizom Noel")
        self.assertEqual(found.state.players[1].hand[1].name, "Miss Ysmereth")

    def test_the_end_of_a_club_name_is_not_a_card(self):
        # "ger" (of "Hunger") stood in for Dobbs Ld, without his ability.
        reader, board = self.board("browser_dec26_club_over_title.jpg")
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual(found.state.players[1].hand[0].name, "Dobbs Ld")

    def test_a_card_under_the_mouse_is_not_their_lead(self):
        # Excess Ld was only hovered: the first move is ours.
        reader, board = self.board("browser_dec26_hovered_opponent.jpg")
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.state.leader, found.observed_card), (1, 0, None))

    def test_a_shiny_card_keeps_its_level(self):
        # White stars with a blue rim were counted as one, and the damage digit
        # stuck out of its box: Kusm 6/3 (2 stars) was played as 6/2 (1 star).
        reader, board = self.board("browser_dec26_shiny_stars.jpg")
        found = reader.board(board, allow_mid_match=True)
        kusm = found.state.players[1].hand[2]
        self.assertEqual((kusm.name, kusm.power, kusm.damage, kusm.stars), ("Kusm", 6, 3, 2))
        x, row = reader.CENTERS[2], reader.CARD_ROWS[1]
        self.assertEqual(reader.stars(board, x, row[3]), 2)
        self.assertEqual(reader.number(board, reader.stat_box(x, row[2] + reader.DAMAGE_RISE, True)), 3)

    def test_joined_in_round_2_beside_their_lead(self):
        # Gregor Ld's 9 read as 1 on his smaller card: he became 9/5, 5 stars.
        reader, board = self.board("browser_dec26_joined_beside_lead.jpg")
        gregor = reader.board(board, allow_mid_match=True).state.players[1].hand[1]
        self.assertEqual((gregor.name, gregor.power, gregor.damage, gregor.stars), ("Gregor Ld", 9, 4, 4))
        self.assertEqual(gregor.ability[0].stat, "cancel_power")

    def test_joined_in_round_2_with_cards_already_played(self):
        # By name alone they were taken at their top level: 7/5 and 8/4.
        reader, board = self.board("browser_dec26_joined_round2.jpg")
        found = reader.board(board, allow_mid_match=True).state
        self.assertEqual([p.used for p in found.players], [(3,), (1,)])
        for card, seen in ((found.players[0].hand[3], ("Scylla Cr", 6, 3, 2)), (found.players[1].hand[1], ("Caballine", 8, 2, 2))):
            self.assertEqual((card.name, card.power, card.damage, card.stars), seen)

    def test_a_card_with_white_stars_shrunk_beside_their_lead(self):
        # Dark Kerozinn, in hand, was taken for played (25 Dec 2026): 11 frames
        # of round 2 without advice.
        reader, board = self.board("browser_dec26_white_stars_shrunk.jpg")
        self.assertEqual([[reader.grey_card(board, x, side) for x in reader.CENTERS] for side in (0, 1)],
                         [[False, False, False, True], [True, False, False, False]])
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.observed_card), (2, 2))
        self.assertEqual([p.used for p in found.state.players], [(3,), (0,)])

    def test_round_one_that_the_game_calls_round_two(self):
        # Live, 26 Dec 2026, a bug of the game: "ROUND 2 / 4" from the start,
        # and Moloss, their lead, grey with "x0" before we had played.
        reader, board = self.board("browser_dec26_round_one_called_two.jpg")
        first = reader.board(board, allow_mid_match=True)
        self.assertEqual((first.state.round, first.state.leader, first.observed_card), (1, 1, 0))
        self.assertEqual([p.used for p in first.state.players], [(), ()])
        self.assertEqual(first.state.players[1].hand[0].name, "Moloss")
        self.assertEqual(reader.round_seen, 1)
        # The next frame of that turn is still round 1.
        again = reader.board(board.copy(), first.state, allow_mid_match=True)
        self.assertEqual((again.state.round, again.observed_card), (1, 0))
        # Then the real round 2, with the same number on it.
        reader.capture = Image.open(FRAMES / "browser_dec26_real_round_two_after_it.jpg").convert("RGB")
        second = reader.board(reader.capture.resize((1318, 744)), first.state, allow_mid_match=True)
        self.assertEqual((second.state.round, second.state.leader), (2, 0))
        self.assertEqual([p.used for p in second.state.players], [(2,), (0,)])
        self.assertEqual([p.last_won for p in second.state.players], [True, False])

    # Live, 27 Dec 2026; names are blacked out.
    def test_life_is_read_by_its_icon_from_the_first_frame(self):
        # The old box cut our "14" to "1", and it was believed all match.
        reader, board = self.board("browser_dec27_life_cut_to_one.jpg")
        first = reader.board(board, allow_mid_match=True).state
        self.assertEqual([(p.life, p.pillz) for p in first.players], [(14, 12), (14, 12)])

    def test_a_raised_first_card_under_a_long_name(self):
        # Ahkab Cr's title is half covered; their other three stand lower.
        reader, board = self.board("browser_dec27_lead_under_long_name.jpg")
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.state.leader, found.observed_card), (3, 1, 0))
        # Nothing is raised on a board where the first move is ours.
        reader, board = self.board("browser_dec27_life_cut_to_one.jpg")
        self.assertIsNone(reader.board(board, allow_mid_match=True).observed_card)

    def test_a_green_lit_capsule_glows_whole(self):
        reader, board = self.board("browser_dec27_green_capsule.jpg")
        self.assertEqual(reader.read_resources(board),
                         {"our_life": 10, "our_pillz": 8, "opponent_life": 12, "opponent_pillz": 7})

    def test_a_blue_lit_capsule_glows_whole(self):
        # Live, 28 Dec 2026: Segar's Dope lit their pillz blue all through round 4.
        reader, board = self.board("browser_dec28_blue_capsule.jpg")
        self.assertEqual(reader.read_resources(board),
                         {"our_life": 10, "our_pillz": 5, "opponent_life": 9, "opponent_pillz": 4})

    def test_the_stake_panel_prints_its_round(self):
        from urban_rivals.vision import VisionSession, normalize
        reader, board = self.board("browser_dec28_round_three_panel.jpg")
        self.assertEqual(normalize(reader.text(board, VisionSession.PANEL_ROUND, .5)), "round34")

    def test_a_card_whose_numbers_and_stars_disagree_is_looked_at_again(self):
        # Live, 28 Dec 2026: this foil Wez Cr was kept all match at 1 star, 2/1.
        from urban_rivals.vision import RecognitionError
        reader, board = self.board("browser_dec28_foil_card.jpg")
        wez = reader.board(board, allow_mid_match=True).state.players[1].hand[1]
        self.assertEqual((wez.name, wez.stars, wez.power, wez.damage), ("Wez Cr", 2, 7, 2))
        reader, board = self.board("browser_dec28_foil_card.jpg")
        number, spot = reader.number, reader.stat_box(reader.CENTERS[1], 0)[0]

        def no_power(image, box, *more):
            if box[0] == spot and box[3] - box[1] > .06:        # his power, not his damage
                raise RecognitionError("unreadable")
            return number(image, box, *more)
        stars = reader.stars
        reader.number = no_power
        reader.stars = lambda image, x, y: 1 if x == reader.CENTERS[1] else stars(image, x, y)
        for _ in range(2):
            with self.assertRaisesRegex(RecognitionError, "numbers and stars disagree"):
                reader.board(board, allow_mid_match=True)
        self.assertEqual(reader.board(board, allow_mid_match=True).state.players[1].hand[1].stars, 1)     # not for ever

    def test_a_refund_the_bar_does_not_show(self):
        # The game's bug again: the match opened on "ROUND 2 / 4", C-Ortez lost
        # with 5 and got 4 back, but the bar said 7 until the stake panel opened.
        reader, board = self.board("browser_dec27_opened_on_round_two.jpg")
        first = reader.board(board, allow_mid_match=True).state
        self.assertEqual((first.round, first.leader), (1, 0))
        reader.capture = Image.open(FRAMES / "browser_dec27_refund_not_on_the_bar.jpg").convert("RGB")
        second = reader.board(reader.capture.resize((1318, 744)), first, allow_mid_match=True)
        self.assertEqual([(p.life, p.pillz) for p in second.state.players], [(10, 11), (14, 6)])
        self.assertEqual(second.bar_lags, (7, 11))
        self.assertEqual(second.spent[0][2], 5)
        # Every later frame of the round too.
        again = reader.board(reader.capture.resize((1318, 744)).copy(), second.state, allow_mid_match=True)
        self.assertEqual(again.state.players[0].pillz, 11)

    def test_a_refund_is_only_worked_out_in_a_match_with_the_bug(self):
        reader, board = self.board("browser_dec27_opened_on_round_two.jpg")
        first = reader.board(board, allow_mid_match=True).state
        reader._called_two = False
        reader.capture = Image.open(FRAMES / "browser_dec27_refund_not_on_the_bar.jpg").convert("RGB")
        second = reader.board(reader.capture.resize((1318, 744)), first, allow_mid_match=True)
        self.assertEqual((second.state.players[0].pillz, second.bar_lags), (7, None))

    def test_the_hud_in_a_window_of_another_size(self):
        # Live, 23 Dec 2026: the window grew to 1767 wide in round 2. The cards
        # grow with it, the HUD does not: no life was read again, no advice given.
        reader, board = self.board("browser_dec26_big_window.jpg")
        self.assertAlmostEqual(reader._hud_zoom(board), 1318 / 1767, delta=.03)
        self.assertIs(reader.day(board), True)
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.state.leader, found.observed_card), (3, 1, 2))
        self.assertEqual([(p.life, p.pillz, p.used) for p in found.state.players], [(10, 11, (2, 3)), (11, 12, (0, 1))])
        # Also without the full-size capture.
        reader.capture, reader._zoom_cache, reader._hud_cache = None, None, None
        self.assertEqual(reader.read_resources(board.copy()),
                         {"our_life": 10, "our_pillz": 11, "opponent_life": 11, "opponent_pillz": 12})
        reader, board = self.board("browser_dec26_small_window.jpg")
        self.assertEqual(reader._hud_zoom(board), 1)
        self.assertEqual(reader.read_resources(board),
                         {"our_life": 14, "our_pillz": 10, "opponent_life": 13, "opponent_pillz": 12})

    def test_the_hud_in_a_full_4k_window(self):
        # Made from the frame above: the board enlarged, the HUD's pixels kept.
        reader, board = self.board("browser_dec26_big_window.jpg")
        small = reader.capture
        W, H = 3840, round(3840 * small.height / small.width)
        big = small.resize((W, H))
        w, h = small.size
        top, side = round(.1 * h), w // 2
        big.paste(small.crop((0, 0, side, top)), (0, 0))
        big.paste(small.crop((side, 0, w, top)), (W - (w - side), 0))
        big.paste(small.crop((side, h - top, w, h)), (W - (w - side), H - top))
        reader.capture = big
        self.assertEqual(reader.read_resources(big.resize((1318, 744))),
                         {"our_life": 10, "our_pillz": 11, "opponent_life": 11, "opponent_pillz": 12})

    def test_the_older_clients_larger_hud_still_reads(self):
        reader, board = self.board("forfeit_partial_round4.png")
        self.assertGreater(reader._hud_zoom(board), 1)
        self.assertEqual(reader.read_resources(board),
                         {"our_life": 10, "our_pillz": 0, "opponent_life": 3, "opponent_pillz": 6})

    def test_the_hud_at_its_usual_size_is_left_alone(self):
        for name in ("browser_dec26_club_over_title.jpg", "browser_dec26_we_lead_r2.jpg", "browser_dec26_green_hud.jpg"):
            reader, board = self.board(name)
            self.assertEqual(reader._hud_zoom(board), 1, name)

    def test_a_name_read_faintly_beside_a_club_name(self):
        reader, board = self.board("browser_dec26_faint_title.jpg")
        hand = reader.board(board, allow_mid_match=True).state.players[1].hand
        self.assertEqual([c.name for c in hand], ["Dobbs Ld", "Sigma Cr", "Aviria Ld", "Judge Scare"])
        self.assertEqual((hand[1].stars, hand[1].ability[0].amount), (2, -2))      # Poison 2 since Dec 2026

    def test_a_lead_whose_title_the_club_name_runs_into(self):
        # Read as "TECR RUTUS": Brutus, their lead in round 2.
        reader, board = self.board("browser_dec26_club_over_lead.jpg")
        found = reader.board(board, allow_mid_match=True)
        self.assertEqual((found.state.round, found.observed_card), (2, 0))
        self.assertEqual(found.state.players[1].hand[0].name, "Brutus")


@unittest.skipUnless(HAVE_OCR, "local OCR not installed")
class BetLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import numpy as np
        with np.load(FRAMES.parent / "bet_labels.npz") as data:
            cls.numbers, cls.windows = data["numbers"].tolist(), data["windows"]

    def test_reads_every_digit_from_both_card_sizes(self):
        from urban_rivals.bet_label import read
        self.assertEqual(set(self.numbers), set(range(1, 9)))
        self.assertEqual([read(w) for w in self.windows], self.numbers)

    def test_a_bet_of_two_digits_does_not_pass_for_one(self):
        # None was seen live: another label's digit is drawn after an "x1".
        from urban_rivals.bet_label import capsule, read
        for i, one in enumerate(self.windows):
            if self.numbers[i] != 1:
                continue
            x, y, w, h = capsule(one)
            for j, other in enumerate(self.windows):
                ox, oy, ow, oh = capsule(other)
                if self.numbers[j] == 1 or abs(oh - h) > 1:
                    continue
                unit, two = h / 18, one.copy()
                size, wide = int(18 * unit), int(12 * unit)
                source = other[oy:oy + size, int(ox + ow + 7.8 * unit):][:, :wide]
                left = int(x + w + (8.8 + 6.5) * unit)
                place = two[y:y + size, left:left + wide]
                source = source[:place.shape[0], :place.shape[1]]
                ink = source.min(axis=2) > 150
                place[:source.shape[0], :source.shape[1]][ink] = source[ink]
                self.assertIsNone(read(two), (self.numbers[j], i, j))

    def test_nothing_without_a_capsule(self):
        import numpy as np
        from urban_rivals.bet_label import read
        self.assertIsNone(read(np.full((55, 96, 3), 90, np.uint8)))


if __name__ == "__main__":
    unittest.main()
