"""
Hand-written implementation for sets_binder_promos_are_in_the_default_view.

de-epk: the header counted every printing in the set while the grid asked the
endpoint for `base,extended`, so the two disagreed by exactly the promos --
`hob` reported 321 printings and drew 320. Every section is a default now, so
the meter, the status line and the tiles on the page are one number.
"""

from urllib.parse import urlparse


def steps(harness):
    # start_page: /sets/mkm -- auto-navigated by test runner.
    harness.wait_for_visible(".bt", timeout=5_000)

    # Nothing was clicked to get here: promos are shown by default.
    assert urlparse(harness.page.url).query == "", (
        f"The default view named a filter in the URL: {harness.page.url}"
    )

    # The promos are a section of their own, below the base set.
    harness.assert_visible('.sec[data-group="promo"]')
    harness.assert_element_count('.sec[data-group="promo"] .bt', 10)

    # The reconciliation. The meter counts the set, so agreeing with the grid
    # is a statement about the default view. Only the denominator is the set;
    # the owned side is demo data.
    total = harness.page.inner_text(".meters .progress:last-child .num").split("/")[1].strip()
    assert total == "440", f"All-printings meter counts {total}, expected 440"
    harness.assert_element_count(".bt", 440)

    harness.screenshot("final_state")
