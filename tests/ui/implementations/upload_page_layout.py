"""Add photos at rest: the drop zone, the set field, the added list and the way to Review."""


def steps(harness):
    # start_page: /upload — auto-navigated by test runner.
    harness.wait_for_visible("#drop")
    harness.assert_text_present("Drop photos here")
    harness.assert_text_present("Choose files")
    harness.fill_by_selector("#set-hint", "FDN")
    harness.wait_for_visible("#shots h2")
    harness.assert_visible("#head a[href='/recent']")

    harness.screenshot("final_state")
