"""
Hand-written implementation for sheets_variants_table_content.

Loads BLB play sheets and verifies the Variants section contains a table with
probability values and pill-shaped sheet labels.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    # Variants section is expanded by default
    harness.assert_visible(".vtable")
    harness.assert_visible(".vpill")
    harness.assert_text_present("%")

    harness.screenshot("final_state")
