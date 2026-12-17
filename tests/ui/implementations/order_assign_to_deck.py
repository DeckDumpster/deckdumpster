"""
Hand-written implementation for order_assign_to_deck.

An order's cards can be put in a deck.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.fill_by_selector("#text", "1x Mountain [Foundations] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_visible("#dest")
    harness.select_by_label("#dest", "Bolt Tribal")
    harness.assert_visible("[data-zone=mainboard][aria-pressed=true]")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("into Bolt Tribal")

    harness.screenshot("final_state")
