"""
Hand-written implementation for csv_import_parse_empty_input.

With nothing pasted there is nothing to read.
"""


def steps(harness):
    # start_page: /import?k=list (from the hint)
    harness.wait_for_visible("#text")
    harness.assert_visible("[data-act=read][disabled]")
    harness.assert_text_present("Paste a list or drop a file, then Read the list.")

    harness.screenshot("final_state")
