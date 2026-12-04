"""
Hand-written implementation for collection_wishlist_panel.

Opens the wishlist panel from the More menu, verifies entries are shown,
removes one entry, and closes the panel via the backdrop.
"""

from urllib.parse import quote, unquote, urlsplit

MASS_ENTRY = "https://www.tcgplayer.com/massentry?productline=Magic&c="


def steps(harness):
    # Two entries for one card in one set (different collector numbers), and one more
    # card whose name carries two faces.
    for name, cn in (("Central Elevator", "44"), ("Central Elevator", "336"), ("Bottomless Pool", "43")):
        added = harness.page.request.post(
            harness.base_url + "/api/wishlist",
            data={"name": name, "set_code": "dsk", "collector_number": cn},
        )
        assert added.ok, added.text()

    # Navigate to Collection page
    harness.navigate("/collection")
    harness.wait_for_visible(".collection-table", timeout=5_000)

    # Open the more menu and click Wishlist
    harness.click_by_selector("#more-menu-btn")
    harness.click_by_selector("#wishlist-toggle-btn")

    # Wait for the wishlist panel to slide in
    harness.wait_for_visible("#wishlist-panel")
    harness.assert_text_present("Disruptor Flute")
    harness.screenshot("wishlist_open")

    # Copy for TCG opens Mass Entry with the wishlist already in the box. The popup is
    # answered here, so nothing reaches tcgplayer.com.
    harness.page.context.route(
        "https://www.tcgplayer.com/**",
        lambda route: route.fulfill(status=200, content_type="text/html", body="<title>stub</title>"),
    )
    entries = harness.page.evaluate(
        "fetch('/api/wishlist?fulfilled=false').then(r => r.json())"
    )
    # One line per (front face, set), count as quantity, no collector number.
    counts = {}
    for e in sorted(entries, key=lambda e: e["id"]):
        line = e["name"].split(" // ")[0]
        if e.get("set_code"):
            line += f" [{e['set_code'].upper()}]"
        counts[line] = counts.get(line, 0) + 1
    lines = [f"{n} {line}" for line, n in counts.items()]
    assert "2 Central Elevator [DSK]" in lines, lines
    assert "1 Bottomless Pool [DSK]" in lines, lines
    with harness.page.context.expect_page() as opened:
        harness.click_by_selector("#wl-copy-tcg")
    expected = MASS_ENTRY + "||".join(quote(line, safe="!'()*~") for line in lines)
    assert opened.value.url == expected, (opened.value.url, expected)
    sent = unquote(opened.value.url[len(MASS_ENTRY):]).split("||")
    assert sent.count("2 Central Elevator [DSK]") == 1, sent
    assert "1 Bottomless Pool [DSK]" in sent, sent
    assert not any("//" in l or ("]" in l and not l.endswith("]")) for l in sent), sent
    opened.value.close()
    # A wishlist too long for one link opens as several parts, each within TCGplayer's
    # 8,192 bytes of path and query. Every line holds an apostrophe (3 bytes sent).
    long_lines = [f"Urza's Saga number {i:03d}" for i in range(400)]
    harness.page.evaluate(
        """lines => {
          window.__savedWishlist = wishlistMap;
          wishlistMap = {};
          lines.forEach((n, i) => { wishlistMap[i + 1] = {id: i + 1, name: n}; });
        }""",
        long_lines,
    )
    first_urls = []
    try:
        with harness.page.context.expect_page() as first:
            harness.click_by_selector("#wl-copy-tcg")
        first_urls.append(first.value.url)
        first.value.close()
        extra = harness.page.locator("#wl-tcg-parts a")
        for i in range(1, extra.count()):
            with harness.page.context.expect_page() as part:
                extra.nth(i).click()
            first_urls.append(part.value.url)
            part.value.close()
    finally:
        harness.page.evaluate("wishlistMap = window.__savedWishlist")
    assert len(first_urls) > 1, first_urls
    got = []
    for url in first_urls:
        u = urlsplit(url)
        assert len((u.path + "?" + u.query).encode()) <= 8192, len(u.path + u.query)
        got += [unquote(x) for x in u.query.split("&c=", 1)[1].split("||")]
    assert got == [f"1 {n}" for n in long_lines], got[:3]

    href = harness.page.get_attribute("#wl-batched-entry", "href")
    assert href.startswith("javascript:") and "__mtgMassEntry" in unquote(href), href[:80]

    # Remove the first wishlist entry
    harness.click_by_selector(".wl-remove")

    # Close panel via backdrop
    harness.click_by_selector("#wishlist-backdrop")
    harness.wait_for_hidden("#wishlist-panel.open")

    harness.screenshot("final_state")
