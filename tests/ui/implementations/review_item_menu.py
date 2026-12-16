"""
The per-photo menu and the question Delete asks.
"""


def steps(harness):
    harness.wait_for_visible("#item [data-act='itemmore']")
    harness.click_by_selector("#item [data-act='itemmore']")
    harness.assert_text_present("Show the trace")
    harness.assert_text_present("Show the whole photo")
    harness.assert_text_present("Read it again")
    harness.click_by_text("Delete photo…", exact=True)
    harness.wait_for_visible(".sheet [data-do]")
    harness.click_by_selector(".sheet button[data-close]")
    harness.wait_for_hidden(".sheet")
    harness.assert_visible("#item [data-act='itemmore']")

    harness.screenshot("final_state")
