"""A cost's numerals sit in their circles where the printed card puts them (#955).

Tier 1 -- the site's own style sheets, drawn large in a browser and measured.

To run: uv run pytest tests/test_mana_numerals.py -v
"""

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import sync_playwright

import mtg_collector

STATIC = Path(mtg_collector.__file__).resolve().parent / "static"

#: The ink's centre on printed cards, in % of the circle's diameter from its centre, right and
#: down, as scripts/measure_mana.py reports it.
PRINTED = {
    "0": (-0.6, 2.0), "1": (-0.6, 1.3), "2": (2.9, 0.8), "3": (2.9, 2.3), "4": (-4.2, 0.9), "5": (-0.4, 1.9),
    "6": (-1.5, 1.7), "7": (-0.5, 0.9), "8": (-1.8, 1.9), "9": (-1.6, 2.5), "10": (2.2, 1.1), "11": (-0.6, 2.3),
    "12": (0.9, 1.9), "13": (2.8, 1.9), "x": (-1.8, 2.3),
}


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        yield page
        browser.close()


def _centre(page, symbol):
    host = page.locator(f"#s{symbol}")
    image = Image.open(BytesIO(host.screenshot())).convert("L")
    left, top, right, bottom = image.point(lambda v: 255 if v < 100 else 0).getbbox()
    return 100 * ((left + right) / 2 / image.width - 0.5), 100 * ((top + bottom) / 2 / image.height - 0.5)


def test_each_numeral_is_within_one_percent_of_where_cards_print_it(page, tmp_path):
    sheets = "".join(f'<link rel="stylesheet" href="{(STATIC / s).as_uri()}">'
                     for s in ("vendor/mana-font/mana.min.css", "tokens.css", "components.css"))
    symbols = "".join(f'<i id="s{s}" class="ms ms-{s} ms-cost" style="font-size:400px;margin:0;display:block"></i>' for s in PRINTED)
    (tmp_path / "costs.html").write_text(f"<!doctype html>{sheets}<body style=\"background:#fff\">{symbols}", encoding="utf-8")
    page.goto((tmp_path / "costs.html").as_uri())  # with its style sheets, which name the font
    page.evaluate("document.fonts.load('400px Mana')")
    assert page.evaluate("[...document.fonts].some(f => f.family.includes('Mana') && f.status === 'loaded')")

    drawn = {s: _centre(page, s) for s in PRINTED}

    off = {s: (round(x - PRINTED[s][0], 1), round(y - PRINTED[s][1], 1)) for s, (x, y) in drawn.items()}
    assert {s: d for s, d in off.items() if max(map(abs, d)) > 1.05} == {}, off
