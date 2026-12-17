"""
Hand-written implementation for order_commit_ordered_guidance.

An ordered order says so once added.
"""


def steps(harness):
    # start_page: /import?k=order (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_visible("[data-status=ordered][aria-pressed=true]")
    harness.assert_text_present("Ordered cards count as on the way until you receive the order.")
    harness.fill_by_selector("#text", "1x Mountain [Foundations] - Near Mint")
    harness.click_by_selector("[data-act=read]")
    harness.wait_for_visible(".ord")
    harness.click_by_selector("[data-act=commit]")
    harness.wait_for_visible(".done")
    harness.assert_text_present("as ordered")
    harness.assert_visible(".done a[href='/orders']")

    harness.screenshot("final_state")
