"""Render docs/demo.gif from the real output of ``ficha demo``.

Needs Pillow (``pip install pillow``). Run from the repository root:

    python scripts/demo_gif.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/Library/Fonts/Menlo.ttc",
    "C:/Windows/Fonts/consola.ttf",
]
BG, FG, DIM = (22, 27, 34), (230, 237, 243), (125, 133, 144)
GREEN, RED, BLUE, YELLOW = (63, 185, 80), (248, 81, 73), (88, 166, 255), (210, 153, 34)
SIZE, PAD, LINE = 15, 22, 21
WIDTH, ROWS = 880, 30


def font() -> ImageFont.FreeTypeFont:
    for path in FONT_PATHS:
        if Path(path).exists():
            return ImageFont.truetype(path, SIZE)
    raise SystemExit("no monospace font found; edit FONT_PATHS")


def color_of(line: str) -> tuple[int, int, int]:
    if line.startswith("$"):
        return YELLOW
    if line.startswith("▸"):
        return BLUE
    text = line.strip()
    if text.startswith("429"):
        return RED
    if "duplicate" in text:
        return DIM
    if text.startswith(("ok ", "Margin")) or "credited" in text:
        return GREEN
    return FG


def frame(lines: list[str], typed: str | None = None) -> Image.Image:
    image = Image.new("RGB", (WIDTH, PAD * 2 + LINE * ROWS + 26), BG)
    draw = ImageDraw.Draw(image)
    for i, dot in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        draw.ellipse((PAD + i * 20, 12, PAD + i * 20 + 12, 24), fill=dot)
    face = font()
    shown = lines[-ROWS:]
    if typed is not None:
        shown = [*shown, typed + "█"]
    for row, text in enumerate(shown):
        draw.text((PAD, PAD + 18 + row * LINE), text, font=face, fill=color_of(text))
    return image


def main() -> int:
    env = {**os.environ, "NO_COLOR": "1", "PYTHONUTF8": "1"}
    output = subprocess.run(
        [sys.executable, "-m", "ficha", "demo", "--fast"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    ).stdout.splitlines()
    output = [line for line in output if not line.startswith("Next:")]
    frames, durations = [], []
    command = "$ ficha demo"
    for i in range(2, len(command) + 1, 2):
        frames.append(frame([], command[:i]))
        durations.append(70)
    shown = [command]
    for line in output:
        shown.append(line)
        frames.append(frame(shown))
        durations.append(650 if line.startswith("▸") else 260 if line else 90)
    durations[-1] = 5000
    target = Path("docs/demo.gif")
    target.parent.mkdir(exist_ok=True)
    frames[0].save(
        target, save_all=True, append_images=frames[1:], duration=durations, loop=0,
        optimize=True,
    )
    print(f"wrote {target} ({len(frames)} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
