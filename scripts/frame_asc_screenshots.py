#!/usr/bin/env python3
"""Frame raw simulator captures into App Store Connect screenshots.

Shared copy of Cirque's apps/apple/scripts/frame_asc_screenshots.py. Each app keeps a
declarative ``screenshots.json`` (captions, accent colors, backdrop gradient, targets) and
this script composites ``<raw_dir>/<target>/<filename>`` into backdrop + device bezel +
caption at the exact display size of each target (RGB PNG, no alpha).

Paths: ``--input-dir``/``--output-dir`` win; otherwise the spec's ``raw_dir``/``output_dir``
(relative to the spec file); otherwise ``~/.cache/asc-screenshots/<app>/{raw,framed}``.
Targets may list the ``slides`` they carry. A slide missing its own target's capture is an
error. Every raw capture must pass the blank-screen check; slides with ``"quality": "map"``
(or id ``map``) must also pass the blank-map check (check_screenshot_quality.py).
Supports ``--self-test`` both with Pillow installed and in pure-stdlib fallback mode.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
CACHE_ROOT = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "asc-screenshots"
DEFAULT_SPEC_PATH = Path("screenshots.json")


def app_slug(spec: dict[str, Any]) -> str:
    name = str(spec.get("app", {}).get("name", "app"))
    return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "app"


def resolve_dir(cli: Path | None, spec: dict[str, Any], spec_path: Path, key: str, leaf: str) -> Path:
    """CLI path, else the spec's path relative to the spec file, else the cache default."""
    if cli is not None:
        return cli
    if spec.get(key):
        return (spec_path.resolve().parent / str(spec[key])).resolve()
    return CACHE_ROOT / app_slug(spec) / leaf

BOLD_FONT_CANDIDATES = [
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/SFNSDisplay.ttf",
    "/Library/Fonts/SF-Pro-Display-Bold.otf",
    "/Library/Fonts/SF-Pro-Display-Semibold.otf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

REGULAR_FONT_CANDIDATES = [
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/SFNSText.ttf",
    "/Library/Fonts/SF-Pro-Display-Medium.otf",
    "/Library/Fonts/SF-Pro-Text-Regular.otf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Parse a #RRGGBB hex string into an (R, G, B) tuple."""
    cleaned = value.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected 6-digit hex color, got: {value!r}")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def interpolate_rgb(
    c1: tuple[int, int, int], c2: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    """Linearly interpolate between two RGB colors for t in [0, 1]."""
    clamped = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * clamped)),
        int(round(c1[1] + (c2[1] - c1[1]) * clamped)),
        int(round(c1[2] + (c2[2] - c1[2]) * clamped)),
    )


def sample_gradient(stops: list[tuple[int, int, int]], t: float) -> tuple[int, int, int]:
    """Sample a multi-stop color gradient at normalized position t in [0, 1]."""
    if len(stops) == 1:
        return stops[0]
    scaled = max(0.0, min(1.0, t)) * (len(stops) - 1)
    idx = min(int(scaled), len(stops) - 2)
    local_t = scaled - idx
    return interpolate_rgb(stops[idx], stops[idx + 1], local_t)


def load_spec(spec_path: Path) -> dict[str, Any]:
    """Load and lightly validate the declarative screenshots.json spec."""
    with spec_path.open("r", encoding="utf-8") as fh:
        spec = json.load(fh)
    if "targets" not in spec or "slides" not in spec:
        raise ValueError(f"Spec {spec_path} must contain 'targets' and 'slides'")
    return spec


def verify_png_dimensions(
    png_path: Path, expected_width: int, expected_height: int
) -> tuple[int, int, int]:
    """Read PNG IHDR metadata and assert exact expected dimensions."""
    data = png_path.read_bytes()
    if len(data) < 29 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError(f"{png_path} is not a valid PNG file")
    chunk_len, chunk_type = struct.unpack(">I4s", data[8:16])
    if chunk_type != b"IHDR" or chunk_len != 13:
        raise AssertionError(f"{png_path} missing valid IHDR chunk")
    width, height, _bit_depth, color_type, _comp, _filt, _interlace = struct.unpack(
        ">IIBBBBB", data[16:29]
    )
    if (width, height) != (expected_width, expected_height):
        raise AssertionError(
            f"{png_path} has dimensions {width}x{height}, expected {expected_width}x{expected_height}"
        )
    return width, height, color_type


def load_font(candidates: list[str], size: int) -> Any:
    """Load the first available TrueType/OpenType font, falling back gracefully."""
    for path in candidates:
        font_path = Path(path)
        if not font_path.is_file():
            continue
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def wrap_text(
    draw: Any, text: str, font: Any, max_width: int
) -> list[str]:
    """Word-wrap text so every line fits within max_width pixels."""
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def measure_line_height(draw: Any, font: Any, sample: str = "Ag") -> int:
    """Measure pixel height for a single line of text."""
    bbox = draw.textbbox((0, 0), sample, font=font)
    return max(1, bbox[3] - bbox[1])


def create_alpine_backdrop(
    width: int,
    height: int,
    gradient_stops: list[tuple[int, int, int]],
    accent_rgb: tuple[int, int, int],
) -> Image.Image:
    """Create the alpine vertical gradient background with subtle accent radial glow."""
    strip = Image.new("RGB", (1, height))
    strip_pixels = [
        sample_gradient(gradient_stops, y / max(1, height - 1))
        for y in range(height)
    ]
    strip.putdata(strip_pixels)
    canvas = strip.resize((width, height), Image.Resampling.BILINEAR).convert("RGBA")

    glow_size = 256
    glow_patch = Image.new("RGBA", (glow_size, glow_size))
    r_acc, g_acc, b_acc = accent_rgb
    half = (glow_size - 1) / 2.0
    glow_data: list[tuple[int, int, int, int]] = []
    for py in range(glow_size):
        dy = (py - half) / half
        for px in range(glow_size):
            dx = (px - half) / half
            dist_sq = dx * dx + dy * dy
            if dist_sq >= 1.0:
                alpha = 0
            else:
                falloff = (1.0 - dist_sq) ** 2
                alpha = int(78 * falloff)
            glow_data.append((r_acc, g_acc, b_acc, alpha))
    glow_patch.putdata(glow_data)

    primary_w = int(width * 1.35)
    primary_h = int(min(width, height) * 1.25)
    primary_glow = glow_patch.resize(
        (primary_w, primary_h), Image.Resampling.BILINEAR
    )
    glow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow_layer.paste(
        primary_glow,
        ((width - primary_w) // 2, int(height * 0.42) - primary_h // 2),
    )

    top_w = int(width * 0.9)
    top_h = int(min(width, height) * 0.65)
    top_glow = glow_patch.resize((top_w, top_h), Image.Resampling.BILINEAR)
    top_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    top_layer.paste(top_glow, (int(width * 0.55) - top_w // 2, -top_h // 3))

    canvas = Image.alpha_composite(canvas, glow_layer)
    canvas = Image.alpha_composite(canvas, top_layer)
    return canvas


def create_rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Create a 2x-supersampled anti-aliased rounded-rectangle mask."""
    w, h = size
    scale = 2
    hi = Image.new("L", (w * scale, h * scale), 0)
    hi_draw = ImageDraw.Draw(hi)
    hi_draw.rounded_rectangle(
        (0, 0, w * scale - 1, h * scale - 1),
        radius=radius * scale,
        fill=255,
    )
    return hi.resize((w, h), Image.Resampling.LANCZOS)


def compute_layout_metrics(
    width: int, height: int, device_family: str
) -> dict[str, int]:
    """Compute responsive typography and margin metrics for portrait or landscape targets."""
    if device_family == "mac" or width > height:
        return {
            "headline_size": max(24, int(height * 0.056)),
            "subtitle_size": max(14, int(height * 0.026)),
            "top_margin": int(height * 0.052),
            "line_gap": max(6, int(height * 0.011)),
            "title_sub_gap": max(10, int(height * 0.016)),
            "text_device_gap": int(height * 0.036),
            "bottom_margin": int(height * 0.052),
            "max_text_w": int(width * 0.80),
            "max_device_w": int(width * 0.82),
        }
    if device_family == "ipad":
        return {
            "headline_size": max(28, int(width * 0.052)),
            "subtitle_size": max(16, int(width * 0.025)),
            "top_margin": int(height * 0.050),
            "line_gap": max(8, int(height * 0.008)),
            "title_sub_gap": max(12, int(height * 0.013)),
            "text_device_gap": int(height * 0.034),
            "bottom_margin": int(height * 0.045),
            "max_text_w": int(width * 0.84),
            "max_device_w": int(width * 0.82),
        }
    return {
        "headline_size": max(28, int(width * 0.068)),
        "subtitle_size": max(16, int(width * 0.032)),
        "top_margin": int(height * 0.056),
        "line_gap": max(8, int(height * 0.008)),
        "title_sub_gap": max(16, int(height * 0.015)),
        "text_device_gap": int(height * 0.036),
        "bottom_margin": int(height * 0.044),
        "max_text_w": int(width * 0.86),
        "max_device_w": int(width * 0.84),
    }


def render_framed_screenshot(
    raw_path: Path,
    output_path: Path,
    slide: dict[str, Any],
    target: dict[str, Any],
    gradient_hexes: list[str],
) -> None:
    """Composite a single raw screenshot into an App Store Connect promotional frame."""
    width = int(target["width"])
    height = int(target["height"])
    corner_radius = int(target.get("corner_radius", 72))
    bezel_width = int(target.get("bezel_width", 14))
    device_family = str(target.get("device_family", "iphone"))

    gradient_stops = [parse_hex_color(h) for h in gradient_hexes]
    accent_rgb = parse_hex_color(slide["accent"])

    canvas = create_alpine_backdrop(width, height, gradient_stops, accent_rgb)
    draw = ImageDraw.Draw(canvas)
    metrics = compute_layout_metrics(width, height, device_family)

    headline_font = load_font(BOLD_FONT_CANDIDATES, metrics["headline_size"])
    subtitle_font = load_font(REGULAR_FONT_CANDIDATES, metrics["subtitle_size"])

    headline_lines = wrap_text(draw, slide["title"], headline_font, metrics["max_text_w"])
    subtitle_lines = wrap_text(
        draw, slide["subtitle"], subtitle_font, metrics["max_text_w"]
    )

    h_line_h = measure_line_height(draw, headline_font)
    s_line_h = measure_line_height(draw, subtitle_font)

    cursor_y = metrics["top_margin"]
    for idx, line in enumerate(headline_lines):
        bbox = draw.textbbox((0, 0), line, font=headline_font)
        line_w = bbox[2] - bbox[0]
        draw.text(
            ((width - line_w) // 2, cursor_y),
            line,
            font=headline_font,
            fill=(248, 250, 252, 255),
        )
        cursor_y += h_line_h + (metrics["line_gap"] if idx < len(headline_lines) - 1 else 0)

    if subtitle_lines:
        cursor_y += metrics["title_sub_gap"]
        for idx, line in enumerate(subtitle_lines):
            bbox = draw.textbbox((0, 0), line, font=subtitle_font)
            line_w = bbox[2] - bbox[0]
            draw.text(
                ((width - line_w) // 2, cursor_y),
                line,
                font=subtitle_font,
                fill=(203, 213, 225, 232),
            )
            cursor_y += s_line_h + (
                metrics["line_gap"] if idx < len(subtitle_lines) - 1 else 0
            )

    device_top_min = cursor_y + metrics["text_device_gap"]
    avail_h = max(120, height - device_top_min - metrics["bottom_margin"])
    avail_w = metrics["max_device_w"]

    inner_max_w = max(64, avail_w - 2 * bezel_width)
    inner_max_h = max(64, avail_h - 2 * bezel_width)

    with Image.open(raw_path) as raw_img:
        raw_rgba = raw_img.convert("RGBA")
        raw_w, raw_h = raw_rgba.size
        scale = min(inner_max_w / raw_w, inner_max_h / raw_h)
        screen_w = max(32, int(round(raw_w * scale)))
        screen_h = max(32, int(round(raw_h * scale)))
        resized_screen = raw_rgba.resize(
            (screen_w, screen_h), Image.Resampling.LANCZOS
        )

    effective_radius = min(corner_radius, screen_w // 4, screen_h // 4)
    outer_w = screen_w + 2 * bezel_width
    outer_h = screen_h + 2 * bezel_width
    outer_radius = effective_radius + bezel_width

    device_x = (width - outer_w) // 2
    device_y = device_top_min + max(0, (avail_h - outer_h) // 2)

    shadow_blur = max(12, int(min(width, height) * 0.026))
    shadow_offset_y = max(8, int(height * 0.012))
    shadow_pad = shadow_blur * 3
    shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    shadow_draw.rounded_rectangle(
        (
            device_x,
            device_y + shadow_offset_y,
            device_x + outer_w - 1,
            device_y + shadow_offset_y + outer_h - 1,
        ),
        radius=outer_radius,
        fill=(2, 6, 23, 155),
    )
    # Crop-blur only the shadow region for speed on 2880x1800 / 1320x2868 canvases.
    crop_box = (
        max(0, device_x - shadow_pad),
        max(0, device_y + shadow_offset_y - shadow_pad),
        min(width, device_x + outer_w + shadow_pad),
        min(height, device_y + shadow_offset_y + outer_h + shadow_pad),
    )
    blurred_crop = shadow_layer.crop(crop_box).filter(
        ImageFilter.GaussianBlur(radius=shadow_blur)
    )
    shadow_layer.paste(blurred_crop, (crop_box[0], crop_box[1]))
    canvas = Image.alpha_composite(canvas, shadow_layer)

    bezel_layer = Image.new("RGBA", (outer_w, outer_h), (0, 0, 0, 0))
    bezel_draw = ImageDraw.Draw(bezel_layer)
    bezel_draw.rounded_rectangle(
        (0, 0, outer_w - 1, outer_h - 1),
        radius=outer_radius,
        fill=(11, 18, 32, 248),
    )

    screen_mask = create_rounded_mask((screen_w, screen_h), effective_radius)
    clipped_screen = Image.new("RGBA", (screen_w, screen_h), (0, 0, 0, 0))
    clipped_screen.paste(resized_screen, (0, 0), screen_mask)
    bezel_layer.alpha_composite(clipped_screen, (bezel_width, bezel_width))

    rim_width = max(1, min(2, width // 1200))
    bezel_draw.rounded_rectangle(
        (0, 0, outer_w - 1, outer_h - 1),
        radius=outer_radius,
        outline=(226, 240, 255, 92),
        width=rim_width,
    )
    bezel_draw.rounded_rectangle(
        (
            bezel_width,
            bezel_width,
            bezel_width + screen_w - 1,
            bezel_width + screen_h - 1,
        ),
        radius=effective_radius,
        outline=(255, 255, 255, 38),
        width=1,
    )

    canvas.alpha_composite(bezel_layer, (device_x, device_y))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # App Store Connect rejects PNGs carrying an alpha channel; flatten to RGB.
    canvas.convert("RGB").save(output_path, format="PNG", optimize=True)


def slides_for_target(
    slides: list[dict[str, Any]], target: dict[str, Any]
) -> list[dict[str, Any]]:
    """Slides a target carries; every slide unless the target lists its own ids."""
    wanted = target.get("slides")
    if wanted is None:
        return slides
    return [slide for slide in slides if slide["id"] in wanted]


def resolve_raw_screenshot(
    input_dir: Path, target_key: str, slide: dict[str, Any]
) -> Path | None:
    """Find the best matching raw screenshot PNG for a target and slide."""
    slide_id = str(slide["id"])
    filename = str(slide.get("filename", f"{slide_id}.png"))
    candidates = [
        input_dir / target_key / filename,
        input_dir / target_key / f"{slide_id}.png",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def write_synthetic_raw_png_pillow(path: Path, width: int, height: int, accent_hex: str) -> None:
    """Create a realistic synthetic UI screenshot PNG using Pillow for self-testing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    accent = parse_hex_color(accent_hex)
    img = create_alpine_backdrop(
        width,
        height,
        [parse_hex_color("#0A1320"), parse_hex_color("#102A43"), parse_hex_color("#184E68")],
        accent,
    )
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    pad = max(24, width // 16)
    card_h = max(120, height // 5)
    draw.rounded_rectangle(
        (pad, pad * 2, width - pad, pad * 2 + card_h),
        radius=36,
        fill=(255, 255, 255, 34),
        outline=(255, 255, 255, 85),
        width=2,
    )
    draw.rounded_rectangle(
        (pad, pad * 3 + card_h, width - pad, height - pad * 2),
        radius=36,
        fill=(15, 23, 42, 165),
        outline=(accent[0], accent[1], accent[2], 140),
        width=2,
    )
    img = Image.alpha_composite(img, overlay)
    img.convert("RGB").save(path, format="PNG")


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Encode a single PNG chunk with CRC32."""
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def write_synthetic_framed_png_stdlib(
    path: Path,
    width: int,
    height: int,
    gradient_hexes: list[str],
    accent_hex: str,
) -> None:
    """Generate a valid RGB PNG frame at exact dimensions without third-party dependencies.

    Uses scanline byte construction (no per-pixel Python loop) so 2880x1800 renders quickly
    in environments where Pillow is not yet installed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    stops = [parse_hex_color(h) for h in gradient_hexes]
    accent = parse_hex_color(accent_hex)

    box_w = int(width * 0.72)
    box_h = int(height * 0.66)
    box_left = (width - box_w) // 2
    box_right = box_left + box_w
    box_top = int(height * 0.24)
    box_bottom = box_top + box_h
    bezel_px = 6
    rim_rgb = bytes(interpolate_rgb(accent, (255, 255, 255), 0.45))
    bezel_rgb = bytes((11, 18, 32))
    screen_rgb = bytes((18, 42, 68))

    rows: list[bytes] = []
    for y in range(height):
        bg = sample_gradient(stops, y / max(1, height - 1))
        bg_px = bytes(bg)
        if y < box_top or y >= box_bottom:
            rows.append(b"\x00" + bg_px * width)
            continue

        left_bg = bg_px * box_left
        right_bg = bg_px * (width - box_right)
        if y == box_top or y == box_bottom - 1:
            mid = rim_rgb * box_w
        elif y < box_top + bezel_px or y >= box_bottom - bezel_px:
            mid = rim_rgb + bezel_rgb * (box_w - 2) + rim_rgb
        else:
            inner_w = box_w - 2 * bezel_px
            mid = (
                rim_rgb
                + bezel_rgb * (bezel_px - 1)
                + screen_rgb * inner_w
                + bezel_rgb * (bezel_px - 1)
                + rim_rgb
            )
        rows.append(b"\x00" + left_bg + mid + right_bg)

    raw_bytes = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_bytes, level=1)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(png_bytes)


def run_self_test(spec: dict[str, Any], self_test_dir: Path, selected_targets: list[str]) -> int:
    """Generate synthetic framed screenshots and assert exact ASC output dimensions."""
    gradient_hexes = spec.get("background", {}).get(
        "gradient", ["#0B1524", "#0E2A47", "#164E63"]
    )
    slide = spec["slides"][0]
    mode = "Pillow" if HAS_PILLOW else "stdlib-fallback"
    print(f"[self-test] Running in {mode} mode under {self_test_dir}")

    for target_key in selected_targets:
        target = spec["targets"][target_key]
        expected_w = int(target["width"])
        expected_h = int(target["height"])
        out_path = self_test_dir / "framed" / target_key / slide["filename"]

        if HAS_PILLOW:
            raw_w, raw_h = (
                (1440, 900) if expected_w > expected_h else (660, 1434)
            )
            raw_path = self_test_dir / "raw" / target_key / slide["filename"]
            write_synthetic_raw_png_pillow(raw_path, raw_w, raw_h, slide["accent"])
            render_framed_screenshot(raw_path, out_path, slide, target, gradient_hexes)
        else:
            write_synthetic_framed_png_stdlib(
                out_path, expected_w, expected_h, gradient_hexes, slide["accent"]
            )

        w, h, color_type = verify_png_dimensions(out_path, expected_w, expected_h)
        if color_type != 2:
            raise AssertionError(
                f"{out_path} expected RGB color_type=2 (no alpha), got {color_type}"
            )
        print(f"[self-test] OK {target_key}: {w}x{h} RGB PNG -> {out_path}")

    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Frame raw simulator screenshots for App Store Connect."
    )
    parser.add_argument(
        "--spec",
        type=Path,
        default=DEFAULT_SPEC_PATH,
        help="Path to screenshots.json spec",
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=None,
        help="Directory containing <target>/<filename> raw PNGs (default: spec raw_dir)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory for framed ASC PNGs (default: spec output_dir)",
    )
    parser.add_argument(
        "--targets",
        default="all",
        help="Comma-separated target keys from screenshots.json, or 'all'",
    )
    parser.add_argument(
        "--slides",
        default="all",
        help="Comma-separated slide ids from screenshots.json, or 'all'",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Generate synthetic frame(s) and verify exact target dimensions",
    )
    parser.add_argument(
        "--self-test-dir",
        type=Path,
        default=None,
        help="Workspace for --self-test artifacts (default: ~/.cache/asc-screenshots/<app>/self-test)",
    )
    parser.add_argument(
        "--readme-dir",
        type=Path,
        help="Also write half-size copies of the framed iPhone slides here as ios-<filename>",
    )
    parser.add_argument(
        "--skip-quality-check",
        action="store_true",
        help="Do not reject blank screen/map captures (check_screenshot_quality.py)",
    )
    return parser.parse_args(argv)


def screen_quality_failure(png_path: Path) -> str | None:
    """Return a failure message when a raw capture is a flat, empty screen."""
    import check_screenshot_quality as quality

    with Image.open(png_path) as img:
        blank, reason, metrics = quality.is_blank_screen(img)
    if blank:
        return (
            f"blank screen in {png_path}: {reason} "
            f"(dominant={metrics['dominant']:.3f}, luma_std={metrics['luma_std']:.2f})"
        )
    return None


def map_quality_failure(png_path: Path, preset: str) -> str | None:
    """Return a failure message when a map screenshot has no map content."""
    import check_screenshot_quality as quality

    with Image.open(png_path) as img:
        blank, reason, metrics = quality.is_blank_map(img, quality.PRESETS[preset])
    if blank:
        return (
            f"blank map in {png_path}: {reason} "
            f"(dominant={metrics['dominant']:.3f}, luma_std={metrics['luma_std']:.2f})"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    spec = load_spec(args.spec)
    args.input_dir = resolve_dir(args.input_dir, spec, args.spec, "raw_dir", "raw")
    args.output_dir = resolve_dir(args.output_dir, spec, args.spec, "output_dir", "framed")
    if args.self_test_dir is None:
        args.self_test_dir = CACHE_ROOT / app_slug(spec) / "self-test"

    available_targets = list(spec["targets"].keys())
    if args.targets.strip().lower() == "all":
        selected_targets = available_targets
    else:
        selected_targets = [t.strip() for t in args.targets.split(",") if t.strip()]
        unknown = [t for t in selected_targets if t not in spec["targets"]]
        if unknown:
            print(f"Unknown target(s): {', '.join(unknown)}", file=sys.stderr)
            return 2

    if args.self_test:
        return run_self_test(spec, args.self_test_dir, selected_targets)

    if not HAS_PILLOW:
        print(
            "Pillow (PIL) is required for framing screenshots. "
            "Install it in a venv (python3 -m venv ~/.cache/asc-screenshots/venv "
            "&& ~/.cache/asc-screenshots/venv/bin/pip install pillow).",
            file=sys.stderr,
        )
        return 1

    gradient_hexes = spec.get("background", {}).get(
        "gradient", ["#0B1524", "#0E2A47", "#164E63"]
    )
    slides = spec["slides"]
    if args.slides.strip().lower() != "all":
        wanted = {s.strip() for s in args.slides.split(",") if s.strip()}
        slides = [s for s in slides if s["id"] in wanted]
        if not slides:
            print(f"No matching slides for --slides={args.slides}", file=sys.stderr)
            return 2

    if args.skip_quality_check:
        print(
            "WARNING: QUALITY CHECK SKIPPED: a blank screen or map can ship "
            "(--skip-quality-check)",
            file=sys.stderr,
        )

    generated = 0
    missing: list[str] = []
    quality_failures: list[str] = []
    for target_key in selected_targets:
        target = spec["targets"][target_key]
        expected_w = int(target["width"])
        expected_h = int(target["height"])
        for slide in slides_for_target(slides, target):
            raw_path = resolve_raw_screenshot(args.input_dir, target_key, slide)
            if raw_path is None:
                missing.append(f"{target_key}/{slide['filename']}")
                continue
            out_path = args.output_dir / target_key / slide["filename"]
            check_map = (
                slide.get("quality") == "map" or slide["id"] == "map"
            ) and not args.skip_quality_check
            is_mac = str(target.get("device_family", "")) == "mac" or target_key == "macos"
            if not args.skip_quality_check:
                failure = screen_quality_failure(raw_path)
                if failure:
                    quality_failures.append(failure)
                    continue
            if check_map:
                failure = map_quality_failure(raw_path, "raw-macos" if is_mac else "raw-ios")
                if failure:
                    quality_failures.append(failure)
                    continue
            render_framed_screenshot(raw_path, out_path, slide, target, gradient_hexes)
            # Framed regions are calibrated for macOS and iPhone only; iPad is
            # covered by the raw-capture check above.
            if check_map and (is_mac or target.get("device_family", "iphone") == "iphone"):
                failure = map_quality_failure(out_path, "framed-macos" if is_mac else "framed-ios")
                if failure:
                    quality_failures.append(failure)
                    out_path.unlink(missing_ok=True)
                    continue
            w, h, _ = verify_png_dimensions(out_path, expected_w, expected_h)
            print(f"Framed {target_key}/{slide['filename']} ({w}x{h}) -> {out_path}")
            generated += 1
            if args.readme_dir and target_key.startswith("iphone"):
                args.readme_dir.mkdir(parents=True, exist_ok=True)
                readme_path = args.readme_dir / f"ios-{slide['filename']}"
                with Image.open(out_path) as framed:
                    framed.reduce(2).save(readme_path, format="PNG", optimize=True)
                print(f"README copy -> {readme_path}")

    if missing:
        print(
            f"Error: {len(missing)} slide(s) missing raw captures: {', '.join(missing)}",
            file=sys.stderr,
        )
    if quality_failures:
        for failure in quality_failures:
            print(f"Error: {failure}", file=sys.stderr)
        return 1
    if missing or generated == 0:
        print(
            f"Error: framed {generated} screenshot(s) from {args.input_dir}; the set is incomplete.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
