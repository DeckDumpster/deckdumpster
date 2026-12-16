"""
Splitting the chart by rarity redraws it with a four-entry legend.
"""


def steps(harness):
    harness.navigate("/set-value")
    harness.fill_by_selector("#set-search", "Bloom")
    harness.wait_for_visible("#sugg button")
    harness.click_by_selector("#sugg button[data-addset='blb']")
    harness.wait_for_visible("#chart g.bin")
    harness.assert_element_count("#legend span", 0)
    harness.screenshot("split_none")

    harness.click_by_selector("#split [data-split='rarity']")
    harness.assert_element_count("#legend span", 4)
    for rarity in ("Common", "Uncommon", "Rare", "Mythic"):
        harness.assert_visible(f"#legend span >> text=/^{rarity}$/")
    harness.assert_element_count("#chart g.bin", 10)
    harness.screenshot("final_state")
