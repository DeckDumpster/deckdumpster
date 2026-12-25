"""Where each mana numeral must sit, and how big, to have even padding in its circle (#955).

    uv run python scripts/measure_mana.py

The gap between a numeral and the rim is measured in every direction. It is even when no side
has more of it than the side across, averaged all the way round: the centre of the numeral's
outline (its Steiner point) is then the disc's. A numeral that would come nearer the rim than
REACH allows is shrunk until it doesn't. Prints the rules that `components.css` holds.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).resolve().parent.parent / "mtg_collector/static/vendor/mana-font"
SYMBOLS = [*map(str, range(21)), "x", "y", "z"]
DISC = 1.3      # em across
REACH = 0.80    # how far out ink may come, as a share of the disc's radius
EM = 800


def ink(symbol: str) -> np.ndarray:
    """The glyph's outline points in em, from the disc's centre, its 1em line centred in the disc."""
    css = (FONT / "mana.min.css").read_text(encoding="utf-8")
    glyph = re.search(rf"\.ms-{symbol}::before[^{{]*\{{content:\"(.)\"", css).group(1)
    side = round(2 * EM)
    img = Image.new("L", (side, side), 0)
    baseline = side / 2 - EM / 2 + 960 / 1024 * EM
    ImageDraw.Draw(img).text((side / 2, baseline), glyph, fill=255, anchor="ms",
                             font=ImageFont.truetype(str(FONT / "fonts/mana.ttf"), EM))
    on = np.asarray(img) > 127
    rows = np.flatnonzero(on.any(axis=1))
    ends = [(x, y) for y in rows for x in (on[y].argmax(), side - on[y][::-1].argmax())]
    return (np.array(ends, float) - side / 2) / EM


def centre(points: np.ndarray) -> np.ndarray:
    """The point that the outline is evenly spread around."""
    turn = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    ways = np.c_[np.cos(turn), np.sin(turn)]
    return 2 * ((points @ ways.T).max(axis=0)[:, None] * ways).mean(axis=0)


if __name__ == "__main__":
    for symbol in SYMBOLS:
        points = ink(symbol)
        x, y = middle = centre(points)
        scale = min(1, REACH * DISC / 2 / np.hypot(*(points - middle).T).max())
        print(f".ms-cost.ms-{symbol}::before {{ --right: {-x * scale:.3f}em; --down: {-y * scale:.3f}em; --scale: {scale:.2f}; }}")
