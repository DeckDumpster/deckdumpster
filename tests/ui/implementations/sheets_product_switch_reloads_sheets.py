"""
Hand-written implementation for sheets_product_switch_reloads_sheets.

Loads BLB via the deep link, switches to the collector product and back to
play, verifying each switch reloads the sheet content and rewrites the hash.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    harness.click_by_text("Collector", exact=True)

    # Sheets reload with collector's content: six, and one play does not have.
    harness.wait_for_visible(".sec[data-sheet='showcaseRareMythic']")
    harness.assert_element_count(".sec[data-sheet]", 6)
    harness.assert_text_present("Showcase Rare Mythic")

    # The hash follows the selection, so the view stays shareable.
    url = harness.page.url
    assert "product=collector" in url, f"Expected product=collector in URL, got: {url}"

    harness.screenshot("collector_selected")

    # Switch back to play and confirm the content reloads the other way.
    harness.click_by_text("Play", exact=True)
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']")
    harness.assert_element_count(".sec[data-sheet]", 8)
    harness.assert_text_present("Rare Mythic With Showcase")
    url = harness.page.url
    assert "product=play" in url, f"Expected product=play in URL, got: {url}"

    harness.screenshot("final_state")
