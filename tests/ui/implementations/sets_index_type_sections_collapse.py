"""
Hand-written implementation for sets_index_type_sections_collapse.

Walks the default expand state and the header toggle.

A collapsed section keeps its tiles in the DOM — the grid is `display: none`,
not a removal — so everything here is asserted with assert_visible /
assert_hidden. A ':not([hidden])' count would read every collapsed tile as
present, because that attribute belongs to the filter, not to the collapse.
"""

# The label appears twice on the page: as a rail row and as the group heading,
# and the rail is first in document order. click_by_text would hit the rail.
MASTERPIECE_HEADER = "section[data-set-type='masterpiece'] h2"


def steps(harness):
    harness.wait_for_visible(".trow a[href='/sets/ecl']")
    harness.assert_element_count(".trow a[href='/sets/ddh']", 0)
    harness.assert_element_count(".trow a[href='/sets/spg']", 0)
    harness.click_by_selector('[data-fold="type-masterpiece"]')
    harness.assert_visible(".trow a[href='/sets/spg']")
    harness.assert_visible(".trow a[href='/sets/ecl']")
    harness.click_by_selector('[data-fold="type-masterpiece"]')
    harness.assert_element_count(".trow a[href='/sets/spg']", 0)
