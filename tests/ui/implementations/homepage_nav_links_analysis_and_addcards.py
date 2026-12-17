"""
Hand-written implementation for homepage_nav_links_analysis_and_addcards.
Clicks each Analysis and Add Cards group link, verifying navigation.
Also pins the size of each group.
"""


def steps(harness):
    # Navigate to homepage
    harness.navigate("/")

    # --- Analysis group ---

    # Pin the size of the group. This scenario went stale once already: a
    # fourth link (Browse Sets) was added and the walk below kept passing
    # while never touching it. A count fails loudly on the next one.
    harness.assert_element_count(".sec:has(> h2:text-is('Analysis')) a.lk", 4)
    harness.assert_element_count(".sec:has(> h2:text-is('Add cards')) a.lk", 6)
    harness.assert_text_present("Open a pack")
    harness.assert_text_present("Booster sheets")
    harness.assert_text_present("Import a card list")

    # Open a pack
    harness.click_by_selector("a.lk[href='/crack']")
    harness.wait_for_visible("h1:text-is('Boosters')")
    harness.assert_visible('[data-tab="open"][aria-selected="true"]')
    harness.navigate("/")

    # Booster sheets
    harness.click_by_selector("a.lk[href='/sheets']")
    harness.wait_for_visible("h1:text-is('Boosters')")
    harness.assert_visible('[data-tab="sheets"][aria-selected="true"]')
    harness.navigate("/")

    # Click Browse Sets and verify. /sets carries no heading of its own,
    # so the tiles the index is made of are what says it arrived.
    harness.click_by_selector("a.lk[href='/sets']")
    harness.wait_for_visible(".trow a[href^='/sets/']")
    harness.navigate("/")

    # Click Set Value and verify
    harness.click_by_selector("a.lk[href='/set-value']")
    harness.wait_for_text("Set Value")
    harness.navigate("/")

    # --- Add Cards group ---

    # Photos
    harness.click_by_selector("a.lk[href='/upload']")
    harness.wait_for_visible("h1:has-text('Add photos')")
    harness.navigate("/")

    # Click Recent and verify
    harness.click_by_selector("a.lk[href='/recent']")
    harness.wait_for_text("Review")
    harness.navigate("/")

    # Click Corners and verify
    harness.click_by_selector("a.lk[href='/ingest-corners']")
    harness.wait_for_text("Corners")
    harness.navigate("/")

    # Click Manual ID and verify
    harness.click_by_selector("a.lk[href='/import?k=ids']")
    harness.wait_for_text("Add by number")
    harness.navigate("/")

    # Click Orders and verify
    harness.click_by_selector("a.lk[href='/import?k=order']")
    harness.wait_for_text("Import an order")
    harness.navigate("/")

    # Click CSV Import and verify
    harness.click_by_selector("a.lk[href='/import?k=list']")
    harness.wait_for_text("Import a card list")

    harness.screenshot("final_state")
