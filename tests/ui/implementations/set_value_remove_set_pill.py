"""
Two sets chosen, then removed one at a time.
"""


def printings(harness):
    return int(harness.page.inner_text("#stats .stat:has-text('Printings') .v"))


def steps(harness):
    harness.navigate("/set-value")
    harness.fill_by_selector("#set-search", "Bloom")
    harness.wait_for_visible("#sugg button")
    harness.click_by_selector("#sugg button[data-addset='blb']")
    harness.wait_for_visible("#chart g.bin")
    alone = printings(harness)

    harness.fill_by_selector("#set-search", "Foundations")
    harness.click_by_selector("#sugg button[data-addset='fdn']")
    harness.wait_for_visible("#split [data-split='set'][aria-pressed='true']")
    harness.wait_for_visible("#legend span >> text=Foundations")
    harness.assert_element_count("#chips .chip", 2)
    both = printings(harness)
    assert both > alone, (both, alone)
    harness.screenshot("two_sets")

    harness.click_by_selector("#chips [data-rm='fdn']")
    harness.wait_for_hidden("#loading")
    harness.assert_element_count("#chips .chip", 1)
    assert printings(harness) == alone

    harness.click_by_selector("#chips [data-rm='blb']")
    harness.assert_element_count("#chips .chip", 0)
    harness.assert_visible("#empty .empty-state")
    harness.assert_hidden("#results")
    harness.screenshot("final_state")
