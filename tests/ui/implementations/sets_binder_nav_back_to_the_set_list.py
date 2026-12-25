"""
Hand-written implementation for sets_binder_nav_back_to_the_set_list.

Clicks Sets in the site bar on one set's binder page and checks it lands on the set
list — the page, not just the address.
"""

from urllib.parse import urlparse


def steps(harness):
    harness.wait_for_visible(".bt", timeout=5_000)
    harness.click_by_selector(".site nav a[href='/sets']")
    harness.wait_for_visible(".trow a[href^='/sets/']", timeout=5_000)
    landed = urlparse(harness.page.url)
    assert landed.path == "/sets", f"Sets landed on {harness.page.url}"
