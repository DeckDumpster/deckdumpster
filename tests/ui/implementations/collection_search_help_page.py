"""
Hand-written implementation for collection_search_help_page.

Reads the grouped terms, finds one, and runs an example in the collection.
"""


def steps(harness):
    # start_page: /search-help — auto-navigated by test runner.
    harness.wait_for_text("Searching your cards")
    harness.assert_text_present("Putting terms together")
    for heading in ["The card", "The printing", "Formats", "Your collection", "Sorting",
                    "Accepted, but match nothing"]:
        harness.assert_text_present(heading)

    # Finding a term hides the others and the combine section.
    harness.fill_by_placeholder("Find a term (e.g. price, deck, foil)", "price")
    harness.assert_visible('a[href="/collection?q=price%3E%3D5"]')
    harness.assert_hidden("#syntax")
    harness.fill_by_placeholder("Find a term (e.g. price, deck, foil)", "no such term")
    harness.wait_for_text("No term matches")

    # An example runs its search in the collection.
    harness.fill_by_placeholder("Find a term (e.g. price, deck, foil)", "")
    harness.click_by_selector('a[href="/collection?q=t%3Alegendary"]')
    harness.wait_for_visible("#search-input")

    harness.screenshot("final_state")
