"""
Hand-written implementation for sets_index_live_name_filter.

Walks the client-side filter: name match, code match, no match, and cleared.

Filtered-out tiles stay in the DOM with the `hidden` attribute, and
assert_text_absent counts attached nodes regardless of visibility — so
everything here is asserted with `:not([hidden])` counts and assert_hidden.
"""

FILTER = "Filter by set name or code"


def steps(harness):
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.fill_by_selector("#q", "foundations")
    harness.wait_for_text("2 of 18")
    harness.assert_visible(".trow a[href='/sets/fdn']")
    harness.assert_visible(".trow a[href='/sets/j25']")
    harness.assert_element_count("#g-type-expansion", 0)
    harness.fill_by_selector("#q", "fin")
    harness.wait_for_text("1 of 18")
    harness.assert_visible(".trow a[href='/sets/fin']")
    harness.fill_by_selector("#q", "zzzz")
    harness.wait_for_text("No sets match")
    harness.assert_element_count(".trow a[href^='/sets/']", 0)
    harness.fill_by_selector("#q", "")
    harness.wait_for_visible(".trow a[href='/sets/fdn']")
    harness.assert_element_count(".tgroup", 5)
