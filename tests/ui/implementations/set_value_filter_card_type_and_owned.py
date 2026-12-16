"""
Search terms for special printings and owned ones narrow together.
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
    harness.screenshot("all_cards")

    harness.fill_by_selector("#q", "is:special")
    special = printings(harness)
    assert 0 < special < every, (special, every)
    harness.screenshot("special_only")

    harness.fill_by_selector("#q", "is:special is:owned")
    assert printings(harness) < special
    harness.screenshot("special_and_owned")

    harness.fill_by_selector("#q", "")
    assert printings(harness) == every
    harness.screenshot("final_state")
