"""
Hand-written implementation for deck_builder_page_initial_state.

Verifies the start-a-deck page renders with all expected elements.
"""


def steps(harness):
    harness.navigate("/deck-builder")
    harness.wait_for_text("New Commander deck")
    harness.assert_visible("#cq")
    harness.assert_text_present("Nothing: an empty plan")
    harness.assert_text_present("The template, from my collection")
    harness.assert_visible("#cname")
    harness.assert_visible("#create")
    harness.screenshot("final_state")
