"""Walk the swap mock and photograph each step, on a desktop and a phone.

    python3 docs/design/cube-swap/serve.py &
    uv run --no-project --with playwright==1.58.0 docs/design/cube-swap/shots.py desktop 8766

Every run starts from the snapshot (POST /__reset), and fails on any script error.
"""

import pathlib
import sys

from playwright.sync_api import sync_playwright

SIZE, PORT = sys.argv[1], sys.argv[2]
URL = f"http://127.0.0.1:{PORT}"
OUT = pathlib.Path(__file__).resolve().parent / "shots"
SIZES = {"desktop": {"width": 1440, "height": 860}, "phone": {"width": 390, "height": 844}}


def walk(page, name):
    def shot(step):
        page.wait_for_timeout(900)  # card scans load from Scryfall
        page.screenshot(path=OUT / f"{name}-{step}.png")

    def legend():
        return page.locator("#meter").get_attribute("aria-label")

    def open_card(card):
        page.locator(".crow", has_text=card).first.click()
        page.locator(".slots").wait_for()

    page.request.post(f"{URL}/__reset")
    page.goto(f"{URL}/cubes/1")
    page.locator("#fill").wait_for()
    print(name, "start:", legend(), "|", page.locator("#fillnote span").inner_text())
    shot("1-page")

    open_card("Parallel Lives")
    shot("2-card")
    page.locator(".slot .btn-primary").click()
    page.locator(".slot.st-held").wait_for()
    shot("3-card-swapped")
    page.locator(".toast .btn").click()
    page.wait_for_timeout(3500)  # its toast leaves
    print(name, "undone:", legend())
    page.keyboard.press("Escape")

    open_card("Cloistered Youth")
    page.locator(".slot.st-ordered").scroll_into_view_if_needed()
    shot("4-card-on-order")
    page.keyboard.press("Escape")

    page.locator("#fill").click()
    page.locator(".review-sheet").wait_for()
    shot("5-review")
    page.locator("#confirm").click()
    page.locator(".toast").wait_for()
    shot("6-after")
    print(name, "after:", legend(), "| note hidden:", page.locator("#fillnote").is_hidden())
    page.locator(".toast .btn").click()
    page.wait_for_timeout(3500)  # its toast leaves
    print(name, "undone:", legend())


with sync_playwright() as p:
    OUT.mkdir(exist_ok=True)
    browser = p.chromium.launch()
    for name, size in [(SIZE, SIZES[SIZE])]:
        page = browser.new_page(viewport=size, has_touch=name == "phone", is_mobile=name == "phone", device_scale_factor=1)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        walk(page, name)
        assert not errors, errors
    browser.close()
