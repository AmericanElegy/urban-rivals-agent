"""24 Dec 2026: an end screen left open for 80 minutes was read 2,436 times and
its frames pushed whole matches out of advisor-frames; and an opponent who left
right after a clash took that round out of the log."""
import base64
import importlib.util
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

from tests.test_final_round import Recorder, hud
from tests.test_last_round_lead import ROUND3, Reader
from urban_rivals import bridge
from urban_rivals.engine import Move, resolve
from urban_rivals.vision import VisionSession

FRAMES = Path(__file__).parent / "fixtures" / "frames"
ENDED = {"status": "Advisor: match ended; waiting for the next match", "action": None, "clear": True}


def screen(share=0.0, shade=200):
    """A grey screen with this share of it in another shade."""
    a = np.full((90, 160), 90, np.uint8)
    a.reshape(-1)[:round(share * a.size)] = shade
    return Image.fromarray(a).resize((1318, 744), Image.NEAREST).convert("RGB")


class StillScreenTests(unittest.TestCase):
    def session(self, result=ENDED):
        s = SimpleNamespace()
        self.assertIsNone(bridge.still_ended(s, screen()))      # nothing read yet
        bridge.note_ended(s, result)
        return s

    def test_a_still_end_screen_is_answered_without_reading(self):
        s = self.session()
        self.assertEqual(bridge.still_ended(s, screen()), ENDED)
        self.assertEqual(bridge.still_ended(s, screen(.0126)), ENDED)       # the most it moved live

    def test_any_new_screen_is_read(self):
        self.assertIsNone(bridge.still_ended(self.session(), screen(.117)))     # the least a new one differed

    def test_it_is_read_again_from_time_to_time(self):
        s = self.session()
        with patch.object(bridge.time, "time", return_value=time.time() + bridge.IDLE_FULL_READ + 1):
            self.assertIsNone(bridge.still_ended(s, screen()))

    def test_no_other_answer_is_ever_repeated(self):
        for status in ("Waiting for a readable YOUR TURN board", "Advisor: [EFC] Jean (2 stars) with 0 Pillz"):
            self.assertIsNone(bridge.still_ended(self.session({"status": status}), screen()))
        s = self.session()
        self.assertIsNotNone(bridge.still_ended(s, screen()))
        bridge.note_ended(s, {"status": "Waiting"})
        self.assertIsNone(bridge.still_ended(s, screen()))

    def test_through_the_bridge(self):
        read = []

        class Session:
            advisor, execute, reader = True, False, None

            def __init__(self, **_):
                pass

            def step(self, image):
                read.append(image)
                return dict(ENDED) if len(read) < 3 else {"status": "Waiting", "action": None}

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with tempfile.TemporaryDirectory() as d, patch.object(bridge, "IDLE_REPLY", 0), patch("urban_rivals.session_report.write"):
            server = threading.Thread(target=bridge.serve, kwargs=dict(port=port, output=d, session_factory=Session), daemon=True)
            server.start()

            def call(path, data):
                token = (Path(d) / "pairing-token.txt").read_text(encoding="utf-8")
                return json.load(urlopen(Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(data).encode(), headers={
                    "Content-Type": "application/json", "Authorization": "Bearer " + token}), timeout=10))

            for _ in range(100):
                try:
                    urlopen(f"http://127.0.0.1:{port}/health", timeout=5).close()
                    break
                except OSError:
                    time.sleep(.1)
            try:
                answers = []
                for sequence, image in enumerate((screen(), screen(.01), screen(), screen(.3), screen(.9)), 1):
                    stream = io.BytesIO()
                    image.save(stream, format="PNG")
                    answers.append(call("/step", dict(
                        schema="urban-rivals/frame/v1", url="https://www.urban-rivals.com/game/play/webgl/",
                        captured_at=time.time(), sequence=sequence, run_id="test-run-identity-0001", mode="efc",
                        execute=False, advisor=True, png=base64.b64encode(stream.getvalue()).decode())))
            finally:
                call("/shutdown", {})
                server.join(10)
            self.assertEqual([a["sequence"] for a in answers], [1, 2, 3, 4, 5])
            self.assertEqual([a["status"] for a in answers], [ENDED["status"]] * 4 + ["Waiting"])
            self.assertEqual(len(read), 3)                                  # 1, 4 and 5
            self.assertEqual(len(list((Path(d) / "advisor-frames").glob("*.jpg"))), 3)


class LeftAfterTheClashTests(unittest.TestCase):
    """Round 3 was fought and ended nothing; then the opponent left."""

    def setUp(self):
        self.after = resolve(ROUND3, Move(1, 1), Move(2, 6))
        self.assertFalse(self.after.terminal)

    def close(self, lives, left=True, pair=(1, 2)):
        class Leaving(Recorder):
            def finish(self, match_id, mode, result, left=False):
                self.results.append((result, left))

        s = VisionSession(Reader(None, ""), execute=False, advisor=True, iterations=10, mode="efc", recorder=Leaving())
        s.state = ROUND3
        s._clash_pairs = (ROUND3, {pair}) if pair else None
        s.reader.hud = hud(self.after)
        s._note_round3_hud(None)
        s._end_match("victory", lives, left)
        self.assertEqual(s.recorder.results, [("victory", left)])
        return s.recorder.rounds

    def test_the_round_is_recorded(self):
        (before, after, spent, marks), = self.close(tuple(p.life for p in self.after.players))
        self.assertEqual((before, after), (ROUND3, self.after))
        self.assertEqual((spent[0][1], spent[1][2]), (1, 6))
        self.assertTrue(marks["final"])

    def test_not_without_the_lives_of_the_result_screen(self):
        self.assertEqual(self.close(None), [])

    def test_not_when_those_lives_disagree(self):
        self.assertEqual(self.close(tuple(p.life + 1 for p in self.after.players)), [])

    def test_not_when_they_left_before_the_clash(self):
        self.assertEqual(self.close(tuple(p.life for p in ROUND3.players)), [])

    def test_a_match_nobody_left_still_has_to_end(self):
        self.assertEqual(self.close(tuple(p.life for p in self.after.players), left=False), [])


class OpponentRankTests(unittest.TestCase):
    """The result screen's "Titan - LV.157" goes into the log; no name does."""

    @unittest.skipUnless(importlib.util.find_spec("rapidocr_onnxruntime"), "local OCR not installed")
    def test_read_from_the_result_screen(self):
        from urban_rivals.vision import CanvasReader, LocalOCR
        reader = SimpleNamespace(ocr=LocalOCR())
        for name, rank in (("divinity-481", ("Divinity", 481)), ("eternal-1082", ("Eternal", 1082)), ("titan-157", ("Titan", 157))):
            image = Image.new("RGB", (1318, 744))
            image.paste(Image.open(FRAMES / f"rank-{name}.png").convert("RGB"), (int(.515 * 1318), int(.695 * 744)))
            self.assertEqual(CanvasReader.opponent_rank(reader, image), rank)
        self.assertIsNone(CanvasReader.opponent_rank(reader, Image.new("RGB", (1318, 744))))

    def test_only_a_clear_title_and_level_count(self):
        from urban_rivals.vision import CanvasReader
        for words, rank in (([("Titan . LV.100 . E..", .9)], ("Titan", 100)), ([("Titan LV.100", .6)], None),
                            ([("IV.81", .9)], None), ([("Titan LV.10000", .9)], None), ([], None),
                            ([("Titan LV.100", .9), ("Guru LV.81", .9)], None)):
            reader = SimpleNamespace(ocr=SimpleNamespace(detect=lambda *_: ([(None, *w) for w in words], None)))
            self.assertEqual(CanvasReader.opponent_rank(reader, Image.new("RGB", (1318, 744))), rank, words)

    def test_written_with_the_result(self):
        from urban_rivals.recorder import MatchRecorder
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "matches.jsonl"
            MatchRecorder(path).finish("m1", "efc", "defeat", rank=("Titan", 157))
            MatchRecorder(path).finish("m2", "efc", "victory", left=True)
            a, b = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
        self.assertEqual((a["result"], a["opponent_title"], a["opponent_level"]), ("defeat", "Titan", 157))
        self.assertNotIn("opponent_level", b)
        self.assertTrue(b["left"])


if __name__ == "__main__":
    unittest.main()
