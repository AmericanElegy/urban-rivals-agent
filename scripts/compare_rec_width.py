"""Offline check: does a narrower recognizer width change LocalOCR.number()?

RapidOCR pads every recognizer input to rec_image_shape (3x48x320). Digit
masks are about square, so most of each recognizer-only call is padding.
This replays saved canvas frames through LocalOCR.number() for every card
stat box. The baseline uses the stock recognizer. Each candidate width uses
its own TextRecognizer with rec_image_shape=[3,48,W], and only for number()'s
recognizer-only calls (use_det=False); detector calls are unchanged.
The comparison uses the final values number() returns, not raw scores.

Run from the repo root:
    python scripts/compare_rec_width.py
    python scripts/compare_rec_width.py local/advisor-frames tests/fixtures/frames --widths 320 160 96

Width 320 through the swapped recognizer is a control: it must match the
baseline exactly, or the harness itself is wrong. Reads images only; sends
nothing and writes one JSON report.
"""
import argparse
import copy
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from urban_rivals.vision import CanvasReader, LocalOCR  # noqa: E402

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
CANONICAL = (1318, 744)
# (side, stat_y) as CanvasReader.diagnostics()/board() read card stats.
STAT_ROWS = ((0, .80), (1, .35))


class RoutedModel:
    """Wraps RapidOCR; recognizer-only calls may use a different recognizer."""

    def __init__(self, model):
        self.model = model
        self.base = model.text_rec
        self.alt = None
        self.mode = "baseline"
        self.timing = {}

    def __getattr__(self, name):
        return getattr(self.model, name)

    def __call__(self, img, *args, use_det=None, **kwargs):
        if use_det is not False:
            return self.model(img, *args, use_det=use_det, **kwargs)
        if self.alt is not None:
            self.model.text_rec = self.alt
        start = time.perf_counter()
        try:
            return self.model(img, *args, use_det=use_det, **kwargs)
        finally:
            self.model.text_rec = self.base
            calls, seconds = self.timing.get(self.mode, (0, 0.0))
            self.timing[self.mode] = (calls + 1, seconds + time.perf_counter() - start)


def recognizer_with_width(base, width):
    rec = copy.copy(base)
    shape = list(base.rec_image_shape)
    rec.rec_image_shape = [shape[0], shape[1], width]
    return rec


def manifest_crops():
    """Crops for frames that replay manifests store as full screenshots."""
    crops = {}
    fixtures = ROOT / "tests" / "fixtures"
    for manifest in fixtures.rglob("*.json") if fixtures.exists() else ():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        frames = data.get("frames") if isinstance(data, dict) else None
        if not isinstance(frames, list):
            continue
        for frame in frames:
            if not isinstance(frame, dict) or not frame.get("crop"):
                continue
            for key in ("path", "fallback_path"):
                if isinstance(frame.get(key), str):
                    crops[(ROOT / frame[key]).resolve()] = tuple(frame["crop"])
    return crops


def frames(directories):
    for directory in directories:
        path = Path(directory)
        if not path.is_absolute():
            path = ROOT / path
        if not path.exists():
            print(f"Missing frame directory: {path}", file=sys.stderr)
            continue
        yield from sorted(p for p in path.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES)


def read_boxes(ocr, image):
    values = {}
    for side, stat_y in STAT_ROWS:
        for slot, x in enumerate(CanvasReader.CENTERS):
            for stat, damage in (("power", False), ("damage", True)):
                box = CanvasReader.stat_box(x, stat_y, damage)
                try:
                    values[f"{side}:{slot}.{stat}"] = ocr.number(image, box)
                except Exception as error:  # an exception is a result to compare too
                    values[f"{side}:{slot}.{stat}"] = f"<{type(error).__name__}: {error}>"
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("directories", nargs="*", default=["local/advisor-frames", "tests/fixtures/frames"])
    parser.add_argument("--widths", nargs="+", type=int, default=[320, 160, 96])
    parser.add_argument("--output", default="local/rec-width-report.json")
    args = parser.parse_args()

    from PIL import Image

    ocr = LocalOCR()
    routed = RoutedModel(ocr.model)
    ocr.model = routed
    print(f"Stock recognizer shape: {list(routed.base.rec_image_shape)}", flush=True)
    candidates = {w: recognizer_with_width(routed.base, w) for w in args.widths}
    crops = manifest_crops()

    diffs = {w: [] for w in args.widths}
    compared = 0
    nonempty = 0
    frame_count = 0
    skipped = []
    for path in frames(args.directories):
        try:
            image = Image.open(path).convert("RGB")
        except OSError as error:
            skipped.append(f"{path}: {error}")
            continue
        crop = crops.get(path.resolve())
        if crop:
            image = image.crop(crop)
        if not 1.7 <= image.width / image.height <= 1.85:
            skipped.append(f"{path}: aspect {image.width}x{image.height} is not a canvas capture")
            continue
        if image.size != CANONICAL:
            image = image.resize(CANONICAL)
        frame_count += 1
        routed.alt, routed.mode = None, "baseline"
        baseline = read_boxes(ocr, image)
        compared += len(baseline)
        nonempty += sum(isinstance(v, str) and v.isdigit() for v in baseline.values())
        for width, rec in candidates.items():
            routed.alt, routed.mode = rec, width
            values = read_boxes(ocr, image)
            for key, expected in baseline.items():
                if values[key] != expected:
                    diffs[width].append({"frame": str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path),
                                         "box": key, "baseline": expected, "candidate": values[key]})
        print(f"{path.name}: {sum(isinstance(v,str) and v.isdigit() for v in baseline.values())}/{len(baseline)} boxes read; "
              + ", ".join(f"W={w} diffs so far {len(diffs[w])}" for w in args.widths), flush=True)

    def timing(mode):
        calls, seconds = routed.timing.get(mode, (0, 0.0))
        return {"calls": calls, "seconds": round(seconds, 3), "ms_per_call": round(1000 * seconds / calls, 2) if calls else None}

    adopt = [w for w in args.widths if w < 320 and not diffs[w]]
    control_ok = 320 not in diffs or not diffs[320]
    report = {
        "frames": frame_count, "boxes_compared": compared, "baseline_digit_reads": nonempty,
        "skipped": skipped,
        "baseline_recognizer_only": timing("baseline"),
        "widths": {str(w): {"differing_values": len(diffs[w]), "diffs": diffs[w], "recognizer_only": timing(w)} for w in args.widths},
        "control_320_matches_baseline": control_ok,
        "narrowest_width_with_zero_diffs": min(adopt) if adopt and control_ok and nonempty else None,
    }
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"\nFrames: {frame_count}  boxes: {compared}  baseline digit reads: {nonempty}  skipped: {len(skipped)}")
    print(f"Baseline recognizer-only: {report['baseline_recognizer_only']}")
    for w in args.widths:
        print(f"W={w}: {len(diffs[w])} differing final values; recognizer-only {timing(w)}")
        for d in diffs[w][:10]:
            print(f"    {d['frame']} {d['box']}: {d['baseline']!r} -> {d['candidate']!r}")
    if not control_ok:
        print("CONTROL FAILED: W=320 through the swapped recognizer differs from baseline; the harness is wrong.")
    elif not nonempty:
        print("No digits were read at baseline; nothing was validated.")
    print(f"Narrowest width with zero differing values: {report['narrowest_width_with_zero_diffs']}")
    print(f"Report: {output}")


if __name__ == "__main__":
    main()
