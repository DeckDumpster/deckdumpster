"""
Hand-written implementation for order_import_parse_and_review.

Reading a pasted order shows its lines as found.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "1x Mountain [Foundations] - Near Mint\n1x Forest [Foundations] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("2 found")
    harness.assert_visible(".ord")
    harness.assert_text_present("Mountain")
    harness.assert_text_present("Forest")

    harness.screenshot("final_state")
