#!/usr/bin/env python3
"""Reject App Store screenshots that are blank, or that App Store Connect would refuse.

Checks:
  * blank screen: a raw capture that is one flat color (launch screen, crash, empty
    window) is rejected by is_blank_screen(); frame_asc_screenshots.py runs it on
    every raw capture.
  * blank map: see below.
  * --asc: every PNG must be RGB without alpha, at an App Store Connect display size,
    and at most 10 per folder.

Blank map: 
A map slide that rendered before MapKit tiles loaded is a flat, nearly
single-color area with a few pins. This checker crops the "map area",
quantizes it to a coarse palette and fails when one color dominates or the
luminance barely varies.

Usage:
  check_screenshot_quality.py --asc DIR_OR_FILE...
  check_screenshot_quality.py --screen FILE...
  check_screenshot_quality.py [--slide map] [--preset auto|raw-ios|raw-macos|
      framed-ios|framed-macos] [--region x0,y0,x1,y1] FILE...
  check_screenshot_quality.py --stable PREV CUR [--preset ...]
      exit 0 only if CUR is non-blank and nearly identical to PREV.

Exit codes: 0 ok, 1 check failed, 2 usage/IO error.
Requires Pillow (see ensure_pillow_python in app_store_screenshots.sh).

Not implemented: "window looks active" (traffic-light color) detection. The
framed macOS image alone cannot distinguish an inactive window reliably, so
that check is skipped; the blank-map check already fails the known bad image.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

# Fractions (x0, y0, x1, y1) of the image that hold the map. Framed presets
# exclude the headline, device bezel, sidebar and overlaid chips; raw presets
# exclude status bar / toolbars / tab bar.
PRESETS: dict[str, tuple[float, float, float, float]] = {
    "framed-macos": (0.33, 0.37, 0.83, 0.92),
    "framed-ios": (0.14, 0.38, 0.86, 0.86),
    "raw-macos": (0.33, 0.25, 0.97, 0.92),
    "raw-ios": (0.02, 0.38, 0.98, 0.86),
}
# Raw capture minus the status bar and home indicator.
SCREEN_REGION = (0.0, 0.06, 1.0, 0.94)
SCREEN_MAX_DOMINANT = 0.985
SCREEN_MIN_STD = 1.5
MAX_PER_FOLDER = 10
# Accepted App Store Connect screenshot sizes (portrait; landscape is the swap).
ASC_SIZES: dict[str, set[tuple[int, int]]] = {
    "iPhone 6.9/6.7": {(1320, 2868), (1290, 2796), (1260, 2736)},
    "iPhone 6.5": {(1284, 2778), (1242, 2688)},
    "iPhone 6.3/6.1": {(1206, 2622), (1179, 2556)},
    "iPhone 5.5": {(1242, 2208)},
    "iPad 13": {(2064, 2752), (2048, 2732)},
    "iPad 11": {(1668, 2420), (1668, 2388), (1640, 2360), (1488, 2266)},
    "Mac": {(800, 1280), (900, 1440), (1600, 2560), (1800, 2880)},
    "Apple TV": {(1080, 1920), (2160, 3840)},
    "Apple Watch": {(422, 514), (410, 502), (416, 496), (396, 484), (368, 448), (312, 390)},
}

# Per-slide region tables; only 'map' is checked today.
SLIDE_PRESETS = {"map": PRESETS}

QUANT_STEP = 16  # 16 levels per channel
MAX_DOMINANT_FRACTION = 0.85  # fail above this share of one quantized color
MIN_LUMA_STDDEV = 4.0  # fail below this (0-255 scale)
STABLE_MAX_MEAN_DIFF = 3.0  # mean abs luma diff (0-255) between captures
SAMPLE_SIZE = 256  # longest side after downscale


def auto_preset(size: tuple[int, int]) -> str:
    # The only framed macOS output is 2880x1800; anything else is treated as
    # a raw iOS capture unless a preset is passed explicitly.
    return "framed-macos" if size == (2880, 1800) else "raw-ios"


def _crop(img, region):
    w, h = img.size
    box = (int(region[0] * w), int(region[1] * h), int(region[2] * w), int(region[3] * h))
    crop = img.convert("RGB").crop(box)
    crop.thumbnail((SAMPLE_SIZE, SAMPLE_SIZE))
    return crop


def measure_map_area(img, region):
    """Return (dominant_fraction, luma_stddev, distinct_colors) for the region."""
    px = list(_crop(img, region).getdata())
    n = len(px)
    counts = Counter((r // QUANT_STEP, g // QUANT_STEP, b // QUANT_STEP) for r, g, b in px)
    dominant = counts.most_common(1)[0][1] / n
    lum = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in px]
    mean = sum(lum) / n
    std = (sum((v - mean) ** 2 for v in lum) / n) ** 0.5
    return dominant, std, len(counts)


def is_blank_map(
    img,
    region,
    max_dominant=MAX_DOMINANT_FRACTION,
    min_std=MIN_LUMA_STDDEV,
):
    """Return (blank, reason, metrics)."""
    dominant, std, colors = measure_map_area(img, region)
    metrics = {"dominant": dominant, "luma_std": std, "colors": colors}
    if dominant > max_dominant:
        return True, f"one color covers {dominant:.1%} of the area (max {max_dominant:.0%})", metrics
    if std < min_std:
        return True, f"luminance stddev {std:.2f} below {min_std}", metrics
    return False, "ok", metrics


def is_blank_screen(img, region=SCREEN_REGION, max_dominant=SCREEN_MAX_DOMINANT, min_std=SCREEN_MIN_STD):
    """Return (blank, reason, metrics) for a whole raw capture."""
    return is_blank_map(img, region, max_dominant, min_std)


def asc_display(size: tuple[int, int]) -> str | None:
    """Name the App Store Connect display a size belongs to, or None."""
    portrait = (min(size), max(size))
    for name, sizes in ASC_SIZES.items():
        if portrait in sizes:
            return name
    return None


def check_asc(paths: list[Path]) -> bool:
    files: list[Path] = []
    for path in paths:
        files.extend(sorted(path.rglob("*.png")) if path.is_dir() else [path])
    if not files:
        print("FAIL: no PNG files found")
        return False
    ok = True
    per_folder: Counter = Counter(f.parent for f in files)
    for folder, count in sorted(per_folder.items()):
        if count > MAX_PER_FOLDER:
            print(f"FAIL {folder}: {count} PNGs, App Store Connect takes {MAX_PER_FOLDER}")
            ok = False
    for f in files:
        with Image.open(f) as img:
            problems = []
            if img.format != "PNG":
                problems.append(f"format {img.format}")
            if img.mode != "RGB":
                problems.append(f"mode {img.mode} (needs RGB, no alpha)")
            display = asc_display(img.size)
            if display is None:
                problems.append(f"size {img.size[0]}x{img.size[1]} is not an App Store Connect size")
            if problems:
                print(f"FAIL {f}: {'; '.join(problems)}")
                ok = False
            else:
                print(f"OK   {f}: {img.size[0]}x{img.size[1]} RGB ({display})")
    print(f"{'PASS' if ok else 'FAIL'}: {len(files)} PNG(s) in {len(per_folder)} folder(s)")
    return ok


def check_screen(path: Path) -> bool:
    with Image.open(path) as img:
        blank, reason, m = is_blank_screen(img)
    summary = f"dominant={m['dominant']:.3f} luma_std={m['luma_std']:.2f} colors={m['colors']}"
    print(f"{'FAIL' if blank else 'OK  '} {path}: {reason if blank else 'not blank'} ({summary})")
    return not blank


def mean_luma_diff(a, b, region):
    ca, cb = _crop(a, region), _crop(b, region)
    if ca.size != cb.size:
        return float("inf")
    la, lb = ca.convert("L"), cb.convert("L")
    pa, pb = list(la.getdata()), list(lb.getdata())
    return sum(abs(x - y) for x, y in zip(pa, pb)) / len(pa)


def resolve_region(args, size):
    if args.region:
        parts = [float(p) for p in args.region.split(",")]
        if len(parts) != 4:
            raise ValueError("--region needs x0,y0,x1,y1 fractions")
        return tuple(parts)
    table = SLIDE_PRESETS.get(args.slide)
    if table is None:
        return None
    name = auto_preset(size) if args.preset == "auto" else args.preset
    return table[name]


def check_file(path: Path, args) -> bool:
    img = Image.open(path)
    region = resolve_region(args, img.size)
    if region is None:
        print(f"SKIP {path}: no checks defined for slide '{args.slide}'")
        return True
    blank, reason, m = is_blank_map(img, region, args.max_dominant, args.min_std)
    summary = f"dominant={m['dominant']:.3f} luma_std={m['luma_std']:.2f} colors={m['colors']}"
    if blank:
        print(f"FAIL {path} [{args.slide}]: blank map: {reason} ({summary})", file=sys.stderr)
        return False
    print(f"OK   {path} [{args.slide}] {summary}")
    return True


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", type=Path)
    p.add_argument("--slide", default="map")
    p.add_argument("--preset", default="auto", choices=["auto", *PRESETS])
    p.add_argument("--region", help="x0,y0,x1,y1 fractions; overrides --preset")
    p.add_argument("--max-dominant", type=float, default=MAX_DOMINANT_FRACTION)
    p.add_argument("--min-std", type=float, default=MIN_LUMA_STDDEV)
    p.add_argument("--asc", action="store_true", help="check App Store Connect size/RGB/count rules")
    p.add_argument("--screen", action="store_true", help="check raw captures are not a blank screen")
    p.add_argument("--stable", nargs=2, type=Path, metavar=("PREV", "CUR"))
    p.add_argument("--max-diff", type=float, default=STABLE_MAX_MEAN_DIFF)
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if Image is None:
        print("Pillow (PIL) is required for check_screenshot_quality.py", file=sys.stderr)
        return 2
    try:
        if args.stable:
            prev, cur = args.stable
            cur_img = Image.open(cur)
            region = resolve_region(args, cur_img.size)
            if region is None:
                return 0
            blank, reason, _ = is_blank_map(cur_img, region, args.max_dominant, args.min_std)
            if blank:
                print(f"blank: {reason}", file=sys.stderr)
                return 1
            diff = mean_luma_diff(Image.open(prev), cur_img, region)
            if diff > args.max_diff:
                print(f"still changing: mean luma diff {diff:.2f} > {args.max_diff}", file=sys.stderr)
                return 1
            return 0
        if not args.files:
            print("no files given", file=sys.stderr)
            return 2
        if args.asc:
            return 0 if check_asc(args.files) else 1
        if args.screen:
            results = [check_screen(f) for f in args.files]
        else:
            results = [check_file(f, args) for f in args.files]
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
