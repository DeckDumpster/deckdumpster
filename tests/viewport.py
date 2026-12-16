"""Resizing a page that redraws itself from script."""


def resize(page, width, height):
    """Change the viewport and wait until the page's own listeners have run.

    A `matchMedia` change or `resize` listener runs with the next rendered frame, which
    `set_viewport_size` does not wait for, so a read straight after it can see the old
    drawing. A frame callback runs after those listeners in the same frame.
    """
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => done()))")
