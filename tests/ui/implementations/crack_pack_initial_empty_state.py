"""
Hand-written implementation for crack_pack_initial_empty_state.

Loads the Boosters page at /crack and verifies all disabled-state defaults:
set input placeholder, disabled buttons, pack header text, picks panel.
"""


def steps(harness):
    # Harness auto-navigates to /crack (from hint start_page)
    harness.wait_for_visible("#set-input")

    # Wait for sets to finish loading (placeholder changes from "Loading sets...")
    harness.wait_for_visible('#set-input[placeholder="Search sets"]:enabled')

    # Verify both action buttons are disabled
    harness.assert_visible("#open-btn[disabled]")
    harness.assert_visible("#reveal-all-btn[disabled]")
    # The Sheets tab stands beside the selected Open a pack tab
    harness.assert_visible('[data-tab="open"][aria-selected="true"]')
    harness.assert_visible('[data-tab="sheets"]')

    # Verify pack header shows initial message
    harness.assert_text_present("Select a set and open a pack")

    # Verify picks panel shows empty state
    harness.assert_element_count("#pick-count:text-is('0')", 1)
    harness.assert_text_present("Tap a card face up to pick it.")

    harness.screenshot("final_state")
