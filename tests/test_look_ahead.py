"""A match's first suggestion took up to 9 s live (23 Dec 2026): the dealt cards
are read before YOUR TURN shows, and the current client is not searched for the
older layout."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from urban_rivals import vision, vod

try:
    import cv2  # noqa: F401
    import rapidocr_onnxruntime  # noqa: F401
    from PIL import Image
    HAVE_OCR = True
except ImportError:
    HAVE_OCR = False

FRAMES = Path(__file__).parent / "fixtures" / "frames"


class SessionTests(unittest.TestCase):
    def session(self, **options):
        self.calls = []
        reader = SimpleNamespace(initial_hand=None, look_ahead=lambda image, busy: self.calls.append(image) or True)
        return vision.VisionSession(reader=reader, advisor=True, **options)

    def test_only_before_a_match_is_read_and_at_most_twice(self):
        session = self.session()
        self.assertEqual([session.look_ahead(i) for i in range(4)], [True, True, False, False])
        session._next_match()
        self.assertTrue(session.look_ahead(4))
        session._next_match()
        session.state = object()
        self.assertFalse(session.look_ahead(5))
        self.assertEqual(self.calls, [0, 1, 4])

    def test_looks_cut_short_are_limited_by_their_time(self):
        session = self.session()
        clock = [0.0]
        def cut_short(image, busy):
            self.calls.append(image)
            clock[0] += 1.0
            return False
        session.reader.look_ahead = cut_short
        with mock.patch.object(vision.time, "monotonic", lambda: clock[0]):
            for i in range(30):
                self.assertFalse(session.look_ahead(i))
        self.assertEqual(len(self.calls), 8)

    def test_auto_play_never_looks_ahead(self):
        session = self.session()
        session.execute = True
        self.assertFalse(session.look_ahead(0))
        session.execute, session.advisor = False, False
        self.assertFalse(session.look_ahead(0))
        self.assertEqual(self.calls, [])


@unittest.skipUnless(HAVE_OCR, "local OCR not installed")
class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = vision.Catalog(allow_star_fallback=True)

    def reader(self, name, ocr=None):
        reader = vod.AdvisorReader(ocr=ocr or vision.LocalOCR(), catalog=self.catalog)
        reader.capture = Image.open(FRAMES / name).convert("RGB")
        return reader, reader.capture.resize((1318, 744))

    def test_the_board_is_the_same_and_mostly_read_already(self):
        plain, image = self.reader("browser_dec26_r1.jpg")
        expected = plain.board(image, allow_mid_match=True)
        ahead, image = self.reader("browser_dec26_r1.jpg")
        model = ahead.ocr.model._model
        reads = []
        ahead.ocr.model._model = Counted(model, reads)
        self.assertTrue(ahead.look_ahead(image))
        self.assertIsNone(ahead.initial_hand)                   # nothing of it is kept but the OCR's memory
        self.assertIsNone(getattr(ahead, "round_seen", None))
        before = len(reads)
        found = ahead.board(image.copy(), allow_mid_match=True)
        self.assertEqual((found.state, found.observed_card), (expected.state, expected.observed_card))
        self.assertLess(len(reads) - before, before / 5)

    def test_it_stops_when_a_new_frame_waits(self):
        reader, image = self.reader("browser_dec26_r1.jpg")
        asked = []
        self.assertFalse(reader.look_ahead(image, lambda: asked.append(1) or len(asked) > 5))
        self.assertLess(len(asked), 60)
        self.assertIsNotNone(reader.board(image, allow_mid_match=True))     # the shared reader is unharmed

    def test_a_menu_is_not_read_ahead(self):
        reader, _ = self.reader("browser_dec26_r1.jpg")
        reader.capture = None
        with mock.patch.object(vod, "_LookAhead", side_effect=AssertionError):
            self.assertFalse(reader.look_ahead(Image.new("RGB", (1318, 744), "navy")))

    def test_the_current_client_is_not_searched_for_the_older_layout(self):
        reader, image = self.reader("browser_dec26_r1.jpg")
        with mock.patch.object(vod, "locate_canvas", side_effect=AssertionError), \
                mock.patch.object(vision.CanvasReader, "round_scene", return_value=False):
            self.assertFalse(reader.round_scene(image))

    def test_a_menu_is_searched_once_a_frame_and_one_frame_in_three(self):
        reader, _ = self.reader("browser_dec26_r1.jpg")
        reader.capture = None
        with mock.patch.object(vod, "locate_canvas", return_value=None) as search:
            for _ in range(6):
                frame = Image.new("RGB", (1318, 744), "navy")
                reader._canvas(frame)
                reader._canvas(frame)
        self.assertEqual(search.call_count, 2)


class Counted:
    def __init__(self, model, reads):
        self._model, self._reads = model, reads

    def __getattr__(self, name):
        return getattr(self._model, name)

    def __call__(self, *args, **options):
        self._reads.append(1)
        return self._model(*args, **options)


if __name__ == "__main__":
    unittest.main()
