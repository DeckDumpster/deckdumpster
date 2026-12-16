"""
Choosing a set by name shows its totals, chart and list at once.
"""


def steps(harness):
    harness.navigate("/set-value")
    harness.fill_by_selector("#set-search", "Bloom")
    harness.wait_for_visible("#sugg button")
    harness.click_by_selector("#sugg button[data-addset='blb']")
    harness.wait_for_visible("#chart g.bin")

    harness.assert_element_count("#chips .chip", 1)
    harness.assert_element_count("#stats .stat", 3)
    harness.assert_element_count("#chart g.bin", 10)
    harness.assert_element_count("#top tbody tr", 20)
    harness.assert_hidden("#empty .empty-state")
    harness.screenshot("final_state")
