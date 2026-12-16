"""
Hand-written implementation for deck_builder_homepage_nav_link.

Navigates from the homepage to the Deck Builder page via the nav link.
"""


def steps(harness):
    # Start on the homepage
    harness.navigate("/")
    # Verify the Deck builder link and its line
    harness.assert_text_present("Deck builder")
    harness.assert_text_present("Start a Commander deck")
    # Click the Deck builder link
    harness.click_by_text("Deck builder")
    # Wait for the deck builder page to load
    harness.wait_for_text("New Commander Deck")
    # Verify the create form rendered
    harness.assert_text_present("Create Deck")
    harness.screenshot("final_state")
