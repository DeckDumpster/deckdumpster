"""
Where the cards go. A reading needs Claude Vision, so the page is handed an
empty one.
"""


def steps(harness):
    harness.wait_for_visible(".drop")
    harness.page.evaluate("""() => {
        S.read = { cards: [], unresolved: [], imageKey: 'none', found: true };
        renderResults();
    }""")
    harness.wait_for_visible("#dest")
    harness.assert_text_present("Collection only")
    harness.assert_text_present("New deck")
    harness.select_by_label("#dest", "Bolt Tribal (modern)")
    harness.assert_visible("[data-zone='mainboard']")
    harness.assert_visible("[data-zone='sideboard']")
    harness.assert_visible("[data-zone='commander']")
    harness.screenshot("final_state")
