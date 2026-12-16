"""
Hand-written implementation for homepage_price_source_setting.
Verifies TCGplayer and Card Kingdom reflect the saved state, toggle
independently, acknowledge the save, and persist across a reload.
"""


def steps(harness):
    harness.navigate("/")

    # Both sources are on by default
    harness.wait_for_visible("#price-sources [data-v='tcg'][aria-pressed='true']")
    harness.assert_visible("#price-sources [data-v='ck'][aria-pressed='true']")

    harness.click_by_selector("#price-sources [data-v='tcg']")
    harness.wait_for_visible(".toast")

    harness.navigate("/")
    harness.wait_for_visible("#price-sources [data-v='ck'][aria-pressed='true']")
    harness.assert_visible("#price-sources [data-v='tcg'][aria-pressed='false']")

    # Back on, then Card Kingdom off by itself
    harness.click_by_selector("#price-sources [data-v='tcg']")
    harness.wait_for_visible(".toast")
    harness.click_by_selector("#price-sources [data-v='ck']")
    harness.assert_visible("#price-sources [data-v='tcg'][aria-pressed='true']")
    harness.assert_visible("#price-sources [data-v='ck'][aria-pressed='false']")
    harness.wait_for_visible(".toast")

    harness.navigate("/")
    harness.wait_for_visible("#price-sources [data-v='tcg'][aria-pressed='true']")
    harness.assert_visible("#price-sources [data-v='ck'][aria-pressed='false']")

    harness.screenshot("final_state")
