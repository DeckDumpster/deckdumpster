"""
Hand-written implementation for homepage_nav_links_collection.
Clicks each Collection group link and verifies navigation to the correct page.
Batches is excluded (covered by batches_homepage_nav_link).
"""


def steps(harness):
    # start_page: / — auto-navigated by test runner.

    # Click Cards link and verify navigation.
    # The collection page no longer has a "Collection" h1; wait for the
    # search input which is the most stable marker on the new layout.
    harness.click_by_selector("a.lk[href='/collection']")
    harness.wait_for_visible("#search-input")
    harness.navigate("/")

    # Click Decks link and verify navigation
    harness.click_by_selector("a.lk[href='/decks']")
    harness.wait_for_visible(".site nav a[href='/decks'][aria-current='page']")
    harness.navigate("/")

    # Click Binders link and verify navigation
    harness.click_by_selector("a.lk[href='/binders']")
    harness.wait_for_visible(".site nav a[href='/binders'][aria-current='page']")
    harness.navigate("/")

    # Click Sealed link and verify navigation
    harness.click_by_selector("a.lk[href='/sealed']")
    harness.wait_for_visible("#q")
    harness.wait_for_visible(".site nav a[href='/sealed'][aria-current='page']")

    harness.screenshot("final_state")
