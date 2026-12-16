"""
The totals of one set: printings, priced, median, tiers and the two values.
"""

import re


def printings(harness):
    return int(harness.page.inner_text("#stats .stat:has-text('Printings') .v"))


def steps(harness):
    harness.navigate("/set-value")
    harness.fill_by_selector("#set-search", "Bloom")
    harness.wait_for_visible("#sugg button")
    harness.click_by_selector("#sugg button[data-addset='blb']")
    harness.wait_for_visible("#chart g.bin")
    stats = harness.page.inner_text("#stats")
    priced = int(re.search(r"(\d+) with a price", stats).group(1))
    assert 0 < priced < printings(harness), stats
    harness.assert_text_present("Median price")
    for tier in ("Under $0.40", "$0.40–2", "$2–10", "$10+"):
        assert tier in stats
    shares = [int(n) for n in re.findall(r"(\d+)%", stats)]
    assert len(shares) == 4 and 98 <= sum(shares) <= 102, shares
    harness.assert_visible(".phead .stats >> text=/owned \\$/")
    harness.assert_visible(".phead .stats >> text=/the rest \\$/")
    harness.screenshot("final_state")
