"""
Hand-written implementation for batches_homepage_nav_link.

Navigates from the homepage to the Batches page via the nav link.
"""


def steps(harness):
    # Start on the homepage
    harness.navigate("/")
    # Verify the Batches link and its line
    harness.assert_visible("a.lk[href='/batches']")
    harness.assert_text_present("Every pass of adding cards")
    # Click the Batches link
    harness.click_by_selector("a.lk[href='/batches']")
    # Wait for the batches page to load with demo data
    harness.wait_for_text("Wednesday evening scan")
    harness.assert_text_present("New cards from LGS")
    harness.screenshot("final_state")
