"""
Hand-written implementation for sets_homepage_nav_link.

Navigates from the homepage to the set index via the Analysis-group nav link.
"""


def steps(harness):
    # Start on the homepage
    harness.navigate("/")
    # Verify the Sets link is visible, line and all
    harness.assert_visible("a.lk[href='/sets']")
    harness.assert_text_present("Every set, and how much you have")

    # Click the Sets link
    harness.click_by_selector("a.lk[href='/sets']")

    # The index is populated from /api/sets/index, so the first tile is what
    # says the page arrived — it renders no heading of its own.
    harness.wait_for_visible("#sets-body a.set-tile")
    harness.assert_element_count("a.set-tile", 18)
    harness.assert_text_present("18 sets")

    # Each tile is a link into that set's binder page.
    harness.assert_visible("a.set-tile[href='/sets/ecl']")
    harness.screenshot("final_state")
