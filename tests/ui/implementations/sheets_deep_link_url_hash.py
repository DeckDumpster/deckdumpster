"""
Hand-written implementation for sheets_deep_link_url_hash.

Navigates directly to /sheets#set=blb&product=play and verifies the page
auto-populates set, product, and sheet content.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    # Verify the set input auto-filled with Bloomburrow (input value, not text)
    val = harness.page.input_value("#set-input")
    assert val == "Bloomburrow (BLB)", f"Expected Bloomburrow in input, got: {val}"

    # Verify the play product is shown and sheets loaded
    harness.assert_visible('[data-product="play"][aria-pressed="true"]')

    # Verify Common sheet exists (unique to play product)
    harness.assert_text_present("Common")

    harness.screenshot("final_state")
