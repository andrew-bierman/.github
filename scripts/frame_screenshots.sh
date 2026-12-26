#!/usr/bin/env bash
# Frame an app's raw captures with the shared framer, then check the result.
#
#   frame_screenshots.sh SPEC [frame_asc_screenshots.py args...]
#
# Uses a python3 that has Pillow, or makes ~/.cache/asc-screenshots/venv. Output goes to
# the spec's output_dir (or --output-dir), which is then checked with
# `check_screenshot_quality.py --asc` (RGB, App Store Connect size, <= 10 per folder).
#
# An app's capture script can fetch these scripts without a checkout of this repo:
#   SHARED=~/.cache/asc-screenshots/shared
#   git -C "$SHARED" pull -q --ff-only 2>/dev/null ||
#     git clone -q --depth 1 https://github.com/andrew-bierman/.github "$SHARED"
#   "$SHARED/scripts/frame_screenshots.sh" path/to/screenshots.json
set -euo pipefail

[ $# -ge 1 ] || { sed -n '2,8p' "$0" >&2; exit 2; }
SPEC=$1
shift
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/asc-screenshots

PY=python3
if ! "$PY" -c 'import PIL' 2>/dev/null; then
  if [ ! -x "$CACHE/venv/bin/python" ] || ! "$CACHE/venv/bin/python" -c 'import PIL' 2>/dev/null; then
    mkdir -p "$CACHE"
    python3 -m venv "$CACHE/venv"
    "$CACHE/venv/bin/pip" install -q pillow
  fi
  PY=$CACHE/venv/bin/python
fi

"$PY" "$HERE/frame_asc_screenshots.py" --spec "$SPEC" "$@"

# Resolve the output dir the same way the framer does.
OUT=$("$PY" -c '
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import frame_asc_screenshots as f
spec_path = Path(sys.argv[2])
args = sys.argv[3:]
cli = Path(args[args.index("--output-dir") + 1]) if "--output-dir" in args else None
print(f.resolve_dir(cli, f.load_spec(spec_path), spec_path, "output_dir", "framed"))
' "$HERE" "$SPEC" "$@")

"$PY" "$HERE/check_screenshot_quality.py" --asc "$OUT"
