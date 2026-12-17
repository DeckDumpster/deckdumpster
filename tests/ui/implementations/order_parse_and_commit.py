"""
Hand-written implementation for order_parse_and_commit.

Reading an order and adding it.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "1x Mountain [Foundations] - Near Mint\n1x Forest [Foundations] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_text("2 found")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("Added 2 cards across 1 order")
    harness.assert_text_present("All orders")

    harness.screenshot("final_state")
