"""Where printed cards put the numeral in a mana-cost circle, against where mana-font does (#955).

    uv run python scripts/measure_mana.py

For each numeral: the centre of its ink's bounding box, as a percentage of the circle's
diameter from the circle's centre, +x right and +y down. "card" is the median over Scryfall's
PNG images of several cards; "font" is mana-font's glyph as `.ms-cost` draws it with no nudge.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "mtg_collector/static/vendor/mana-font"
AGENT = {"User-Agent": "mana-measure/1.0", "Accept": "*/*"}
# Every card rendered in the modern frame since 2022 has the last symbol of its cost in one place.
# Fitted on eleven of them, its circle came to within 0.3px of this: centre x, y and diameter.
CX, CY, DIA = 670.6, 78.2, 34.4
PITCH = 39.05   # from one symbol of a cost to the next
# The costs to look for: the symbol alone, or X with one colour after it, as it is always printed.
COSTS = {**{str(n): (f"{{{n}}}", 0) for n in range(21)}, "x": ("{X}{R}", 1)}
CARDS_EACH = 6


def get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=30) as r:
        return r.read()


def cards(cost: str) -> list[dict]:
    """Different cards of this whole cost, newest first."""
    query = f"mana={cost} frame:2015 border:black year>=2022 is:hires game:paper -is:fullart -is:promo -frame:extendedart -frame:showcase -frame:etched"
    url = "https://api.scryfall.com/cards/search?" + urllib.parse.urlencode({"q": query, "order": "released"})
    time.sleep(0.1)
    try:
        found = json.loads(get(url))["data"]
    except urllib.error.HTTPError as e:
        if e.code == 404:   # no such card
            return []
        raise
    return [c for c in found if "image_uris" in c and c["set_type"] != "funny"][:CARDS_EACH]


def box_centre(dark: np.ndarray, cx: float, cy: float, dia: float) -> tuple[float, float]:
    """dark is 0 to 1; the box's edges are where a row or column of ink is half as dark as full ink."""
    def edges(profile: np.ndarray) -> tuple[float, float]:
        on = np.flatnonzero(profile > 0.5)
        a, b = on[0], on[-1]
        # The part of the next pixel out that is inked moves the edge by that much.
        return a - (profile[a - 1] if profile[a - 1] > 0.1 else 0) + (1 - min(profile[a], 1)), \
            b + 1 + (profile[b + 1] if profile[b + 1] > 0.1 else 0) - (1 - min(profile[b], 1))
    left, right = edges(dark.max(axis=0))
    top, bottom = edges(dark.max(axis=1))
    return 100 * ((left + right) / 2 - cx) / dia, 100 * ((top + bottom) / 2 - cy) / dia


def on_card(card: dict, back: int) -> tuple[float, float]:
    img = np.asarray(Image.open(BytesIO(get(card["image_uris"]["png"]))).convert("L")).astype(float)
    cx = CX - PITCH * back
    x0, y0 = int(cx) - 24, int(CY) - 24
    lum = img[y0:y0 + 48, x0:x0 + 48]
    ys, xs = np.mgrid[0:48, 0:48] + 0.5
    inside = np.hypot(xs - (cx - x0), ys - (CY - y0)) < DIA / 2 * 0.9
    paper, black = np.percentile(lum[inside], 85), lum[inside].min()
    dark = np.where(inside, np.clip((paper - lum) / (paper - black), 0, 1), 0)
    return box_centre(dark, cx - x0, CY - y0, DIA)


def in_font(sym: str) -> tuple[float, float]:
    css = (FONT / "mana.min.css").read_text(encoding="utf-8")
    glyph = re.search(rf"\.ms-{sym}::before\{{content:\"(.)\"", css).group(1)
    em = 800
    d = round(1.3 * em)
    img = Image.new("L", (d, d), 0)
    # A 1em line in a 1.3em one: its baseline is 0.15em, and the font's 960/1024 ascent, down.
    ImageDraw.Draw(img).text((d / 2, (0.15 + 960 / 1024) * em), glyph, fill=255,
                             font=ImageFont.truetype(str(FONT / "fonts/mana.ttf"), em), anchor="ms")
    return box_centre(np.asarray(img) / 255, d / 2, d / 2, d)


if __name__ == "__main__":
    print("sym   card x  card y   font x  font y   font-card x, y   cards")
    for sym, (cost, back) in COSTS.items():
        fx, fy = in_font(sym)
        found = cards(cost)
        if not found:
            print(f"{sym:4}  {'—':>6}  {'—':>6}   {fx:6.1f}  {fy:6.1f}   {'':14}   none printed")
            continue
        at = [on_card(c, back) for c in found]
        x, y = np.median(at, axis=0)
        print(f"{sym:4}  {x:6.1f}  {y:6.1f}   {fx:6.1f}  {fy:6.1f}   {fx - x:6.1f}  {fy - y:6.1f}   " +
              ", ".join(f"{c['set']}/{c['collector_number']} ({a:.1f} {b:.1f})" for c, (a, b) in zip(found, at)))
