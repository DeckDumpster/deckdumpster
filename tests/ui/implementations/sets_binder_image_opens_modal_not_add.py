"""
Hand-written implementation for sets_binder_image_opens_modal_not_add.

Clicks the art on an empty pocket and verifies the modal opens while the
collection is untouched.
"""


def steps(harness):
    # start_page: /sets/spg?q=is%3Aneed — auto-navigated by test runner.

    harness.wait_for_text("164 of 165", timeout=5_000)

    # Every pocket on this view is empty, so a filled pip afterwards would mean
    # the art added a copy.
    harness.assert_element_count(".bt .pip.on", 0)
    before = harness.page.inner_text(".meters .progress:last-child .num").strip()
    assert before == "1 / 165", f"Unexpected starting meter: {before}"

    name = harness.page.get_attribute(".bt .art", "title")

    harness.click_by_selector(".bt .art")

    harness.wait_for_visible(".cardsheet", timeout=3_000)
    heading = harness.page.inner_text(".cardsheet .ctitle h2").strip()
    assert heading == name.split(" // ")[0], (
        f"The sheet shows {heading!r}, expected the clicked card {name!r}")

    # Nothing was added.
    harness.assert_element_count(".bt .pip.on", 0)
    after = harness.page.inner_text(".meters .progress:last-child .num").strip()
    assert after == before, f"Opening the sheet changed the meter: {before} -> {after}"

    harness.screenshot("final_state")
