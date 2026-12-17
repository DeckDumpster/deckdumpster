"""
Hand-written implementation for sets_homepage_nav_link.

Navigates from the homepage to the set index via the Analysis-group nav link.
"""


def steps(harness):
    harness.navigate("/")
    harness.assert_visible("a.lk[href='/sets']")
    harness.assert_text_present("Every set, and how much you have")
    harness.click_by_selector("a.lk[href='/sets']")
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.assert_element_count(".tgroup", 5)
    harness.assert_visible(".trow a[href='/sets/ecl']")
