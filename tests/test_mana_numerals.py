"""A cost's numerals sit in their circles with even padding (#955).

Tier 1 -- the site's own style sheets, drawn large in a browser and measured.

To run: uv run pytest tests/test_mana_numerals.py -v
"""

from io import BytesIO
from pathlib import Path
from statistics import median

import numpy as np
import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

import mtg_collector

STATIC = Path(mtg_collector.__file__).resolve().parent / "static"

NUMERALS = [*map(str, range(21)), "x", "y", "z"]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        yield browser
        browser.close()


def _open(page, tmp_path, symbols):
    sheets = "".join(f'<link rel="stylesheet" href="{(STATIC / s).as_uri()}">'
                     for s in ("vendor/mana-font/mana.min.css", "tokens.css", "components.css"))
    (tmp_path / "costs.html").write_text(f"<!doctype html>{sheets}<body style=\"background:#fff\">{symbols}", encoding="utf-8")
    page.goto((tmp_path / "costs.html").as_uri())  # with its style sheets, which name the font
    page.evaluate("document.fonts.load('400px Mana')")
    assert page.evaluate("[...document.fonts].some(f => f.family.includes('Mana') && f.status === 'loaded')")


def _padding(page, symbol):
    """How far off the disc's centre the numeral's outline is balanced, right and down, and how far
    out its ink comes: each a share of the disc's radius."""
    image = Image.open(BytesIO(page.locator(f"#s{symbol}").screenshot())).convert("L")
    ink = np.asarray(image) < 100
    side = ink.shape[0]
    outline = np.array([(x, y + 0.5) for y in np.flatnonzero(ink.any(axis=1))
                        for x in (ink[y].argmax(), side - ink[y][::-1].argmax())]) / (side / 2) - 1
    turn = np.linspace(0, 2 * np.pi, 360, endpoint=False)
    ways = np.c_[np.cos(turn), np.sin(turn)]
    right, down = 2 * ((outline @ ways.T).max(axis=0)[:, None] * ways).mean(axis=0)
    return round(right, 3), round(down, 3), round(np.hypot(*outline.T).max(), 3)


def test_a_numeral_has_even_padding_and_keeps_off_the_rim(browser, tmp_path):
    page = browser.new_page()
    _open(page, tmp_path, "".join(f'<i id="s{s}" class="ms ms-{s} ms-cost" style="font-size:400px;margin:0;display:block"></i>' for s in NUMERALS))

    padding = {s: _padding(page, s) for s in NUMERALS}

    assert {s: p for s, p in padding.items() if max(abs(p[0]), abs(p[1])) > 0.015 or p[2] > 0.815} == {}


#: The sizes a cost is drawn at (tokens.css, --ms-*), on ordinary and high-density screens.
SIZES = (11, 13, 14, 15, 16, 18)
LARGE = 200   # where a pixel is nothing

#: Drawn alone in their circles like the numerals.
COLOURS = ("w", "u", "b", "r", "g", "c", "tap")


def _below_centre(image):
    """How far below its circle's centre a glyph's ink is, in screen pixels: both edges read
    from what was drawn, a partly covered pixel counting for the part covered."""
    grey = image.convert("L")
    width, height = grey.size
    paper, disc, ink = 255, 185, 17
    def middle(cover):
        rows = [y for y, c in enumerate(cover) if c > 0.12]
        top, bottom = rows[0], rows[-1]
        return (top + 1 - min(1, cover[top]) + bottom + min(1, cover[bottom])) / 2
    circle = middle([(paper - grey.getpixel((width // 2, y))) / (paper - disc) for y in range(height)])
    near = range(round(width * 0.25), round(width * 0.75))
    numeral = middle([(disc - min(grey.getpixel((x, y)) for x in near)) / (disc - ink)
                      if abs(y - height / 2) < height * 0.4 else 0 for y in range(height)])
    return numeral - circle


@pytest.mark.parametrize("density", [1, 2, 3])
def test_at_the_sizes_costs_are_drawn_a_row_of_glyphs_keeps_its_height(browser, tmp_path, density):
    # A browser of its own: a context's device_scale_factor scales what was laid out for an ordinary
    # screen, where a real dense one rounds to its own pixels.
    dense = browser.browser_type.launch(args=[f"--force-device-scale-factor={density}"])
    page = dense.new_context(no_viewport=True).new_page()
    symbols = [*NUMERALS, *COLOURS]
    # One disc colour, so that one reading serves them all.
    icon = '<i id="s{0}-{1}" class="ms ms-{1} ms-cost" style="font-size:{0}px;margin:0 4px;background:#beb9b2"></i>'
    _open(page, tmp_path, "".join(
        f'<p style="margin:0 0 {7 + i / 3:.2f}px;font-size:14px;line-height:1.5"><span class="cost">'
        + "".join(icon.format(px, s) for s in symbols) + "</span></p>" for i, px in enumerate((*SIZES, LARGE))))

    def drawn(px, symbol):
        box = page.locator(f"#s{px}-{symbol}").bounding_box()
        clip = {"x": round(box["x"]) - 1, "y": round(box["y"]) - 2, "width": round(box["width"]) + 2, "height": round(box["height"]) + 4}
        return _below_centre(Image.open(BytesIO(page.screenshot(clip=clip, full_page=True)))) / density

    meant = {s: drawn(LARGE, s) / LARGE for s in symbols}
    off = {(px, s): round(drawn(px, s) - meant[s] * px, 2) for px in SIZES for s in symbols}
    assert page.evaluate("devicePixelRatio") == density
    dense.close()
    # Which way one glyph's edges are rounded is the rasteriser's, and differs between systems; where
    # the row sits is the style sheet's, so a size is judged by its middle glyph. The circle and the
    # glyphs are each drawn on whole screen pixels, so they can part by one.
    rows = {px: median(off[px, s] for s in symbols) for px in SIZES}
    assert {px: v for px, v in rows.items() if abs(v) > min(0.7, 1.05 / density)} == {}, (rows, off)
