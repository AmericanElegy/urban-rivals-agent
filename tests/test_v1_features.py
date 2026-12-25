"""Unit tests for v1 features: StarCatalog, mode_policy, calibration, and multi-mode bridge."""
import tempfile
import unittest
from pathlib import Path

from urban_rivals.bridge import validate_frame
from urban_rivals.calibration import default_points, load_calibration, save_calibration
from urban_rivals.engine import Card, Player, State
from urban_rivals.mode_policy import recommend_move
from urban_rivals.star_catalog import StarCatalog


class StarCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = StarCatalog()

    def test_loads_all_official_cards_with_star_levels(self):
        self.assertGreaterEqual(len(self.catalog), 2500)

    def test_ratsky_per_star_abilities_differ_by_level(self):
        lv1 = self.catalog.resolve("Ratsky", stars=1)
        lv2 = self.catalog.resolve("Ratsky", stars=2)
        lv3 = self.catalog.resolve("Ratsky", stars=3)
        self.assertIsNotNone(lv1)
        self.assertIsNotNone(lv2)
        self.assertIsNotNone(lv3)
        self.assertIn("Attack", lv1.ability_text)
        self.assertIn("Power", lv2.ability_text)
        self.assertIn("Damage", lv3.ability_text)

    def test_resolves_intermediate_star_by_stats_when_stars_missing(self):
        evos = self.catalog.evolutions("Ratsky")
        self.assertGreaterEqual(len(evos), 3)
        resolved = self.catalog.resolve("Ratsky", stars=None, power=evos[0].power, damage=evos[0].damage)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.damage, evos[0].damage)

    def test_fuzzy_ocr_name_resolves_x_odus_to_x_0dus(self):
        evo = self.catalog.resolve("X-ODUS")
        self.assertIsNotNone(evo)
        self.assertEqual(evo.norm_name, "x0dus")

    def test_unmodeled_abilities_fall_back_gracefully_without_crashing(self):
        # Even cards with bespoke or persistent abilities resolve to a valid Card.
        evos = self.catalog.evolutions("ARN 2000")
        if evos:
            self.assertEqual(evos[-1].card.name, "ARN 2000")


class ModePolicyTests(unittest.TestCase):
    def test_recommends_moves_for_training_efc_and_tourney(self):
        c1 = Card("Alpha", 7, 5, 3, "Bangers")
        c2 = Card("Beta", 6, 4, 2, "Bangers")
        p0 = Player((c1, c2), life=12, pillz=12)
        p1 = Player((c2, c1), life=12, pillz=12)
        state = State((p0, p1), leader=0, round=1, day=True)

        for mode in ("training", "efc", "tourney"):
            rec = recommend_move(state, side=0, mode=mode)
            self.assertEqual(rec.mode, mode)
            self.assertIn(rec.card_index, (0, 1))
            self.assertGreaterEqual(rec.pillz, 0)
            self.assertLessEqual(rec.pillz, 12)


class CalibrationTests(unittest.TestCase):
    def test_save_and_load_calibration_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calibration.json"
            pts = default_points()
            pts["hand_0"] = {"x": 0.21, "y": 0.74}
            saved = save_calibration(path, {"points": pts})
            loaded = load_calibration(path)
            self.assertEqual(saved["hand_0"], {"x": 0.21, "y": 0.74})
            self.assertEqual(loaded["hand_0"], {"x": 0.21, "y": 0.74})

    def test_rejects_out_of_range_coordinates(self):
        pts = default_points()
        pts["confirm_btn"] = {"x": 1.5, "y": 0.5}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                save_calibration(Path(tmp) / "calibration.json", {"points": pts})


class MultiModeFrameTests(unittest.TestCase):
    def test_validate_frame_accepts_training_efc_tourney_and_advisor(self):
        for mode in ("training", "efc", "tourney"):
            validate_frame(
                {
                    "schema": "urban-rivals/frame/v1",
                    "url": "https://www.urban-rivals.com/game/play/webgl/",
                    "captured_at": 100.0,
                    "sequence": 1,
                    "run_id": "a" * 32,
                    "mode": mode,
                    "execute": False,
                    "advisor": True,
                },
                now=101.0,
            )


class LiveReadinessTests(unittest.TestCase):
    def test_read_resources_falls_back_to_counter_and_labels_errors(self):
        from urban_rivals.vision import CanvasReader, RecognitionError

        class FallbackOCR:
            def number(self, image, box, palette="white"):
                return ""

            def counter(self, image, box):
                return "12"

        reader = object.__new__(CanvasReader)
        reader.ocr = FallbackOCR()
        res = reader.read_resources(None)
        self.assertEqual(res["our_life"], 12)
        self.assertEqual(res["opponent_pillz"], 12)

        class FailingOCR:
            def number(self, image, box, palette="white"):
                return ""

            def counter(self, image, box):
                return ""

        reader.ocr = FailingOCR()
        with self.assertRaisesRegex(RecognitionError, r"our_life:"):
            reader.read_resources(None)

    def test_advisor_supports_mid_match_rounds_and_open_stake_panel(self):
        from urban_rivals.vision import Board, VisionSession

        c1 = Card("Alpha", 7, 5, 3, "Bangers")
        c2 = Card("Beta", 6, 4, 2, "Bangers")
        c3 = Card("Gamma", 7, 4, 3, "Bangers")
        c4 = Card("Delta", 5, 5, 2, "Bangers")
        p0 = Player((c1, c2, c3, c4), life=12, pillz=10, used=(0,))
        p1 = Player((c2, c1, c4, c3), life=10, pillz=9, used=(1,))
        state_r2 = State((p0, p1), leader=0, round=2, day=True)

        class AdvisorReader:
            CENTERS = (0.22, 0.40, 0.59, 0.77)

            def __init__(self):
                self.stake = False
                self.saw_allow_mid_match = False

            def text(self, image, box, minimum=0.85):
                return "CONFIRM THE STAKE" if self.stake else "ROUND 2/4 YOUR TURN"

            def board(self, image, previous=None, submitted=None, allow_mid_match=False):
                self.saw_allow_mid_match = allow_mid_match
                return Board(state_r2, None, 60, ((2, None, None, None), (None, 3, None, None)))

        reader = AdvisorReader()
        session = VisionSession(reader=reader, execute=False, mode="training", advisor=True)
        res1 = session.step(None)
        self.assertTrue(reader.saw_allow_mid_match)
        self.assertIsNone(res1["action"])
        self.assertIn("recommendation", res1)

        reader.stake = True
        res2 = session.step(None)
        self.assertIsNone(res2["action"])
        self.assertIn("stake panel", res2["status"].lower())

    def test_advisor_keeps_watching_into_the_next_match(self):
        from urban_rivals.vision import Board, VisionSession

        c1 = Card("Alpha", 7, 5, 3, "Bangers")
        c2 = Card("Beta", 6, 4, 2, "Bangers")
        r1 = State((Player((c1, c2), life=12, pillz=12), Player((c2, c1), life=12, pillz=12)),
                   leader=0, round=1, day=True)
        r2 = State((Player((c1, c2), life=12, pillz=9, used=(0,)), Player((c2, c1), life=7, pillz=8, used=(1,))),
                   leader=0, round=2, day=True)

        class Reader:
            CENTERS = (0.22, 0.40, 0.59, 0.77)
            screen = "board"
            state = r1

            def text(self, image, box, minimum=0.85):
                return "VICTORY PLAY AGAIN" if self.screen == "end" else "ROUND 1/4 YOUR TURN"

            def board(self, image, previous=None, submitted=None, allow_mid_match=False):
                return Board(self.state, None, 60, ((None, None), (None, None)))

        finished = []

        class Recorder:
            def round(self, *args, **kwargs):
                pass

            def finish(self, match, mode, result):
                finished.append((match, result))

        reader = Reader()
        session = VisionSession(reader=reader, execute=False, mode="efc", advisor=True, recorder=Recorder())
        session.step(None)
        first_match = session.session_id
        reader.screen = "end"
        ended = session.step(None)
        self.assertNotIn("stop", ended)
        self.assertIsNone(ended["action"])
        self.assertEqual(finished, [(first_match, "victory")])
        self.assertIsNone(session.state)
        reader.screen = "board"
        self.assertIn("recommendation", session.step(None))
        self.assertNotEqual(session.session_id, first_match)
        # A new match seen without its predecessor's result screen also
        # gets its own id; Auto-Play still stops at the result screen.
        reader.state = r2
        session.step(None)
        second = session.session_id
        reader.state = r1
        session.step(None)
        self.assertNotEqual(session.session_id, second)
        auto = VisionSession(reader=reader, execute=False, mode="efc")
        reader.screen = "end"
        self.assertTrue(auto.step(None)["stop"])

    def test_session_report_lists_only_what_needs_a_look(self):
        import json, tempfile, time
        from pathlib import Path
        from urban_rivals.session_report import report

        now = time.time()
        rows = [{"type": "round", "match": "a" * 32, "round": r, "time": now - 600 + r, "replays": True}
                for r in (1, 2, 3, 4)]
        rows += [{"type": "result", "match": "a" * 32, "result": "victory", "time": now - 590},
                 {"type": "round", "match": "b" * 32, "round": 1, "time": now - 300, "replays": False},
                 {"type": "result", "match": "b" * 32, "result": "defeat", "time": now - 200},
                 {"type": "round", "match": "c" * 32, "round": 1, "time": now - 100, "replays": False,
                  "source": "video.mp4"}]
        with tempfile.TemporaryDirectory() as d:
            Path(d, "matches.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            flag = Path(d, "flags", time.strftime("%Y%m%d-%H%M%S", time.localtime(now - 250)))
            flag.mkdir(parents=True)
            (flag / "note.txt").write_text("their card", encoding="utf-8")
            text = report(d, 1, now)
        self.assertIn("2 matches", text)
        self.assertIn("all 4 rounds: 1 of 2", text)
        self.assertIn("round 1: engine does not replay it", text)
        self.assertIn("missing round 2, 3, 4", text)
        self.assertIn('"their card"', text)
        self.assertNotIn("cccccccc", text)

    def test_session_report_lists_advice_given_on_a_misread_board(self):
        from urban_rivals.session_report import _misread

        hands = [[{"name": "A", "power": 7, "damage": 4, "stars": 3, "clan": "Rescue"}],
                 [{"name": "B", "power": 6, "damage": 5, "stars": 3, "clan": "GHEIST"}]]
        row = {"hands": hands, "day": False, "we_led": True, "used": [[1], [0]],
               "before": [{"life": 8, "pillz": 6}, {"life": 7, "pillz": 9}]}
        def board(**changes):
            return {"board": {"day": False, "leader": 0, "players": [
                {"life": 8, "pillz": 6, "used": [1], "hand": ["A 7/4 3* Rescue"]},
                {"life": 7, "pillz": 9, "used": [0], "hand": ["B 6/5 3* GHEIST"]}], **changes}}
        self.assertEqual(_misread(board(), row), [])
        self.assertEqual(_misread(board(day=None), row), [])
        self.assertEqual(_misread(board(day=True, leader=1), row), ["wrong night clock", "wrong player first"])
        # Live 24 Dec 07:23: a false round 4 with round 3's life and pillz.
        stale = board(players=[{"life": 13, "pillz": 6, "used": [1], "hand": ["A 7/4 3* Rescue"]},
                               {"life": 7, "pillz": 12, "used": [], "hand": ["B 5/5 3* GHEIST"]}])
        self.assertEqual(_misread(stale, row), [
            "our life and pillz read 13 and 6, were 8 and 6", "their life and pillz read 7 and 12, were 7 and 9",
            "their played cards", "B read as B 5/5 3* GHEIST"])
        self.assertEqual(_misread(None, row), [])

    def test_session_report_compares_advice_with_what_was_played(self):
        import json, tempfile, time
        from pathlib import Path
        from urban_rivals.session_report import report

        now = time.time()
        ours, theirs = ["A", "B", "C", "D"], ["E", "F", "G", "H"]
        hands = [[{"name": n} for n in hand] for hand in (ours, theirs)]
        def reading(t, number, card, pillz, win):
            return {"time": t, "status": "Advisor: x", "round": number, "cards": [ours, theirs],
                    "board": {"round": number, "players": [{"life": 14, "pillz": 12}] * 2},
                    "recommendation": {"card_name": card, "pillz": pillz, "fury": False, "win_prob": win}}
        def played(t, number, card, pillz, winner):
            return {"type": "round", "match": "a" * 32, "round": number, "time": t, "replays": True, "hands": hands,
                    "played": [card, 0], "pillz": [pillz, 1], "fury": [False, None], "winner": winner,
                    "before": [{"life": 14, "pillz": 12}] * 2}
        readings = [reading(now - 100, 1, "A", 3, .999),
                    {"time": now - 90, "status": "Advisor: frame not readable (x); waiting"},
                    reading(now - 60, 3, "C", 0, .4),
                    {"time": now - 20, "status": "Advisor: match ended; waiting for the next match"},
                    reading(now - 10, 1, "B", 2, .5)]
        rows = [played(now - 80, 1, 0, 3, 0), played(now - 61, 2, 1, 2, 1), played(now - 40, 3, 2, 4, 1),
                {"type": "result", "match": "a" * 32, "result": "defeat", "time": now - 20}]
        with tempfile.TemporaryDirectory() as d:
            Path(d, "advisor-frames").mkdir()
            Path(d, "advisor-frames", "readings.jsonl").write_text("\n".join(map(json.dumps, readings)), encoding="utf-8")
            Path(d, "matches.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            text = report(d, 1, now)
        self.assertIn("Won 0, lost 1", text)
        self.assertIn("Advice given: 2 of 3 rounds", text)
        self.assertIn("Followed exactly: 1 rounds, 1 won", text)
        self.assertIn("Same card, other bid: 1 rounds, 0 won", text)
        self.assertIn("A, 3 pillz | 100% (suspicious) | A, 3 pillz (followed) | won", text)
        self.assertIn("**no advice** |  | B, 2 pillz | lost", text)
        self.assertIn("could not read: x (x1)", text)

    def test_flag_keeps_the_last_frames_and_readings(self):
        import tempfile
        from PIL import Image
        from urban_rivals.bridge import save_flag

        with tempfile.TemporaryDirectory() as d:
            frames = [(i, Image.new("RGB", (16, 9))) for i in (7, 8)]
            folder = save_flag(d, "round 2 wrong", frames, [{"sequence": 8, "status": "Advisor: x"}])
            self.assertEqual(sorted(f.name for f in folder.iterdir()),
                             ["frame-0007.png", "frame-0008.png", "note.txt", "readings.jsonl"])
            self.assertEqual((folder / "note.txt").read_text(encoding="utf-8"), "round 2 wrong")
            self.assertEqual(folder.parent.name, "flags")

    def test_advisor_frames_are_kept_with_their_readings_up_to_a_limit(self):
        import json
        import tempfile
        from PIL import Image
        from urban_rivals.bridge import keep_advisor_frame

        with tempfile.TemporaryDirectory() as d:
            for sequence in range(1, 5):
                keep_advisor_frame(d, Image.new("RGB", (16, 9)), {"status": f"s{sequence}"}, sequence, "run", limit=3)
            folder = Path(d) / "advisor-frames"
            frames = sorted(f.name for f in folder.glob("*.jpg"))
            self.assertEqual([name[-9:] for name in frames], ["00002.jpg", "00003.jpg", "00004.jpg"])
            readings = [json.loads(line) for line in (folder / "readings.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["status"] for r in readings], ["s1", "s2", "s3", "s4"])
            self.assertEqual(readings[-1]["frame"], frames[-1])

    def test_what_is_kept_after_the_answer_says_how_long_it_took(self):
        import json
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        from PIL import Image
        from urban_rivals import session_report
        from urban_rivals.bridge import keep_watching

        with tempfile.TemporaryDirectory() as d, patch.object(session_report, "write") as write:
            session, image = SimpleNamespace(reader=None), Image.new("RGB", (16, 9))
            for sequence, status in enumerate(("Advisor: x", "Advisor: match ended", "Advisor: match ended"), 1):
                keep_watching(Path(d), session, image, {"status": status},
                              {"sequence": sequence, "captured_at": 100.0}, "run", 100.5)
            readings = [json.loads(line) for line in
                        (Path(d) / "advisor-frames" / "readings.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["wait"] for r in readings], [.5, .5, .5])
            self.assertTrue(all("read" in r for r in readings))
            self.assertEqual(len((Path(d) / "receipts.jsonl").read_text(encoding="utf-8").splitlines()), 3)
            write.assert_called_once()       # one report per match, not per frame

    def test_advisor_skips_an_unreadable_frame_but_inspect_stops(self):
        from urban_rivals.vision import Board, RecognitionError, VisionSession

        c1 = Card("Alpha", 7, 5, 3, "Bangers")
        c2 = Card("Beta", 6, 4, 2, "Bangers")
        state = State((Player((c1, c2), life=12, pillz=12), Player((c2, c1), life=12, pillz=12)),
                      leader=0, round=1, day=True)

        class FlakyReader:
            CENTERS = (0.22, 0.40, 0.59, 0.77)
            fail = False

            def text(self, image, box, minimum=0.85):
                return "ROUND 1/4 YOUR TURN"

            def board(self, image, previous=None, submitted=None, allow_mid_match=False):
                if self.fail:
                    raise RecognitionError("Played-card overlays disagree with round number")
                return Board(state, None, 60, ((None, None), (None, None)))

        reader = FlakyReader()
        session = VisionSession(reader=reader, execute=False, mode="efc", advisor=True)
        first = session.step(None)
        reader.fail = True
        skipped = session.step(None)
        self.assertNotIn("stop", skipped)
        self.assertIsNone(skipped["action"])
        self.assertIn("not readable", skipped["status"])
        self.assertEqual(skipped["recommendation"], first["recommendation"])
        reader.fail = False
        self.assertIn("recommendation", session.step(None))

        strict = VisionSession(reader=reader, execute=False, mode="efc", advisor=False)
        reader.fail = True
        with self.assertRaises(RecognitionError):
            strict.step(None)

    def test_recommend_move_respects_allow_fury_false_for_autoplay(self):
        c1 = Card("Alpha", 7, 5, 3, "Bangers")
        c2 = Card("Beta", 6, 4, 2, "Bangers")
        p0 = Player((c1, c2), life=12, pillz=12)
        p1 = Player((c2, c1), life=12, pillz=12)
        state = State((p0, p1), leader=0, round=1, day=True)

        for mode in ("training", "efc", "tourney"):
            rec = recommend_move(state, side=0, mode=mode, allow_fury=False)
            self.assertFalse(rec.fury)


class RememberedOcrTests(unittest.TestCase):
    def test_unchanged_regions_are_not_read_twice(self):
        import numpy as np
        from types import SimpleNamespace
        from urban_rivals.vision import _RememberedOCR

        class Model:
            text_det = SimpleNamespace(limit_side_len=192, limit_type="min")
            calls = 0

            def __call__(self, pixels, **options):
                Model.calls += 1
                return ([(None, f"read {Model.calls}", 1.0)], None)

        ocr = _RememberedOCR(Model())
        crop = np.full((20, 40, 3), 30, np.uint8)
        crop[5:15, 10:30] = 230                      # white text on dark
        first = ocr(crop)
        self.assertIs(ocr(crop.copy()), first)        # the same pixels
        noisy = crop.copy(); noisy[::3, ::2] += 6     # capture noise
        self.assertIs(ocr(noisy), first)
        changed = crop.copy(); changed[5:15, 20:30] = 30   # part of the text gone
        self.assertIsNot(ocr(changed), first)
        self.assertIsNot(ocr(crop, use_det=False), first)  # other options read afresh
        Model.text_det.limit_side_len = 736
        self.assertIsNot(ocr(crop), first)                 # other detector settings too
        self.assertEqual(Model.calls, 4)


if __name__ == "__main__":
    unittest.main()
