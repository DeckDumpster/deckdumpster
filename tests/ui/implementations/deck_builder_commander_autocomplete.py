"""
Hand-written implementation for deck_builder_commander_autocomplete.

Searches the owned commanders by name and picks one.
"""


def steps(harness):
    harness.navigate("/deck-builder")
    harness.wait_for_text("New Commander deck")
    harness.fill_by_placeholder("Search your legendary creatures (e.g. c:br t:vampire)", "Glarb")
    harness.wait_for_text("Create with Glarb", timeout=5_000)
    harness.click_by_selector(".cpick")
    harness.assert_text_present("Glarb, Calamity's Augur")
    harness.screenshot("final_state")
