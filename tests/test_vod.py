"""VOD mode: recorded-stream frames.

vod_*.png are single frames from "Simple_dead - Urban Rivals Play EFC 09/25
part 36" (older "Urban Rivals World" client, 1280x606). modern_overlay_r1.png
is a 1280x720 frame of the newer client from a Mini__Macho stream, with the
webcam/chat column blacked out. modern_frame_hud.png is a 1036x720 frame from
Simple_dead part 71 (newer client, HUD at the window edges, outside the
board), with the middle blacked out. modern_card_defeat_text.jpg and
modern_victory.jpg are frames from part 60. world_full_screen_r1.jpg is a
full-screen World frame from part 32. modern_bar_hud_r2.jpg is from part 55
(banner at the top, life/pillz bars). modern_poisoned_hud.jpg is a part 60
frame whose opponent heart is green (poisoned), middle blacked out;
modern_poison_badge_hud.jpg adds the green POISON badge (top right).
modern_r3_before_cover.png and modern_r4_covered_banner.png are part 68 frames
(734 s, 757.8 s): round 3, then round 4 with a dealt card-back over the banner
and a title. french_hud.jpg is a 1920x1080 frame of the French client (thegrindguyyy), middle
blacked out. Not video files.
"""
import json
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

import numpy as np

from urban_rivals.engine import Card, Move, Player, State, resolve
from urban_rivals.recorder import MatchRecorder
from urban_rivals.vision import Board
from urban_rivals.vod import (TaggedRecorder, VodScanner, banner_geometry, crop_canvas,
                              find_panel, names_geometry, table)

FRAMES = Path(__file__).parent / "fixtures" / "frames"


def rapidocr_available():
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def load(name):
    import cv2
    frame = cv2.imread(str(FRAMES / name))
    if frame is None:
        raise FileNotFoundError(name)
    return frame


class PanelTests(unittest.TestCase):
    def test_finds_board_panel_inside_stream_frame(self):
        panel = find_panel(load("vod_r1_lead.png"))
        self.assertIsNotNone(panel)
        for got, want in zip(panel, (191, 48, 888, 506)):
            self.assertLessEqual(abs(got - want), 3)

    def test_no_panel_in_blank_frame(self):
        self.assertIsNone(find_panel(np.zeros((606, 1280, 3), np.uint8)))


def quad(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class CanvasFitTests(unittest.TestCase):
    def test_banner_ends_give_scale_and_offset(self):
        # Reference banner scaled by .5 and moved to (100, 40).
        found = [(quad(100 + 389 / 2, 40 + 360 / 2, 100 + 564 / 2, 40 + 386 / 2), "ROUND 1/4", .99),
                 (quad(100 + 614 / 2, 40 + 362 / 2, 100 + 784 / 2, 40 + 385 / 2), "YOUR TURN", .99),
                 (quad(100 + 841 / 2, 40 + 361 / 2, 100 + 922 / 2, 40 + 387 / 2), "00:45", .99)]
        x0, y0, scale = banner_geometry(found)
        self.assertAlmostEqual(scale, .5, places=3)
        self.assertAlmostEqual(x0, 100, delta=1)
        self.assertAlmostEqual(y0, 40, delta=1)

    def test_clock_on_another_line_or_scale_is_ignored(self):
        round_text = (quad(389, 360, 564, 386), "ROUND 2/4", .99)
        turn = (quad(614, 362, 784, 385), "YOUR TURN", .99)
        # The HUD clock in the top-right corner is not the banner's.
        self.assertIsNone(banner_geometry([round_text, turn, (quad(1079, 19, 1150, 51), "02:04", .99)]))
        # Same line but far away: the implied scale disagrees with the text height.
        self.assertIsNone(banner_geometry([round_text, turn, (quad(2500, 360, 2600, 386), "00:45", .99)]))
        self.assertIsNone(banner_geometry([round_text, turn]))
        # "OPPONENT'S TURN" is longer and moves the clock: not used for the fit.
        self.assertIsNone(banner_geometry([round_text, (quad(600, 362, 830, 385), "OPPONENT'S TURN", .99),
                                           (quad(870, 361, 951, 387), "00:45", .99)]))
        self.assertIsNotNone(banner_geometry([round_text, turn, (quad(841, 361, 922, 387), "00:45", .99)]))

    def test_board_fitted_from_card_names_when_banner_keeps_its_size(self):
        # Simple_dead part 71: the banner implies scale .61, the card names .76.
        def name(cx, cy, text):
            return (quad(cx - 30, cy - 8, cx + 30, cy + 8), text, .99)
        found = [name(238, 130, "DUDLEYLD"), name(427, 131, "MALFASS"), name(615, 131, "IMPERASLOANECR"),
                 name(802, 131, "WILKINSON"), name(990, 83, "Forfeit"),
                 name(238, 387, "EWA SWODOBA"), name(427, 387, "LAFLEUR"), name(616, 387, "MOKRA")]
        x0, y0, scale = names_geometry(found, (117, 120, .606))
        self.assertAlmostEqual(scale, .766, delta=.01)
        self.assertAlmostEqual(x0 + 314 * scale, 238, delta=3)
        self.assertAlmostEqual(y0 + 92 * scale, 130.5, delta=3)
        # Missing the first card on both rows: the shift that centres the board wins.
        x1, _, _ = names_geometry([t for t in found if t[1] not in ("DUDLEYLD", "EWA SWODOBA")]
                                  + [name(804, 387, "TARA")], (117, 120, .606))
        self.assertAlmostEqual(x1, x0, delta=4)
        # One name per row is not enough.
        self.assertIsNone(names_geometry(found[:1] + found[5:6], (117, 120, .606)))

    def test_identity_crop_keeps_reference_canvas(self):
        import cv2
        frame = load("advisor_round1.png")
        image = np.array(crop_canvas(frame, (0.0, 0.0, 1.0)))
        self.assertTrue(np.array_equal(image, cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class ModernFrameTests(unittest.TestCase):
    def test_overlay_stream_frame_reads_full_board(self):
        from urban_rivals.vod import ModernReader, locate_canvas
        reader = ModernReader()
        frame = load("modern_overlay_r1.png")
        geometry = locate_canvas(frame, reader.ocr)
        self.assertIsNotNone(geometry)
        for got, want, tolerance in zip(geometry, (302, 2, .737), (4, 4, .01)):
            self.assertAlmostEqual(got, want, delta=tolerance)
        image = crop_canvas(frame, geometry)
        reader.calibrate(image)
        self.assertTrue(1300 <= 1318 / reader.hud_scale <= 1420)
        board = reader.board(image, allow_mid_match=True)
        ours, theirs = board.state.players
        self.assertEqual((ours.life, ours.pillz, theirs.life, theirs.pillz), (14, 12, 14, 12))
        self.assertEqual([c.name for c in ours.hand], ["Felynn", "Forty2", "Fowl", "Dark Sylth"])
        self.assertEqual([c.name for c in theirs.hand], ["Bapho Ld", "Madabook", "Phelemon", "Tervel"])
        self.assertEqual((board.state.round, board.observed_card), (1, 1))

    def test_banner_at_top_and_bar_hud(self):
        """Simple_dead part 55: "Round n/4 · mm:ss" and "Opponent's turn" at
        the top, "Your turn" at the bottom, life/pillz at the ends of bars
        (pillz in yellow), and card rows squeezed together."""
        from urban_rivals.vod import ModernReader, crop_canvas, frame_hud_boxes, locate_canvas
        reader = ModernReader()
        frame = load("modern_bar_hud_r2.jpg")
        self.assertIsNotNone(frame_hud_boxes(frame, bar=True))
        geometry = locate_canvas(frame, reader.ocr)
        for got, want, tolerance in zip(geometry, (-.7, 60.8, .763), (4, 4, .01)):
            self.assertAlmostEqual(got, want, delta=tolerance)
        reader.frame = frame
        image = crop_canvas(frame, geometry)
        self.assertEqual(reader.banner(image), "ROUND 2/4 YOUR TURN")
        self.assertTrue(reader.top_banner)
        board = reader.board(image, allow_mid_match=True)
        ours, theirs = board.state.players
        self.assertEqual((ours.life, ours.pillz, theirs.life, theirs.pillz), (14, 6, 9, 8))
        self.assertEqual([c.name for c in ours.hand], ["Brainda", "Dr Sheleto", "Igniss", "Klawz"])
        self.assertEqual(board.state.round, 2)

    def test_round_four_board_under_a_flying_card_back(self):
        """Part 68: the card-back flies over "ROUND 4/4" and one title while
        the last board is up; the round follows the accepted round-3 board
        and the fixed hand gives the covered card."""
        from urban_rivals.vod import ModernReader, crop_canvas, locate_canvas
        reader = ModernReader()
        frame = load("modern_r3_before_cover.png")
        geometry = locate_canvas(frame, reader.ocr)
        reader.frame = frame
        image = crop_canvas(frame, geometry)
        reader.calibrate(image)
        first = reader.board(image, allow_mid_match=True)
        self.assertEqual(first.state.round, 3)
        frame = load("modern_r4_covered_banner.png")
        reader.frame = frame
        image = crop_canvas(frame, geometry)
        self.assertNotIn("ROUND", reader.banner(image).upper())
        board = reader.board(image, first.state, allow_mid_match=True)
        self.assertEqual(board.state.round, 4)
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(9, 2), (15, 2)])
        self.assertEqual([c.name for c in board.state.players[0].hand],
                         [c.name for c in first.state.players[0].hand])
        # Live play waits for a clean frame instead.
        self.assertIsNone(reader.board(image, first.state))

    def test_hud_at_window_edges_is_read_from_the_frame(self):
        from urban_rivals.vod import ModernReader, frame_hud_boxes
        frame = load("modern_frame_hud.png")
        boxes = frame_hud_boxes(frame)
        self.assertEqual(set(boxes), {"our_life", "our_pillz", "opponent_life", "opponent_pillz"})
        self.assertLess(boxes["opponent_life"][3], .1)
        self.assertGreater(boxes["our_life"][1], .9)
        self.assertLess(boxes["our_pillz"][2], boxes["our_life"][0])
        reader = ModernReader()
        reader.frame = frame
        reader.frame_hud = True
        self.assertEqual(reader.read_resources(None),
                         {"opponent_life": 8, "opponent_pillz": 9, "our_life": 11, "our_pillz": 6})
        # A poisoned player's heart is green.
        reader.frame = load("modern_poisoned_hud.jpg")
        self.assertEqual(reader.read_resources(None),
                         {"opponent_life": 13, "opponent_pillz": 11, "our_life": 16, "our_pillz": 10})
        # The green POISON badge is not a second heart.
        reader.frame = load("modern_poison_badge_hud.jpg")
        self.assertEqual(reader.read_resources(None),
                         {"opponent_life": 11, "opponent_pillz": 9, "our_life": 12, "our_pillz": 10})
        # The French window puts the pill icon nearer the heart.
        reader.frame = load("french_hud.jpg")
        self.assertEqual(reader.read_resources(None),
                         {"opponent_life": 14, "opponent_pillz": 12, "our_life": 14, "our_pillz": 12})
        # The ability "Defeat: +2 Life" is not the match result; the title is.
        reader.frame = load("modern_card_defeat_text.jpg")
        self.assertIsNone(reader.result(None))
        reader.frame = load("modern_victory.jpg")
        self.assertEqual(reader.result(None), "victory")
        reader.frame = load("modern_draw.jpg")     # part 61 at 500 s
        self.assertEqual(reader.result(None), "draw")
        self.assertEqual(reader.result_lives(), (4, 4))
        # A tied clash stamps "ÉGALITÉ" on the round's card: not the result.
        reader.frame = load("french_tie_stamp.jpg")    # thegrind at 3267 s
        self.assertIsNone(reader.result(None))
        # Two digits beside the heart: a box sized for one cut "10" to "0".
        reader.frame = load("french_victory_ten.jpg")   # thegrind at 504 s
        self.assertEqual(reader.result(None), "victory")
        self.assertEqual(reader.result_lives(), (10, 0))
        # Without exactly one heart per row there is nothing to read.
        blank = frame.copy()
        blank[:40] = 0
        self.assertIsNone(frame_hud_boxes(blank))


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class WorldFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from urban_rivals.vod import WorldReader
        cls.reader = WorldReader()

    def image(self, name):
        from urban_rivals.vod import crop_board
        frame = load(name)
        return crop_board(frame, find_panel(frame))

    def test_full_screen_client_without_panel_border(self):
        """Simple_dead part 32: the World client fills the frame, so there is
        no border to find; the padded full frame is the panel."""
        from urban_rivals.vod import WorldReader, crop_board, full_screen_panel
        frame = load("world_full_screen_r1.jpg")
        self.assertIsNone(find_panel(frame))
        panel = full_screen_panel(frame)
        self.assertEqual(panel, (-8, -16, 1296, frame.shape[0] + 32))
        image = crop_board(frame, panel)
        self.assertEqual(image.size, (1318, 744))
        board = WorldReader().board(image, allow_mid_match=True)
        self.assertEqual(board.state.round, 1)
        self.assertEqual([c.name for c in board.state.players[0].hand], ["Dark Askai", "Slatka", "Stoyan", "Todor"])
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(14, 12), (14, 12)])

    def test_round_one_board_with_opponent_lead(self):
        """Ashikaze Ld is the revealed lead (yellow brackets); Lois Ld is a
        foil card under the mouse."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r1_lead.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        state = board.state
        self.assertEqual(state.round, 1)
        self.assertEqual([c.name for c in state.players[0].hand],
                         ["Felynn", "Quest", "Travis Ld", "Dark Sylth"])
        self.assertEqual([c.name for c in state.players[1].hand],
                         ["Ashikaze Ld", "Lois Ld", "Andy Ld", "Miss Demonink"])
        self.assertEqual((state.leader, board.observed_card), (1, 0))
        self.assertEqual([(p.life, p.pillz) for p in state.players], [(14, 12), (14, 12)])
        quest = state.players[0].hand[1]
        self.assertEqual((quest.power, quest.damage, quest.stars), (8, 2, 2))

    def test_large_lead_with_hidden_top_bracket(self):
        """Dark Dalhia leads drawn ~1.2x with only three brackets visible."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r1_big_lead.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual((board.state.leader, board.observed_card), (1, 1))
        self.assertEqual([(c.name, c.power, c.damage, c.stars) for c in board.state.players[1].hand],
                         [("Marina", 7, 5, 4), ("Dark Dalhia", 8, 5, 4), ("Nox Ld", 8, 4, 4), ("Zalindra", 8, 2, 2)])

    def test_round_three_played_cards_and_pillz(self):
        """Read after round 1, as the scanner does: our Quest is lifted by the
        mouse, so its identity comes from the round-1 read."""
        self.reader.initial_hand = None
        first = self.reader.board(self.image("vod_r1_lead.png"), allow_mid_match=True)
        board = self.reader.board(self.image("vod_r3_played.png"), first.state, allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual(board.state.round, 3)
        # Markers show "x1" for 0 extra pillz; our Dark Sylth x8, their Ashikaze x4.
        self.assertEqual(board.spent, ((None, None, 0, 7), (3, None, 0, None)))
        self.assertEqual([p.life for p in board.state.players], [16, 8])
        self.assertEqual((board.state.leader, board.observed_card), (1, 3))

    def test_pill_marker_under_trophy(self):
        """Our won Quest shows a trophy over its "x4"; the digit-only fallback
        used to read 1 here (0 pillz instead of 3)."""
        self.reader.initial_hand = None
        board = self.reader.board(self.image("vod_r2_trophy.png"), allow_mid_match=True)
        self.assertIsNotNone(board)
        self.assertEqual(board.state.round, 2)
        self.assertEqual(board.spent, ((None, None, None, 3), (None, 3, None, None)))
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(14, 8), (12, 9)])

    def test_life_digits_beside_heart(self):
        """Opponent life 12: the digit-mask reader took the heart's strokes and
        read 17 in every frame of this round."""
        self.assertEqual(self.reader.read_resources(self.image("vod_life_beside_heart.png")),
                         {"our_life": 14, "opponent_life": 12, "our_pillz": 8, "opponent_pillz": 9})

    def test_round_four_opens_on_opponents_turn(self):
        # The opponent leads round 4 and the match ends right after, so the
        # only round-4 board shown says "OPPONENT'S TURN". A seasonal pop-up
        # also covers the "ROUND" label; the digit alone is read.
        before = self.reader.board(self.image("vod_r3_before_r4.png"), None, None, allow_mid_match=True)
        self.assertEqual(before.state.round, 3)
        image = self.image("vod_r4_opponents_turn.png")
        self.assertEqual(self.reader.banner(image), "ROUND 4 / 4 OPPONENT'S TURN")
        # Without the previous round we cannot tell this from the banner
        # shown after our own play (bet already taken off our pillz).
        self.assertIsNone(self.reader.board(image, None, None, allow_mid_match=True))
        board = self.reader.board(image, before.state, None, allow_mid_match=True)
        ours, theirs = board.state.players
        self.assertEqual((board.state.round, board.state.leader), (4, 1))
        self.assertEqual((ours.life, ours.pillz, theirs.life, theirs.pillz), (15, 2, 9, 9))
        self.assertEqual((ours.used, theirs.used), ((0, 3, 2), (0, 2, 1)))     # last played comes last

    def test_stake_panel_and_result_screens(self):
        self.assertTrue(self.reader.stake_open(self.image("vod_stake_panel.png")))
        self.assertFalse(self.reader.stake_open(self.image("vod_r1_lead.png")))
        self.assertEqual(self.reader.result(self.image("vod_defeat.png")), "defeat")
        self.assertIsNone(self.reader.result(self.image("vod_r1_lead.png")))


def card(name, power, damage, clan="X"):
    return Card(name, power, damage, 3, clan, (), ())


OURS = (card("A", 7, 4), card("B", 6, 3), card("C", 8, 2), card("D", 5, 5))
THEIRS = (card("E", 6, 4, "Y"), card("F", 7, 3, "Y"), card("G", 5, 5, "Y"), card("H", 8, 2, "Y"))
START = State((Player(OURS, 12, 12), Player(THEIRS, 12, 12)), leader=0, day=True)


class WorldClashTests(unittest.TestCase):
    def test_plain_attack_labels_side_by_position(self):
        # World client, part 46 at 3832 s: theirs 70 under the left card,
        # ours 80 over the right card (OCR boxes as read from the video).
        from unittest import mock
        from urban_rivals import vod
        def box(text, x0, x1, y0, y1):
            return ([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text, 1.0)
        found = [box("80", 850, 950, 75, 130), box("ATTACK", 845, 961, 129, 170),
                 box("70", 322, 415, 410, 482), box("ATTACK", 310, 425, 470, 514),
                 box("Attack +8", 871, 948, 449, 471), box("8", 275, 295, 312, 337)]
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.frame, reader.ocr = np.zeros((606, 1280, 3), np.uint8), None
        with mock.patch.object(vod, "_full_ocr", return_value=found):
            self.assertEqual(reader.attacks(), (80, 70))

    def test_bottom_round_board_beside_a_webcam_panel(self):
        # Mini Macho 2026 (DELULU DECK at 105 s, 1280x720): webcam and deck
        # list fill the left quarter, "ROUND" sits at x=326, and the deck
        # list's own card names must not join the board's name rows.
        from urban_rivals import vod
        def box(text, cx, cy, h=15, w=80):
            return ([(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2),
                     (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)], text, .99)
        found = [box("KUNGLABA", 546, 156), box("ASHIKAZE LD", 729, 156), box("GEA", 910, 156),
                 box("LOIS LD", 1092, 156), box("ABSOLEM", 546, 397), box("BLINK", 729, 397),
                 box("D4 FUNK", 910, 397), box("TIMBER", 1092, 397), box("ROUND", 358, 676, 20, 64),
                 box("YOUR TURN", 590, 703, 24, 110)]
        panel = [box("ABSOLEM", 40, 150, 8, 40), box("TIMBER", 90, 150, 8, 40), box("HAZE", 140, 150, 8, 40),
                 box("D4FUNK", 40, 400, 8, 40), box("WYADOTI", 90, 400, 8, 40), box("TSUNAMI", 140, 400, 8, 40)]
        x0, y0, scale = vod.bottom_round_geometry(found + panel, (720, 1280, 3))
        self.assertAlmostEqual(scale, (397 - 156) / (vod.NAME_BOTTOM_Y - vod.NAME_TOP_Y), delta=.02)
        self.assertAlmostEqual(x0 + vod.NAME_X0 * scale, 546, delta=8)
        # Without the "ROUND" box there is nothing to go by.
        self.assertIsNone(vod.bottom_round_geometry(found[:-2] + panel, (720, 1280, 3)))

    def test_hidden_opponent_label_takes_the_other_big_total(self):
        # Part 55 at 222.5 s: the "OPPONENT ATTACK" label is under the pillz
        # icons; its 30 is the one other number as big as our 36.
        from unittest import mock
        from urban_rivals import vod
        def box(text, x0, x1, y0, y1):
            return ([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text, 1.0)
        found = [box("36", 783, 864, 72, 134), box("YOURATTACK", 786, 868, 145, 160),
                 box("4", 793, 807, 479, 493), box("30", 162, 246, 528, 588),
                 box("3", 426, 440, 694, 709)]
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.frame, reader.ocr = np.zeros((720, 1036, 3), np.uint8), None
        with mock.patch.object(vod, "_full_ocr", return_value=found):
            self.assertEqual(reader.attacks(), (36, 30))
        # Two such numbers: no guess.
        with mock.patch.object(vod, "_full_ocr", return_value=found + [box("25", 300, 380, 300, 360)]):
            self.assertEqual(reader.attacks(), (36, None))

    def test_missed_label_is_found_mirrored_about_the_vs(self):
        # thegrindguyyy 844 s: OCR misses "ATTAQUE ADVERSAIRE"; it sits
        # point-symmetric to "TON ATTAQUE" about the "VS", the 8 right below.
        from unittest import mock
        from urban_rivals import vod
        def box(text, x0, x1, y0, y1):
            return ([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text, 1.0)
        found = [box("4", 1380, 1420, 190, 250), box("TON ATTAQUE", 1351, 1459, 279, 296),
                 box("VS", 870, 1070, 470, 610), box("8", 488, 528, 816, 870),
                 box("3", 671, 709, 16, 51)]
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.frame, reader.ocr = np.zeros((1080, 1920, 3), np.uint8), None
        with mock.patch.object(vod, "_full_ocr", return_value=found):
            self.assertEqual(reader.attacks(), (4, 8))
        # Our 4 only read up close and no "VS": nothing to mirror about or
        # compare sizes with, so no guess.
        class OCR:
            def tokens(self, image, box, minimum):
                return [("4", 0, .99)] if box[1] < .3 else []
        reader.ocr = OCR()
        with mock.patch.object(vod, "_full_ocr", return_value=[b for b in found if b[1] not in ("VS", "4")]):
            self.assertEqual(reader.attacks(), (4, None))

    def test_attack_totals_on_the_french_clash_screen(self):
        # thegrindguyyy 1046 s: "TON ATTAQUE" under our 48, "ATTAQUE ADVERSAIRE" over theirs.
        from unittest import mock
        from urban_rivals import vod
        def box(text, x0, x1, y0, y1):
            return ([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text, 1.0)
        found = [box("48", 1350, 1450, 183, 250), box("TON ATTAQUE", 1352, 1457, 277, 295),
                 box("ATTAQUE ADVERSAIRE", 426, 593, 783, 800), box("48", 458, 553, 806, 870),
                 box("8", 350, 380, 553, 590)]
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.frame, reader.ocr = np.zeros((1080, 1920, 3), np.uint8), None
        with mock.patch.object(vod, "_full_ocr", return_value=found):
            self.assertEqual(reader.attacks(), (48, 48))


class ClockIconTests(unittest.TestCase):
    """The game clock top right: yellow sun = day, blue moon = night."""
    class OCR:
        def __init__(self, text): self.text = text
        def tokens(self, image, box, minimum=.5): return [(self.text, .6467, .97)]

    def frame(self, bgr):
        import cv2
        f = np.zeros((720, 1036, 3), np.uint8)
        cv2.circle(f, (650, 37), 8, bgr, -1)     # the icon, left of the digits
        return f

    def test_sun_moon_and_no_clock(self):
        from urban_rivals.vod import clock_icon
        self.assertIs(clock_icon(self.frame((40, 200, 250)), self.OCR("14:10")), True)
        self.assertIs(clock_icon(self.frame((250, 160, 60)), self.OCR("容04:12")), False)
        self.assertIsNone(clock_icon(self.frame((40, 200, 250)), self.OCR("Round 3/4 · 01:30")))
        self.assertIsNone(clock_icon(np.zeros((720, 1036, 3), np.uint8), self.OCR("14:10")))


class FakeReader:
    """Stands in for WorldReader: one scripted reading per frame."""
    initial_hand = None

    def __init__(self, script):
        self.script = list(script)
        self.current = None
        self.read_this_frame = False

    def next_frame(self):
        if not self.read_this_frame and self.script:
            self.script.pop(0)          # the scanner skipped this frame
        self.read_this_frame = False

    def board(self, image, previous=None, submitted=None, allow_mid_match=False):
        self.read_this_frame = True
        self.current = self.script.pop(0)
        return self.current if isinstance(self.current, Board) else None

    def banner(self, image):
        # Called before and after board() for the same frame.
        item = self.current if self.read_this_frame else (self.script[0] if self.script else None)
        return f"ROUND {item.state.round} / 4 YOUR TURN" if isinstance(item, Board) else ""

    def stake_open(self, image):
        return False

    def result(self, image):
        return self.current if isinstance(self.current, str) else None


class FrenchTests(unittest.TestCase):
    def test_french_banner_and_result_words_read_as_english(self):
        from urban_rivals.vision import english
        self.assertEqual(english("TOUR1/4·TONTOUR"), "ROUND1/4·YOUR TURN")
        self.assertEqual(english("TOUR 3/4 · TOUR DE L'ADVERSAIRE · 01:28"), "ROUND 3/4 · OPPONENT'S TURN · 01:28")
        self.assertEqual(english("TOUR3/4.TOURDELADVERSAIRE"), "ROUND3/4.OPPONENT'S TURN")
        self.assertEqual((english("VICTOIRE"), english("DÉFAITE")), ("VICTORY", "DEFEAT"))
        self.assertEqual(english("Detour 3/4"), "Detour 3/4")


class ScannerTests(unittest.TestCase):
    def run_script(self, script, step=.5):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "matches.jsonl"
            recorder = TaggedRecorder(MatchRecorder(out), "stream.mkv")
            scanner = VodScanner(FakeReader(script), recorder)
            scanner.panel = (0, 0, 64, 36)
            frame = np.zeros((36, 64, 3), np.uint8)
            for i in range(len(script)):
                scanner.frame(frame, 10.0 + i * step)
                scanner.reader.next_frame()
            lines = [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
        return lines

    def test_round_needs_two_matching_reads_and_rows_are_tagged(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        # The result screen stays up for seconds; it is checked every 2 s.
        rows = self.run_script([first, first, second, None, second, second] + ["victory"] * 4)
        self.assertEqual([r["type"] for r in rows], ["round", "result"])
        self.assertEqual(rows[0]["played"], [0, 2])
        self.assertEqual(rows[0]["pillz"], [3, 4])
        self.assertEqual(rows[0]["source"], "stream.mkv")
        # A failed read in between does not drop the first one.
        self.assertEqual(rows[0]["t"], 12.0)          # the second matching read
        self.assertEqual(rows[1]["result"], "victory")
        self.assertEqual(rows[0]["match"], rows[1]["match"])
        self.assertIn("A 3p", table(rows))

    def test_three_quick_reads_are_enough(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        self.assertEqual(self.run_script([first] * 3 + [second] * 2 + [None] * 4, step=.2), [])
        rows = self.run_script([first] * 3 + [second] * 3 + [None] * 4, step=.2)
        self.assertEqual([r["round"] for r in rows], [1])

    def test_board_read_once_before_the_result_counts_only_if_it_replays(self):
        # Part 68: the round-4 board is up for seconds, but a covered or
        # half-drawn banner leaves one good read; the result comes later.
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        spent = ((3, None, None, None), (None, None, 4, None))
        tail = [None] * 20 + ["victory"] * 6
        rows = self.run_script([first] * 2 + [Board(after, 0, 60, spent)] + tail)
        self.assertEqual([(r["type"], r.get("single_read")) for r in rows], [("round", True), ("result", None)])
        # Misread life: the engine doesn't reproduce it, so nothing is kept.
        bad = replace(after, players=(replace(after.players[0], life=after.players[0].life - 1), after.players[1]))
        rows = self.run_script([first] * 2 + [Board(bad, 0, 60, spent)] + tail)
        self.assertEqual([r["type"] for r in rows], ["result"])
        # Read twice, then expired before the result: kept, not marked.
        rows = self.run_script([first] * 3 + [Board(after, 0, 60, spent)] * 2 + [None] * 30 + ["victory"] * 12,
                               step=.2)
        self.assertEqual([(r["type"], r.get("single_read")) for r in rows], [("round", None), ("result", None)])

    def test_board_read_once_between_two_accepted_boards_counts_if_it_replays(self):
        mid = resolve(START, Move(0, 3), Move(2, 4))
        end = resolve(mid, Move(1, 2), Move(0, 1))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        spent = ((3, None, None, None), (None, None, 4, None))
        last = Board(end, 0, 60, ((3, 2, None, None), (1, None, 4, None)))
        rows = self.run_script([first] * 2 + [Board(mid, 0, 60, spent)] + [None] * 12 + [last] * 2)
        self.assertEqual([(r["round"], r["pillz"], r.get("single_read")) for r in rows],
                         [(1, [3, 4], True), (2, [2, 1], None)])
        # A misread single board is not used.
        bad = replace(mid, players=(mid.players[0], replace(mid.players[1], life=mid.players[1].life - 1)))
        rows = self.run_script([first] * 2 + [Board(bad, 0, 60, spent)] + [None] * 12 + [last] * 2)
        self.assertNotIn(True, [r.get("single_read") for r in rows])

    def test_result_lives_tried_on_the_next_frames(self):
        # The player rows slide in after the title (part 68 at 3754 s).
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        seen = []
        original = VodScanner._final_round
        for lives, expected in (([None, None, (9, 0)], [(9, 0)]), ([None] * 12, [None])):
            class Reader(FakeReader):
                queue = list(lives)
                def result_lives(self):
                    return self.queue.pop(0) if self.queue else None
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "matches.jsonl"
                scanner = VodScanner(Reader([first, first, second, second] + ["victory"] * 12),
                                     TaggedRecorder(MatchRecorder(out), "stream.mkv"))
                scanner.panel = (0, 0, 64, 36)
                scanner._final_round = lambda result, end=None: seen.append(end)
                for i in range(16):
                    scanner.frame(np.zeros((36, 64, 3), np.uint8), 10.0 + i * .5)
                    scanner.reader.next_frame()
                rows = [json.loads(l) for l in out.read_text().splitlines()]
            self.assertEqual(seen[-1:], expected)
            self.assertEqual(rows[-1]["type"], "result")

    def test_result_checked_while_other_text_shows_in_the_banner(self):
        # French stream at 848 s: the level line sits where the banner is
        # read; the result (and its lives) must still be found in time.
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        seen = []
        class Reader(FakeReader):
            def banner(self, image):
                item = self.current if self.read_this_frame else (self.script[0] if self.script else None)
                return "NIV 1001" if isinstance(item, str) else super().banner(image)
            def result_lives(self):
                return (9, 0)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "matches.jsonl"
            scanner = VodScanner(Reader([first, first, second, second] + ["victory"] * 5),
                                 TaggedRecorder(MatchRecorder(out), "stream.mkv"))
            scanner.panel = (0, 0, 64, 36)
            scanner._final_round = lambda result, end=None: seen.append(end)
            for i in range(9):
                scanner.frame(np.zeros((36, 64, 3), np.uint8), 10.0 + i * .5)
                scanner.reader.next_frame()
            rows = [json.loads(l) for l in out.read_text().splitlines()]
        self.assertEqual(seen, [(9, 0)])
        self.assertEqual(rows[-1]["result"], "victory")

    def test_board_read_twice_just_before_the_result_counts(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        rows = self.run_script([first] * 3 + [second] * 2 + ["victory"] * 12, step=.2)
        self.assertEqual([r["type"] for r in rows], ["round", "result"])
        self.assertEqual(rows[0]["played"], [0, 2])

    def test_last_board_accepted_at_the_end_keeps_its_own_clash_reads(self):
        # French stream at 4318 s: the round-4 board is only accepted when
        # the match ends, after its clash; the totals and lives read since it
        # was first seen are that round's, those from before are not.
        after = resolve(START, Move(0, 3), Move(2, 4))
        spent = ((3, None, None, None), (None, None, 4, None))
        with tempfile.TemporaryDirectory() as d:
            scanner = VodScanner(FakeReader([]), TaggedRecorder(MatchRecorder(Path(d) / "m.jsonl"), "s.mkv"))
            scanner.state = START
            scanner.candidate = ((after, 0, spent), 20.0, 2)
            scanner.attack, scanner.lives = [16, 8], {(12, 12), (9, 5)}
            scanner._read_at = {("attack", 0): 25.0, ("attack", 1): 15.0,
                                ("lives", (12, 12)): 15.0, ("lives", (9, 5)): 26.0}
            scanner.used_pillz = [4, 6]
            scanner._read_at.update({("pillz", 0): 24.0, ("pillz", 1): 12.0})
            scanner._last_candidate()
            self.assertEqual(scanner.state, after)
            self.assertEqual((scanner.attack, scanner.lives), ([16, None], {(9, 5)}))
            self.assertEqual(scanner.used_pillz, [4, None])

    def test_board_read_twice_then_bid_moved_counts(self):
        from dataclasses import replace
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        # The streamer moves pillz into the bet before a third read.
        betting = replace(second, state=replace(after, players=(
            replace(after.players[0], pillz=0), after.players[1])))
        rows = self.run_script([first] * 3 + [second] * 2 + [betting] * 3, step=.2)
        self.assertEqual([(r["round"], r["after"][0]["pillz"]) for r in rows],
                         [(1, after.players[0].pillz)])
        # Anything else changed (here life): no read is confirmed.
        other = replace(second, state=replace(after, players=(
            replace(after.players[0], pillz=0, life=after.players[0].life - 1), after.players[1])))
        self.assertEqual(self.run_script([first] * 3 + [second] * 2 + [other, None], step=.2), [])

    def test_missed_board_is_filled_only_when_one_order_fits(self):
        from dataclasses import replace
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))

        def gap_board(ours, theirs, spent):
            mid = resolve(START, *ours[0:1], *theirs[0:1])
            end = resolve(mid, ours[1], theirs[1])
            # Read across the gap: no winner, no running effects.
            seen = replace(end, players=tuple(replace(p, last_won=None, effects=()) for p in end.players))
            return Board(seen, None, 60, spent)

        # B vs E with no pillz, then C vs F (5 pillz): only this order fits.
        third = gap_board((Move(1, 0), Move(2, 0)), (Move(0, 0), Move(1, 5)),
                          ((None, 0, 0, None), (0, 5, None, None)))
        rows = self.run_script([first, first, third, third, None])
        self.assertEqual([(r["round"], r["played"], r["pillz"], r.get("filled")) for r in rows],
                         [(1, [1, 0], [0, 0], True), (2, [2, 1], [0, 5], True)])
        # We win both rounds: every order gives the same totals, so nothing.
        ambiguous = gap_board((Move(0, 3), Move(3, 5)), (Move(2, 4), Move(1, 2)),
                              ((3, None, None, 5), (None, 2, 4, None)))
        self.assertEqual(self.run_script([first, first, ambiguous, ambiguous, None]), [])

    def test_single_read_is_not_accepted(self):
        after = resolve(START, Move(0, 3), Move(2, 4))
        first = Board(START, None, 60, ((None,) * 4, (None,) * 4))
        second = Board(after, 0, 60, ((3, None, None, None), (None, None, 4, None)))
        rows = self.run_script([first, first, second, None])
        self.assertEqual(rows, [])

    def final_rows(self, state, attack, lives, result, end=None):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "matches.jsonl"
            scanner = VodScanner(FakeReader([]), TaggedRecorder(MatchRecorder(out), "stream.mkv"))
            scanner.state, scanner.attack, scanner.lives = state, list(attack), set(lives)
            scanner._final_round(result, end)
            return [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []

    def test_last_round_rebuilt_from_clash_attacks_and_life(self):
        # Round 4: one card left each. We bid all 5 (D: 5 x 6 = 30) against
        # their 2 (H: 8 x 3 = 24) and knock them out.
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 4, 2, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        rows = self.final_rows(state, (30, 24), {(6, 0)}, "victory")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["final"])
        self.assertEqual((rows[0]["played"], rows[0]["pillz"], rows[0]["fury"]), ([3, 3], [5, 2], [False, False]))
        # Anything the engine cannot reproduce writes nothing: another
        # attack, another life, another result.
        self.assertEqual(self.final_rows(state, (31, 24), {(6, 0)}, "victory"), [])
        self.assertEqual(self.final_rows(state, (30, 24), {(6, 1)}, "victory"), [])
        self.assertEqual(self.final_rows(state, (30, 24), {(6, 0)}, "defeat"), [])
        # Their attack unread: bids 0, 1 and 2 all lose to 30, so no row.
        self.assertEqual(self.final_rows(state, (30, None), {(6, 0)}, "victory"), [])
        # Nothing read after the clash: nothing to check against.
        self.assertEqual(self.final_rows(state, (30, 24), set(), "victory"), [])
        self.assertEqual(self.final_rows(state, (None, 24), {(6, 0)}, "victory"), [])

    def test_last_round_rebuilt_from_clash_pillz_in_the_bottom_round_window(self):
        # Komboka 9:07: the big totals are unreadable, the "(6x4)" under them
        # is not: pillz used = bid + 1 on each side.
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 4, 2, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        def rows(used, lives, attack=(None, None)):
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "matches.jsonl"
                scanner = VodScanner(FakeReader([]), TaggedRecorder(MatchRecorder(out), "stream.mkv"))
                scanner.state, scanner.attack, scanner.lives = state, list(attack), set(lives)
                scanner.used_pillz = list(used)
                scanner._final_round("victory")
                return [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
        found = rows((6, 3), {(6, 0)})
        self.assertEqual([(r["played"], r["pillz"]) for r in found], [([3, 3], [5, 2])])
        # The engine must still reproduce the lives read after the clash.
        self.assertEqual(rows((6, 3), {(6, 1)}), [])
        self.assertEqual(rows((6, None), {(6, 0)}), [])

        # Mini Macho, Erpeto 14:38: the "+12" splash hid the last step of the
        # count ("x7" last read "x4"); both totals still give the bids.
        found = rows((6, 2), {(6, 0)}, (30, 24))
        self.assertEqual([r["pillz"] for r in found], [[5, 2]])
        # One total is enough to show that a count was cut off.
        self.assertEqual(rows((6, 2), {(6, 0)}, (None, 24)), [])
        self.assertEqual(rows((6, 4), {(6, 0)}, (30, 24)), [])     # the count is never too high

    def test_board_read_after_our_next_bet_had_left(self):
        """Mini Macho bids round 4 at once: the first board shows 0 pillz
        where the engine gives 6. Only that number may be put back."""
        from dataclasses import replace
        from urban_rivals.engine import Move, resolve
        before = State((Player(OURS, 12, 8, used=(0, 1)), Player(THEIRS, 12, 8, used=(0, 1))),
                       leader=0, round=3, day=True)
        after = resolve(before, Move(2, 2), Move(2, 3))
        ours, theirs = after.players
        self.assertEqual(ours.pillz, 6)
        spent = ((None, None, 2, None), (None, None, 3, None))
        def record(state, **kwargs):
            with tempfile.TemporaryDirectory() as d:
                return MatchRecorder(Path(d) / "m.jsonl").round("m", "efc", before, state, spent, **kwargs)
        bet_out = replace(after, players=(replace(ours, pillz=0), theirs))
        row = record(bet_out, pillz_seen=())
        self.assertTrue(row["replays"])
        self.assertEqual(row["corrected"], {"field": "after[0].pillz", "read": 0, "used": 6})
        self.assertEqual(VodScanner._corrected(bet_out, row), after)
        self.assertFalse(record(bet_out)["replays"])
        # A lost round costs the same life with or without our Fury: 6 or 3
        # pillz left, unless the HUD showed which during the clash.
        lost = resolve(before, Move(2, 2), Move(2, 5))
        lost_out = replace(lost, players=(replace(lost.players[0], pillz=0), lost.players[1]))
        spent = ((None, None, 2, None), (None, None, 5, None))
        self.assertFalse(record(lost_out, pillz_seen=())["replays"])
        self.assertEqual(record(lost_out, pillz_seen={6})["corrected"]["used"], 6)
        # Any other difference is a misread, not a bet.
        spent = ((None, None, 2, None), (None, None, 3, None))
        wrong = replace(after, players=(replace(ours, pillz=0, life=ours.life - 1), theirs))
        self.assertFalse(record(wrong, pillz_seen={6})["replays"])

    def test_bottom_round_end_lives_need_two_equal_reads(self):
        reader = FakeReader([])
        reader.bottom_round = True
        reads = iter([(0, 4), (0, 10), (0, 10)])
        reader.result_lives = lambda: next(reads)
        with tempfile.TemporaryDirectory() as d:
            scanner = VodScanner(reader, TaggedRecorder(MatchRecorder(Path(d) / "m.jsonl"), "s.mkv"))
            self.assertEqual([scanner._end_lives() for _ in range(3)], [None, None, (0, 10)])

    def test_last_round_of_a_draw_rebuilt_on_equal_lives(self):
        # Part 61 at 500 s: "DRAW", 4 vs 4. Here D (30) beats H (24) and
        # deals 5: 6 vs 11 becomes 6 vs 6.
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 11, 2, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        rows = self.final_rows(state, (30, 24), {(6, 6)}, "draw")
        self.assertEqual((rows[0]["played"], rows[0]["pillz"]), ([3, 3], [5, 2]))
        self.assertEqual(len(self.final_rows(state, (30, 24), set(), "draw", end=(6, 6))), 1)
        # A draw must end on equal lives; the same round cannot be a victory.
        self.assertEqual(self.final_rows(state, (30, 24), {(6, 6)}, "victory"), [])
        self.assertEqual(self.final_rows(state, (30, 24), set(), "draw", end=(6, 1)), [])

    def test_knock_out_rebuilt_when_the_hud_still_shows_the_old_life(self):
        # Part 55: the result screen comes before the HUD shows the 0, so the
        # last life read is the one from before the clash (6, 2).
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 2, 2, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        rows = self.final_rows(state, (30, 24), {(6, 2)}, "victory")
        self.assertEqual((rows[0]["played"], rows[0]["pillz"]), ([3, 3], [5, 2]))
        # They can't afford Fury (2 pillz after a bid of 2): known. Ours
        # can't be paid either (5 bid of 5).
        self.assertEqual(rows[0]["fury"], [False, False])
        # Another life for the winner, or a loser's life that is neither the
        # old one nor 0: no row.
        self.assertEqual(self.final_rows(state, (30, 24), {(5, 2)}, "victory"), [])
        self.assertEqual(self.final_rows(state, (30, 24), {(6, 1)}, "victory"), [])

    def test_knock_out_leaves_fury_unknown_when_nothing_shows_it(self):
        # We bid 1 (D: 5 x 2 = 10) with 4 pillz left, enough for Fury; they
        # are knocked out either way, so our Fury and after-pillz are unknown.
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 2, 0, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        rows = self.final_rows(state, (10, 8), {(6, 2)}, "victory")
        self.assertEqual((rows[0]["pillz"], rows[0]["fury"]), ([1, 0], [None, False]))
        self.assertIsNone(rows[0]["after"][0]["pillz"])
        self.assertEqual(rows[0]["after"][1]["pillz"], 0)

    def test_knock_out_before_round_four_rebuilt_from_both_totals(self):
        # Round 3, two cards left each. Our 10 is only D with 1 pill (C makes
        # 8, 16...); their 8 is only H with none. D's 5 damage knocks out 2.
        state = State((Player(OURS, 14, 12, used=(0, 1)), Player(THEIRS, 2, 1, used=(0, 1))),
                      leader=0, round=3, day=True)
        rows = self.final_rows(state, (10, 8), {(14, 2)}, "victory")
        self.assertEqual((rows[0]["round"], rows[0]["played"], rows[0]["pillz"], rows[0]["fury"]),
                         (3, [3, 3], [1, 0], [None, False]))
        # A missed board looks like a knock-out: the HUD never showed this
        # board's lives, so the state may be stale -> nothing.
        self.assertEqual(self.final_rows(state, (10, 8), {(14, 0)}, "victory"), [])
        # Both totals are needed to tell the cards apart.
        self.assertEqual(self.final_rows(state, (10, None), {(14, 2)}, "victory"), [])

    def test_round_before_a_forfeit_rebuilt_from_the_result_screen_lives(self):
        # Part 68 at 3752 s: round 3 is fought (7 vs 5), then the streamer
        # forfeits; the result screen shows the lives after it.
        state = State((Player(OURS, 14, 12, used=(0, 1)), Player(THEIRS, 9, 1, used=(0, 1))),
                      leader=0, round=3, day=True)
        rows = self.final_rows(state, (10, 8), {(14, 9)}, "defeat", end=(14, 4))
        self.assertEqual((rows[0]["round"], rows[0]["played"], rows[0]["pillz"], rows[0]["fury"]),
                         (3, [3, 3], [1, 0], [False, False]))
        self.assertEqual([a["life"] for a in rows[0]["after"]], [14, 4])
        # Lives as on the board: forfeited before the clash, nothing played.
        self.assertEqual(self.final_rows(state, (10, 8), {(14, 9)}, "defeat", end=(14, 9)), [])
        # Lives no fit explains: nothing.
        self.assertEqual(self.final_rows(state, (10, 8), {(14, 9)}, "defeat", end=(14, 5)), [])

    def test_result_screen_lives_beside_the_hearts(self):
        from urban_rivals import vod
        frame = np.zeros((720, 1036, 3), np.uint8)
        frame[222:236, 964:976] = (0, 0, 220)      # our heart (BGR red)
        frame[388:400, 710:722] = (0, 0, 220)      # theirs
        frame[108:140, 74:100] = (0, 0, 220)       # a big red "DEFEAT" letter
        class OCR:
            def tokens(self, image, box, minimum):
                return [("6", 0, .99)] if box[1] < .4 else [("D", 0, .9)]
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.frame, reader.ocr = frame, OCR()
        self.assertEqual(reader.result_lives(), (6, 0))
        # A red avatar (part 55) has no number beside it and is ignored.
        frame[466:482, 106:124] = (0, 0, 220)
        OCR.tokens = lambda self, image, box, minimum: (
            [] if box == (0, 0, 1, 1) else
            [("6", 0, .99)] if box[1] < .4 else [("D", 0, .9)] if box[0] > .5 else [])
        self.assertEqual(reader.result_lives(), (6, 0))
        # A lone digit the detector misses (French stream, 1080p) is read
        # again from a crop four times larger.
        frame[466:482, 106:124] = 0
        OCR.tokens = lambda self, image, box, minimum: (
            [("9", 0, .99)] if box == (0, 0, 1, 1) and image.height > 100 else []
            if box == (0, 0, 1, 1) or box[1] < .4 else [("D", 0, .9)] if box[0] > .5 else [])
        self.assertEqual(reader.result_lives(), (9, 0))
        frame[388:400, 710:722] = 0                 # one heart: no reading
        self.assertIsNone(reader.result_lives())

    def test_clash_attack_kept_once_read_twice(self):
        class Reader(FakeReader):
            reads = [(16, None), (16, 0), (16, 8), (None, 8), (24, 8), (24, 8)]
            def attacks(self):
                return self.reads.pop(0)
        state = State((Player(OURS, 6, 5, used=(0, 1, 2)), Player(THEIRS, 4, 2, used=(0, 1, 2))),
                      leader=0, round=4, day=True)
        scanner = VodScanner(Reader([]), None)
        scanner.state = state
        kept = []
        for i in range(6):
            scanner._note_attack(10 + i * .5)
            kept.append(tuple(scanner.attack))
        self.assertEqual(kept, [(None, None), (16, None), (16, None), (16, 8), (16, 8), (24, 8)])

    def test_board_of_a_round_we_lead_read_after_our_bid(self):
        # French stream at 1445 s: we lead round 4 and play within a second;
        # only "OPPONENT'S TURN" boards show, our pillz already net of the bid.
        from unittest import mock
        from urban_rivals import vision, vod
        reader = vod.ModernReader.__new__(vod.ModernReader)
        reader.calibrated = True
        reader.banner = lambda image: "ROUND 4/4 OPPONENT'S TURN 00:57"
        reader.read_resources = None
        del reader.read_resources
        hud = {"our_life": 8, "opponent_life": 9, "our_pillz": 0, "opponent_pillz": 9}
        seen = []
        def board(self, image, previous, submitted, allow_mid_match):
            seen.append((self.read_resources(image), getattr(self, "_opponent_to_lead", False)))
            return "board"
        previous = State((Player(OURS, 10, 10, used=(1, 3)), Player(THEIRS, 9, 9, used=(1, 2))),
                         leader=1, round=3, day=True)
        with mock.patch.object(vod.ModernReader, "read_resources", lambda self, image: dict(hud)),                 mock.patch.object(vision.CanvasReader, "board", board):
            # No HUD read during the deal: nothing to go on.
            reader.hud_confirmed = [((8, 9), (0, 9))]
            self.assertIsNone(reader.board(None, previous, None, True))
            # Read during the deal (10 pillz), then after our bid (0).
            reader.hud_confirmed = [((10, 9), (10, 9)), ((8, 9), (10, 9)), ((8, 9), (0, 9))]
            self.assertEqual(reader.board(None, previous, None, True), "board")
            self.assertEqual(seen[-1], (dict(hud, our_pillz=10), False))
            # The opponent leads instead: the usual awaiting-board rule.
            previous = replace(previous, leader=0)
            reader.board(None, previous, None, True)
            self.assertEqual(seen[-1], (hud, True))

    def test_new_hud_reading_is_confirmed_half_a_second_later(self):
        # French stream at 1452 s: the last board shows 8 vs 4 for under two
        # seconds before the result screen, already scrolled past our row.
        class Reader(FakeReader):
            reads = [(8, 9, 0, 9), (8, 9, 0, 9), (8, 4, 0, 0), (8, 4, 0, 0)]
            def read_resources(self, image):
                life, theirs, pillz, their_pillz = self.reads.pop(0)
                return {"our_life": life, "opponent_life": theirs,
                        "our_pillz": pillz, "opponent_pillz": their_pillz}
        state = State((Player(OURS, 10, 10, used=(0, 1)), Player(THEIRS, 9, 9, used=(0, 1))),
                      leader=0, round=3, day=True)
        scanner = VodScanner(Reader([]), None)
        scanner.state = state
        for t in (10, 11.5, 13, 13.5):
            scanner._note_hud(None, t)
        self.assertIn((8, 4), scanner.lives)
        self.assertEqual(scanner._read_at[("lives", (8, 4))], 13.5)
        # A confirmed reading is read again only every 1.5 s.
        scanner._note_hud(None, 14)
        self.assertEqual(scanner._hud_checked, 13.5)

    def test_clash_total_shown_once_before_the_screen_closes(self):
        # French stream at 297 s: theirs held at 42, then 56 for one read.
        class Reader(FakeReader):
            reads = [(42, 0), (46, 42), (46, 42), (46, 56), None, (None, None)]
            def attacks(self):
                return self.reads.pop(0)
        state = State((Player(OURS, 14, 12), Player(THEIRS, 14, 12)), leader=0, round=1, day=True)
        scanner = VodScanner(Reader([]), None)
        scanner.state = state
        for i in range(5):
            scanner._note_attack(10 + i * .5)
        self.assertEqual(scanner.attack, [46, 56])
        self.assertEqual(scanner._read_at[("attack", 1)], 11.5)
        # A lower last read (a glitch, not the count-up) changes nothing.
        Reader.reads = [(46, 56), (46, 56), (46, 50), (None, None)]
        scanner._attack_seen = (None, None)
        for i in range(4):
            scanner._note_attack(20 + i * .5)
        self.assertEqual(scanner.attack, [46, 56])

    def test_result_without_a_read_match_is_not_recorded(self):
        self.assertEqual(self.run_script(["defeat"] * 5 + [None]), [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(rapidocr_available(), "needs local OCR model")
class BottomRoundTests(unittest.TestCase):
    """sapphire_*.jpg: 1920x1080 frames from a WMDSapphire video (2025-26
    client): "ROUND n" box bottom left, "YOUR TURN" bottom centre, life and
    pillz in bars, no selection disc on a revealed lead. r1_lead: round 1,
    the opponent's Dark Nunavik raised; r2_ld_title: round 2 with a purple
    Ld title band (Eeok Ld) in our hand."""

    @classmethod
    def setUpClass(cls):
        from urban_rivals.vision import LocalOCR
        cls.ocr = LocalOCR()

    def reader(self, name):
        from urban_rivals.vod import ModernReader, locate_canvas
        frame = load(name)
        geometry = locate_canvas(frame, self.ocr)
        self.assertIsNotNone(geometry)
        reader = ModernReader(self.ocr)
        reader.frame = frame
        return reader, crop_canvas(frame, geometry)

    def test_round_one_board_with_raised_lead(self):
        reader, image = self.reader("sapphire_r1_lead.jpg")
        self.assertEqual(reader.banner(image), "ROUND 1/4 YOUR TURN")
        self.assertTrue(reader.bottom_round)
        self.assertIsNotNone(reader.turn_seconds(image))
        reader.calibrate(image)
        self.assertEqual(reader.read_resources(image),
                         {"opponent_life": 14, "opponent_pillz": 12, "our_pillz": 12, "our_life": 14})
        board = reader.board(image, None, None, True)
        ours, theirs = board.state.players
        self.assertEqual([c.name for c in ours.hand], ["Betul", "Eeok Ld", "Kupanda Cr", "Pulp Ld"])
        self.assertEqual([c.name for c in theirs.hand], ["Leander", "Marina", "Saki", "Dark Nunavik"])
        self.assertEqual(board.state.leader, 1)     # the raised Dark Nunavik is their lead

    def test_opponents_turn_label_beside_the_opponents_bar(self):
        """"YOUR TURN" is bottom centre, but "OPPONENT'S TURN" is at the top,
        in both the full-frame and the webcam-panel window."""
        for name, boxes, banner in (("macho_r4_opponents_turn.jpg", "webcam", "ROUND 4/4 OPPONENT'S TURN"),
                                    ("sapphire_opponents_turn.jpg", "full", "ROUND 3/4 OPPONENT'S TURN")):
            with self.subTest(name):
                reader, image = self.reader(name)
                self.assertEqual(reader.banner(image), banner)
                self.assertEqual(reader.bottom_boxes, boxes)

    def test_heart_beside_a_one_digit_life_is_not_a_digit(self):
        """The text vote took the heart after "7" for a 0 (70) and rejected
        every board with a one-digit life."""
        reader, image = self.reader("macho_r4_opponents_turn.jpg")
        reader.banner(image)
        self.assertEqual(reader._frame_resources(),
                         {"opponent_life": 7, "opponent_pillz": 2, "our_pillz": 4, "our_life": 5})

    def test_ld_title_band(self):
        from urban_rivals.vision import normalize
        reader, image = self.reader("sapphire_r2_ld_title.jpg")
        self.assertEqual(reader.banner(image), "ROUND 2/4 YOUR TURN")
        self.assertEqual(normalize(reader.card_name(image, reader.CENTERS[1], .54, 0)), "eeokld")

    def test_advisor_reader_on_a_bridge_capture(self):
        """The bridge hands the Advisor a 1318x744 image plus the full-size
        capture; the bottom-round layout is found and read from them."""
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(self.ocr, Catalog(allow_star_fallback=True))
        frame = load("sapphire_r1_lead.jpg")
        capture = Image.fromarray(frame[:, :, ::-1].copy())
        reader.capture = capture
        image = capture.resize((1318, 744))
        self.assertTrue(reader.round_scene(image))
        self.assertEqual(reader.layout, "bottom")
        board = reader.board(image, None, None, True)
        self.assertEqual(board.state.leader, 1)
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(14, 12), (14, 12)])

    def test_advisor_reads_the_dec_2026_browser_hud(self):
        # The user's browser, 9 Dec 2026: both resource pairs sit left of the
        # reference boxes, and the pillz icon reads as a leading "0".
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        image = Image.open(FRAMES / "browser_dec26_r1.jpg").convert("RGB")
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        board = reader.board(image, None, None, allow_mid_match=True)
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(14, 12), (14, 12)])
        self.assertEqual([c.name for c in board.state.players[1].hand], ["Bella Ld", "Moses", "Raser Ld", "Waller"])
        self.assertEqual((board.state.round, board.state.leader), (1, 1))

    def test_dec_2026_browser_hud_found_from_its_icons(self):
        # Single digits (our 9 pillz, their 6) escape a whole-strip OCR; the
        # heart and capsule icons place each number.
        from PIL import Image
        from urban_rivals.vision import CanvasReader
        reader = CanvasReader(ocr=self.ocr)
        image = Image.open(FRAMES / "browser_dec26_single_digits.jpg").convert("RGB")
        self.assertEqual(reader._located_resources(image),
                         {"opponent_life": 12, "opponent_pillz": 6, "our_life": 12, "our_pillz": 9})

    def test_dec_2026_hud_is_read_from_its_icons_once_the_window_needs_it(self):
        # The reference boxes miss this HUD; after the first frame finds it by
        # its icons, later frames go there first instead of failing through.
        from PIL import Image
        from urban_rivals.vision import CanvasReader
        reader = CanvasReader(ocr=self.ocr)
        image = Image.open(FRAMES / "browser_dec26_single_digits.jpg").convert("RGB")
        expected = {"opponent_life": 12, "opponent_pillz": 6, "our_life": 12, "our_pillz": 9}
        self.assertEqual(reader.read_resources(image), expected)
        tried = []
        real = reader._read_resources
        reader._read_resources = lambda image, shift: tried.append(shift) or real(image, shift)
        self.assertEqual(reader.read_resources(image), expected)
        self.assertEqual(tried, [])

    def test_dec_2026_green_lit_hud_and_blue_starred_cards(self):
        # Live, 10 Dec 2026. Their HUD lit green (heart and digits; the lone
        # "7" reads only whitened); and a card in hand with blue stars
        # (Mighty Kyrioz) is not a played grey card.
        from PIL import Image
        from urban_rivals.vision import CanvasReader
        reader = CanvasReader(ocr=self.ocr)
        green = Image.open(FRAMES / "browser_dec26_green_hud.jpg").convert("RGB")
        self.assertEqual(reader._located_resources(green),
                         {"opponent_life": 14, "opponent_pillz": 7, "our_life": 10, "our_pillz": 8})
        self.assertEqual([[reader.grey_card(green, x, side) for x in reader.CENTERS] for side in (0, 1)],
                         [[True, False, False, True], [True, False, False, True]])
        # Joining here (round 3), the green HUD is the only sign of the drain:
        # our played Moriadanov is the one card that could have put it there.
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        advisor = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        state = advisor.board(green, None, None, allow_mid_match=True).state
        self.assertEqual(state.players[0].effects, ())
        (drain,) = state.players[1].effects
        self.assertEqual((drain.kind, drain.life, drain.pillz, drain.minimum, drain.owner),
                         ("mindwipe", -1, -1, 0, 0))
        blue = Image.open(FRAMES / "browser_dec26_blue_stars.jpg").convert("RGB")
        self.assertEqual([[reader.grey_card(blue, x, side) for x in reader.CENTERS] for side in (0, 1)],
                         [[False] * 4, [False] * 4])

    def test_dec_2026_hud_is_found_by_its_icons_before_a_shift_is_guessed(self):
        # Live, 12 Dec 2026, round 1: a guessed shift cut their "12" to "1".
        from PIL import Image
        from urban_rivals.vision import CanvasReader
        reader = CanvasReader(ocr=self.ocr)
        image = Image.open(FRAMES / "browser_dec26_pillz_12.jpg").convert("RGB")
        reader._resource_shifts = lambda image: self.fail("guessed a shift although the icons are there")
        self.assertEqual(reader.read_resources(image),
                         {"opponent_life": 14, "opponent_pillz": 12, "our_life": 14, "our_pillz": 12})

    def test_dec_2026_lead_with_a_letter_ocr_reads_plainly(self):
        # Live, 13 Dec 2026, round 2: the opponent led with "Tør", read "TOR",
        # and the round got no advice. Round 1's banner read "Y0UR TURN".
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        def board(name, previous=None):
            return reader.board(Image.open(FRAMES / name).convert("RGB"), previous, allow_mid_match=True)
        self.assertEqual(board("browser_dec26_y0ur_turn.jpg").state.round, 1)
        first = board("browser_dec26_before_tor.jpg")
        second = board("browser_dec26_tor_lead.jpg", first.state)
        self.assertEqual((second.state.round, second.state.leader, second.observed_card), (2, 1, 3))
        self.assertEqual(second.state.players[1].hand[3].name, "Tør")

    def test_dec_2026_covered_or_misread_title_is_named_from_the_rest_of_the_card(self):
        # Live, 13 Dec 2026: Nox Ld read "01XON", then a pop-up put "Wave"
        # over it; a long club name covered "Marmalady" ("ECR"). The next
        # round Slatter's blue clan symbols hid that it had been played.
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        catalog = Catalog(allow_star_fallback=True)
        def boards(*names):
            reader, previous, out = AdvisorReader(ocr=self.ocr, catalog=catalog), None, []
            for name in names:
                board = reader.board(Image.open(FRAMES / f"browser_dec26_{name}.jpg").convert("RGB"),
                                     previous, allow_mid_match=True)
                previous = board.state
                out.append(board)
            return out
        for board in boards("nox_ld", "popup_wave"):
            self.assertEqual([c.name for c in board.state.players[1].hand],
                             ["Kid Teleon", "Mighty Kyrioz", "Nox Ld", "Stoyan"])
        first, second = boards("covered_title", "grey_clan_icons")
        self.assertEqual(first.state.players[1].hand[0].name, "Marmalady")
        self.assertEqual((second.state.round, second.observed_card), (2, 1))
        self.assertEqual([p.used for p in second.state.players], [(0,), (2,)])

    def test_dec_2026_short_named_special_frame_lead(self):
        # Live, 13 Dec 2026: the special frame has no white disc and "TOR" was
        # too short for the name check, so we seemed to lead round 1, and all
        # of round 2 waited for a lead card that was not coming.
        from dataclasses import replace
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        def board(name, previous=None):
            image = Image.open(FRAMES / f"browser_dec26_{name}.jpg").convert("RGB")
            return reader.board(image, previous, allow_mid_match=True)
        first = board("foil_tor_lead")
        self.assertEqual((first.state.leader, first.observed_card), (1, 3))
        missed = replace(first.state, leader=0)
        self.assertIsNone(board("we_lead_r2", missed))
        self.assertIsNone(board("we_lead_r2", missed))
        second = board("we_lead_r2", missed)
        self.assertEqual((second.state.round, second.state.leader, second.observed_card), (2, 0, None))

    def test_dec_2026_red_frame_card_in_hand_is_not_played(self):
        # Live, 12 Dec 2026: Dark Nunavik's red frame has few lit star pixels.
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        image = Image.open(FRAMES / "browser_dec26_red_frame_hand.jpg").convert("RGB")
        board = reader.board(image, None, allow_mid_match=True)
        self.assertEqual((board.state.round, [p.used for p in board.state.players]), (1, [(), ()]))

    def test_dec_2026_star_level_settled_by_the_ability(self):
        # Live, 13 Dec 2026: one star counted on a two-star special frame;
        # all three levels of A. Li-Huo are 8/1.
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        image = Image.open(FRAMES / "browser_dec26_foil_li_huo.jpg").convert("RGB")
        board = reader.board(image, None, allow_mid_match=True)
        card = board.state.players[1].hand[0]
        self.assertEqual((card.name, card.stars, card.ability[0].amount), ("A. Li-Huo", 2, 4))
        # A missed first line must not turn one level into another.
        burdock = reader.catalog.star_catalog.resolve("Burdock", 3, 7, 4)
        read = lambda: ["Stop Opp.Ability", "Opp.Bonus Stop Opp.Ability"]
        self.assertEqual(reader.catalog.star_catalog.by_ability(burdock, read).level, 3)
        burdock4 = reader.catalog.star_catalog.resolve("Burdock", 4, 7, 4)
        self.assertEqual(reader.catalog.star_catalog.by_ability(burdock4, read).level, 4)

    def test_star_level_settled_by_the_ability_words(self):
        # Live, 17 Dec 2026: Harrow Ld's levels 3 and 4 are both 8/1 with the
        # same numbers in their text; its stars were never counted.
        from urban_rivals.star_catalog import StarCatalog
        catalog = StarCatalog()
        harrow = catalog.resolve("Harrow Ld", None, 8, 1)
        self.assertEqual(harrow.level, 4)
        read = lambda: ["Damage Impose -2 Opp Power, Min 1"]
        self.assertEqual(catalog.by_ability(harrow, read).level, 3)
        joined = lambda: ["-20ppPower,Min", "DamageImpose -20ppPower,Min"]     # as OCR read it
        self.assertEqual(catalog.by_ability(harrow, joined).level, 3)
        both = lambda: ["Asymmetry: Damage Exchange -2 Opp Power, Min"]
        self.assertEqual(catalog.by_ability(harrow, both).level, 4)
        missed = lambda: ["Damage -2 Opp Power, Min 1"]
        self.assertEqual(catalog.by_ability(harrow, missed).level, 4)
        # One letter wrong in a long word (live, 28 Dec 2026).
        kontro = catalog.resolve("Kontrø Ld", stars=3)
        self.assertEqual(catalog.by_ability(kontro, lambda: ["Ater:Pouer", "", "Eombusti.Min2 Ater:Pouer"]).level, 4)
        self.assertEqual(catalog.by_ability(kontro, lambda: ["-1 0pp Pilz. Min 2 After:Power +3"]).level, 3)

    def test_cards_changed_in_the_live_game(self):
        from urban_rivals.star_catalog import StarCatalog
        catalog = StarCatalog()
        # "Regen 1, Max 12" in a video of Dec 2025; the official page of Nov
        # and Dec 2026 has "Heal 1, Max 14".
        self.assertEqual(catalog.resolve("Dark Kalaa", 2, 6, 3).card.ability[0].stat, "heal")
        self.assertEqual(catalog.resolve("Dunkelstern", 3, 8, 4).card.ability[0].minimum, 3)
        self.assertEqual(catalog.resolve("Dunkelstern", 3).damage, 4)
        for name, stars, power, damage, stat, amount, condition in (
                ("Oxen", 2, 7, 2, "life", -3, "always"), ("Leone Cr", 4, 6, 7, "stop_ability", 0, "reprisal"),
                ("Shinobi", 4, 7, 6, "stop_ability", 0, "revenge"), ("Allie", 3, 7, 5, "copy_ability", 0, "revenge"),
                ("ED-O", 4, 7, 5, "power", -3, "asymmetry"), ("Sigma Cr", 2, 8, 1, "poison", -2, "always")):
            card = catalog.resolve(name, stars, power, damage).card
            effect = card.ability[0]
            self.assertEqual((card.stars, effect.stat, effect.amount, effect.condition), (stars, stat, amount, condition), name)
        # Matches recorded before the change keep the card they were played with.
        self.assertEqual(catalog.resolve("Dunkelstern", 3, 8, 3).card.ability[0].minimum, 1)
        self.assertEqual((catalog.resolve("Dark Estalt", 3).power, catalog.resolve("Dark Estalt", 3).damage), (7, 4))
        self.assertEqual(catalog.resolve("Dark Estalt", 2).damage, 2)
        self.assertEqual(catalog.resolve("Dark Estalt", 3, 6, 5).damage, 5)
        self.assertEqual(catalog.resolve("Scylla Cr", 2).card.ability[0].minimum, 3)

    def test_card_text_must_match_by_its_own_ability(self):
        from urban_rivals.star_catalog import StarCatalog
        catalog = StarCatalog()
        self.assertEqual(catalog.by_face("Day:-2OppPilz. Min0 Bet>3Pillz:+3Life", 8, 4, 4).name, "Nox Ld")
        self.assertIsNone(catalog.by_face("Bet>3Pillz:+3Life", 8, 4, 4))
        # Live, 23 Dec 2026: passed for Jane Ramba Cr ("-2 Opp Damage, Min 1").
        self.assertEqual(catalog.by_face("Asmmetiyi-3opp Damage,MinO Oamage+2", 7, 4, 3).name, "ED-O")

    def test_cards_released_since_november(self):
        # Live, 23 Dec 2026: "MISS YSMERETH" 9/3 was played as Ysmereth 8/4.
        from urban_rivals.star_catalog import StarCatalog
        catalog = StarCatalog()
        miss = catalog.resolve("MISSYSMERETH", stars=3, power=9, damage=3)
        self.assertEqual((miss.name, miss.power, miss.damage, len(miss.card.ability)), ("Miss Ysmereth", 9, 3, 1))
        self.assertEqual(catalog.resolve("YSMERETH", stars=4, power=9, damage=4).name, "Ysmereth")
        self.assertEqual(catalog.resolve("BLAIR", stars=5, power=9, damage=8).card.ability[0].stat, "cancel_power")
        for name in ("Maelstrom", "Dark Walker", "Dr Quartz", "Ray Gunn", "Circana", "Miss Ysmereth", "Zarduxxt", "Blair"):
            levels = catalog.evolutions(name)
            self.assertGreaterEqual(len(levels), 3, name)
            self.assertTrue(all(e.ability_parsed and e.bonus_parsed for e in levels), name)
        self.assertIn("Infiltrates(Bangers|Freaks|GHEIST|La Junta)", catalog.resolve("Dark Walker").ability_text)

    def test_a_card_newer_than_the_saved_pages(self):
        from unittest.mock import patch
        from urban_rivals import star_catalog
        new = {"name": "Brandnew", "clan": "Jungo", "level": 3, "power": 9, "damage": 3, "ability": "Power +1", "bonus": "+2 Life"}
        with patch.object(star_catalog, "LIVE_CARDS", (new,)):
            catalog = star_catalog.StarCatalog()
        self.assertEqual(catalog.resolve("BRANDNEW", stars=3, power=9, damage=3).name, "Brandnew")
        self.assertEqual(catalog.resolve("BRANDNEW").name, "Brandnew")
        # Only its 3-star level has been seen: no guess about another one.
        for seen in (dict(stars=5, power=9, damage=7), dict(stars=5, power=9), dict(stars=2, power=8)):
            self.assertIsNone(catalog.resolve("BRANDNEW", **seen))

    def test_dec_2026_card_in_hand_with_dark_stars_is_not_played(self):
        # Live, 12 Dec 2026, round 4: their lead Eyrton Cr has dark stars but
        # coloured icons. Taken for played, it hid both boards of the round.
        from PIL import Image
        from urban_rivals.vision import Catalog
        from urban_rivals.vod import AdvisorReader
        image = Image.open(FRAMES / "browser_dec26_dark_stars.jpg").convert("RGB")
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        self.assertEqual([[reader.grey_card(image, x, side) for x in reader.CENTERS] for side in (0, 1)],
                         [[True, True, False, True], [False, True, True, True]])
        board = reader.board(image, None, None, allow_mid_match=True)
        self.assertEqual((board.state.round, board.state.leader, board.observed_card), (4, 1, 0))
        self.assertEqual([(p.life, p.pillz) for p in board.state.players], [(7, 0), (10, 4)])

    def test_dec_2026_round_4_reads_grey_cards_and_last_rounds_winner(self):
        # Round 4 of a live match: played cards are grey with no pill marker,
        # the opponent's HUD is lit blue ("10", "0"), and round 3's winner
        # (their Pam) is still in colour; our loser Moriadanov has grey stars. The engine places it: from 12 life,
        # Pam's 5 damage leaves us 7.
        from dataclasses import replace
        from PIL import Image
        from urban_rivals.vision import Catalog, UNREAD_SPEND
        from urban_rivals.vod import AdvisorReader
        image = Image.open(FRAMES / "browser_dec26_r4.jpg").convert("RGB")
        reader = AdvisorReader(ocr=self.ocr, catalog=Catalog(allow_star_fallback=True))
        self.assertEqual([[reader.grey_card(image, x, side) for x in reader.CENTERS] for side in (0, 1)],
                         [[False, True, True, True], [False, True, True, False]])
        self.assertEqual(reader._located_resources(image),
                         {"opponent_life": 10, "opponent_pillz": 0, "our_life": 7, "our_pillz": 0})
        # Hands as the round-3 board had them.
        real = reader.played_pillz
        reader.played_pillz = lambda image, x, side: UNREAD_SPEND if x > .3 else None
        hands = reader.board(image, None, None, allow_mid_match=True).state
        reader.played_pillz = real
        previous = replace(hands, round=3, leader=1, players=(
            replace(hands.players[0], used=(2, 3), life=12, pillz=0),
            replace(hands.players[1], used=(1, 2), life=10, pillz=4)))
        reader.initial_hand = tuple(p.hand for p in hands.players)
        board = reader.board(image, previous, None, allow_mid_match=True)
        self.assertEqual([p.used for p in board.state.players], [(2, 3, 1), (1, 2, 3)])   # in the order played
        self.assertEqual((board.state.round, board.state.leader), (4, 0))
        self.assertEqual((board.spent[0][1], board.spent[1][3]), (0, 4))
        # Later frames of the same turn keep what was worked out.
        again = reader.board(image, board.state, None, allow_mid_match=True)
        self.assertEqual([p.used for p in again.state.players], [(2, 3, 1), (1, 2, 3)])
        # So they do in a match followed from round 1, where the winner's bet,
        # not printed yet, stopped the session with a TypeError (23 Dec 2026).
        reader._ordered = True
        again = reader.board(image, again.state, None, allow_mid_match=True)
        self.assertEqual([p.used for p in again.state.players], [(2, 3, 1), (1, 2, 3)])

    def test_advisor_reader_keeps_the_reference_layout(self):
        from PIL import Image
        from urban_rivals.vod import AdvisorReader
        reader = AdvisorReader(self.ocr)
        image = Image.open(FRAMES / "advisor_round1.png").convert("RGB").resize((1318, 744))
        self.assertTrue(reader.round_scene(image))
        self.assertEqual(reader.layout, "reference")
        self.assertIsNone(reader.geometry)
