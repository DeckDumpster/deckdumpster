"""
Hand-written implementation for deck_builder_create_and_view.

Creates a commander deck and verifies the builder page renders.
"""


def steps(harness):
    harness.navigate("/deck-builder")
    harness.wait_for_text("New Commander deck")
    harness.fill_by_placeholder("Search your legendary creatures (e.g. c:br t:vampire)", "Bonny")
    harness.wait_for_text("Create with Bonny Pall", timeout=5_000)
    harness.click_by_selector("#create")
    harness.wait_for_text("Bonny Pall’s deck", timeout=5_000)
    harness.assert_text_present("of 100")
    harness.assert_text_present("Planning")
    harness.assert_text_present("Template")
    harness.assert_visible(".cmdhead img")
    harness.screenshot("final_state")
