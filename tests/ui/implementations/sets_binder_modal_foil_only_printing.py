"""
Hand-written implementation for sets_binder_modal_foil_only_printing.

Opens a foil-only printing and its ordinary sibling, and checks the modal offers
one finish row for the first and two for the second, with the foil-kind badge on
the first alone.
"""



def _open(harness, number):
    harness.fill_by_selector("#q", f"cn:{number}")
    harness.wait_for_text("1 of 165", timeout=5_000)
    harness.click_by_selector(".bt .art")
    harness.wait_for_visible(".cardsheet [data-count]", timeout=3_000)


def _finishes(harness):
    return harness.page.eval_on_selector_all(
        ".cardsheet [data-count]", "els => els.map(e => e.dataset.count)")


def _kinds(harness):
    return harness.page.eval_on_selector_all(
        ".bt .tr .tag", "els => els.map(e => e.textContent)")


def steps(harness):
    # start_page: /sets/spg?q=Mana%20Crypt — auto-navigated by the test runner.

    harness.wait_for_text("7 of 165", timeout=5_000)

    # The foil-only printing: one pocket, and it is a foil one.
    _open(harness, "17a")
    assert _finishes(harness) == ["foil"], (
        f"Foil-only printing offered {_finishes(harness)}")
    assert "NeonInk" in _kinds(harness), f"Foil-kind tags are {_kinds(harness)}"
    harness.screenshot("neonink_printing")

    harness.press_key("Escape")
    harness.wait_for_hidden(".cardsheet", timeout=3_000)

    # Its ordinary sibling: both pockets, and no foil-kind tag to confuse it
    # with the one above.
    _open(harness, "17")
    assert _finishes(harness) == ["nonfoil", "foil"], (
        f"Plain printing offered {_finishes(harness)}")
    assert "NeonInk" not in _kinds(harness), f"Foil-kind tags are {_kinds(harness)}"

    harness.screenshot("final_state")
