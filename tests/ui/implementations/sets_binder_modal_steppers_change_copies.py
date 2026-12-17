"""
Hand-written implementation for sets_binder_modal_steppers_change_copies.

Opens the card sheet on an empty pocket, steps one finish up twice and back down
once, and checks the count, the tile behind the sheet, and the header meter
after each step.
"""

NONFOIL_PLUS = '.cardsheet [data-step="1"][data-fin="nonfoil"]'
NONFOIL_MINUS = '.cardsheet [data-step="-1"][data-fin="nonfoil"]'
NONFOIL_COUNT = '.cardsheet [data-count="nonfoil"]'
METER = ".meters .progress:last-child .num"


def _count(harness):
    return harness.page.inner_text(NONFOIL_COUNT).strip()


def _until_count(harness, n):
    harness.page.wait_for_function(
        f"document.querySelector('{NONFOIL_COUNT}').textContent === '{n}'", timeout=5_000)


def _pip(harness):
    """The nonfoil pip on the tile behind the sheet, re-read every time: a step
    redraws the grid."""
    el = harness.page.query_selector('.bt [data-pip="nonfoil"]')
    return el.inner_text().strip(), el.get_attribute("class")


def _meter(harness):
    return harness.page.inner_text(METER).strip()


def steps(harness):
    # start_page: /sets/spg?q=Lord%20of%20Atlantis — auto-navigated.

    harness.wait_for_text("1 of 165", timeout=5_000)
    assert _meter(harness) == "1 / 165", f"Unexpected starting meter: {_meter(harness)}"

    harness.click_by_selector(".bt .art")
    harness.wait_for_visible(NONFOIL_COUNT, timeout=3_000)

    # One stepper per finish the printing exists in — nonfoil and foil here.
    harness.assert_element_count(".cardsheet [data-count]", 2)
    assert _count(harness) == "0", f"Empty pocket did not start at 0: {_count(harness)}"

    # Nothing to take away yet, so neither minus is live.
    disabled = harness.page.eval_on_selector_all(
        '.cardsheet [data-step="-1"]', "els => els.map(e => e.disabled)")
    assert disabled == [True, True], f"A minus was live on an empty pocket: {disabled}"

    # First +: fills the pocket, so the meter moves by one printing.
    harness.click_by_selector(NONFOIL_PLUS)
    _until_count(harness, 1)
    harness.wait_for_text("Your copies", timeout=3_000)
    assert _meter(harness) == "2 / 165", _meter(harness)

    # Second +: a second copy of a card already held fills no new pocket.
    harness.click_by_selector(NONFOIL_PLUS)
    _until_count(harness, 2)
    assert _meter(harness) == "2 / 165", (
        "A second copy of the same printing moved the completion meter")

    label, cls = _pip(harness)
    assert label == "2", f"Tile pip reads {label!r}, expected '2'"
    assert " on" in cls, f"Tile pip is not filled: {cls}"

    harness.screenshot("after_two_adds")

    # Minus takes one back; the pocket stays filled, so the meter holds.
    harness.click_by_selector(NONFOIL_MINUS)
    _until_count(harness, 1)
    assert _meter(harness) == "2 / 165", "Removing one of two copies emptied the pocket"
    harness.assert_element_count(".addrows .err", 0)

    label, cls = _pip(harness)
    assert label == "N", f"Tile pip reads {label!r}, expected no count at one copy"
    assert " on" in cls, f"Tile pip is not filled: {cls}"

    harness.screenshot("final_state")
