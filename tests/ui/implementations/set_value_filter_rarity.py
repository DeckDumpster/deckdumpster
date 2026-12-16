"""
Leaving commons out with a rarity term, then putting them back.
"""


def printings(harness):
    return int(harness.page.inner_text("#stats .stat:has-text('Printings') .v"))


def steps(harness):
    harness.navigate("/set-value")
    harness.fill_by_selector("#set-search", "Bloom")
    harness.wait_for_visible("#sugg button")
    harness.click_by_selector("#sugg button[data-addset='blb']")
    harness.wait_for_visible("#chart g.bin")
    every = printings(harness)

    harness.fill_by_selector("#q", "r:urm")
    assert 0 < printings(harness) < every
    harness.screenshot("no_commons")

    harness.fill_by_selector("#q", "")
    assert printings(harness) == every
    harness.screenshot("final_state")
