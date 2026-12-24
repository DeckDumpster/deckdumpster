"""A cost's numerals sit in their circles the way a card prints them (#955).

Tier 1 -- the site's own style sheets, drawn large in a browser and measured.

To run: uv run pytest tests/test_mana_numerals.py -v
"""

from io import BytesIO
from pathlib import Path
from statistics import median

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

import mtg_collector

STATIC = Path(mtg_collector.__file__).resolve().parent / "static"

#: How far right of the circle's centre cards print each numeral's ink, in % of its diameter, as
#: scripts/measure_mana.py reports it.
PRINTED = {"0": -0.6, "1": -0.6, "2": 2.9, "3": 2.9, "4": -4.2, "5": -0.4, "6": -1.5, "7": -0.5, "8": -1.8, "9": -1.6,
           "10": 2.2, "11": -0.6, "12": 0.9, "13": 2.8, "x": -1.8}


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


def _centre(page, symbol):
    host = page.locator(f"#s{symbol}")
    image = Image.open(BytesIO(host.screenshot())).convert("L")
    left, top, right, bottom = image.point(lambda v: 255 if v < 100 else 0).getbbox()
    return 100 * ((left + right) / 2 / image.width - 0.5), 100 * ((top + bottom) / 2 / image.height - 0.5)


def test_each_numeral_is_centred_in_height_and_within_one_percent_of_the_printed_side(browser, tmp_path):
    page = browser.new_page()
    _open(page, tmp_path, "".join(f'<i id="s{s}" class="ms ms-{s} ms-cost" style="font-size:400px;margin:0;display:block"></i>' for s in PRINTED))

    drawn = {s: _centre(page, s) for s in PRINTED}

    off = {s: (round(x - PRINTED[s], 1), round(y, 1)) for s, (x, y) in drawn.items()}
    assert {s: d for s, d in off.items() if max(map(abs, d)) > 1.05} == {}, off


#: The sizes a cost is drawn at (tokens.css, --ms-*), on ordinary and high-density screens.
SIZES = (11, 13, 14, 15, 16, 18)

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
def test_at_the_sizes_costs_are_drawn_a_glyph_is_centred_in_height(browser, tmp_path, density):
    # A browser of its own: a context's device_scale_factor scales what was laid out for an ordinary
    # screen, where a real dense one rounds to its own pixels.
    dense = browser.browser_type.launch(args=[f"--force-device-scale-factor={density}"])
    page = dense.new_context(no_viewport=True).new_page()
    symbols = [*PRINTED, *COLOURS]
    # One disc colour, so that one reading serves them all.
    icon = '<i id="s{0}-{1}" class="ms ms-{1} ms-cost" style="font-size:{0}px;margin:0 4px;background:#beb9b2"></i>'
    _open(page, tmp_path, "".join(
        f'<p style="margin:0 0 {7 + i / 3:.2f}px;font-size:14px;line-height:1.5"><span class="cost">'
        + "".join(icon.format(px, s) for s in symbols) + "</span></p>" for i, px in enumerate(SIZES)))

    def drawn(px, symbol):
        box = page.locator(f"#s{px}-{symbol}").bounding_box()
        clip = {"x": round(box["x"]) - 1, "y": round(box["y"]) - 2, "width": round(box["width"]) + 2, "height": round(box["height"]) + 4}
        return _below_centre(Image.open(BytesIO(page.screenshot(clip=clip)))) / density

    off = {(px, s): round(drawn(px, s), 2) for px in SIZES for s in symbols}
    assert page.evaluate("devicePixelRatio") == density
    dense.close()
    # Which way one glyph's edges are rounded is the rasteriser's, and differs between systems; where
    # the row sits is the style sheet's, so a size is judged by its middle glyph. The circle and the
    # glyphs are each drawn on whole screen pixels, so they can part by one.
    rows = {px: median(off[px, s] for s in symbols) for px in SIZES}
    assert {px: v for px, v in rows.items() if abs(v) > min(0.7, 1.05 / density)} == {}, (rows, off)
