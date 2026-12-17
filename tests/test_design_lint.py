"""No page or part of the design system writes a colour, type size or radius of its own."""

from pathlib import Path

import pytest

from tests.design_lint import covered, lint

STATIC = Path(__file__).resolve().parent.parent / "mtg_collector" / "static"

PAGE = """<!DOCTYPE html>
<link rel="stylesheet" href="/static/tokens.css">
<link rel="stylesheet" href="/static/page.css">
<link rel="stylesheet" href="/static/vendor/lib.css">
<style>
  .a { color: %(colour)s;
       font-size: %(size)s; border-radius: %(radius)s; }
</style>
<p style="color: %(colour)s; font: %(weight)s %(size)s/1.4 sans-serif;
          border-top-left-radius: %(radius)s">x</p>
<script src="page.js"></script>
"""
SHEET = """/* a sheet */
.b {
  border: 1px solid %(colour)s;
  font-size: %(size)s;
  border-radius: %(radius)s;
}
"""
SCRIPT = """// a script
const row = n => `<div
  style="color:%(colour)s; font-size:%(size)s; border-radius:%(radius)s">${n}</div>`;
"""
LITERALS = {"colour": "#e94560", "size": "13px", "radius": "6px", "weight": "600"}
VARIABLES = {
    "colour": "var(--accent)", "size": "var(--text-sm)", "radius": "var(--radius)", "weight": "var(--weight)",
}


def _tree(tmp_path, values, **extra):
    files = {
        "tokens.css": ":root { --accent: #8b7cff; --text-sm: 14px; --radius: 8px; }",
        "session-guard.js": "",
        "vendor/lib.css": ".v { color: red; border-radius: 3px; }",
        "old.html": '<style>.o { color: red }</style><link rel="stylesheet" href="old.css">',
        "old.css": ".o { color: #fff }",
        "page.html": PAGE % values,
        "page.css": SHEET % values,
        "page.js": SCRIPT % values,
        **extra,
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    return tmp_path


def _found(tmp_path):
    return {(f.file, f.line, f.literal) for f in lint(tmp_path)}


def test_each_literal_is_reported_by_file_and_line(tmp_path):
    assert _found(_tree(tmp_path, LITERALS)) == {
        # the <style> block
        ("page.html", 6, "#e94560"), ("page.html", 7, "13px"), ("page.html", 7, "6px"),
        # the style attribute
        ("page.html", 9, "#e94560"), ("page.html", 9, "13px"), ("page.html", 10, "6px"),
        # the stylesheet
        ("page.css", 3, "#e94560"), ("page.css", 4, "13px"), ("page.css", 5, "6px"),
        # the script's markup
        ("page.js", 3, "#e94560"), ("page.js", 3, "13px"), ("page.js", 3, "6px"),
    }


def test_a_failure_names_the_file_the_line_and_the_literal(tmp_path):
    assert "page.css:3: literal colour '#e94560'" in [str(f) for f in lint(_tree(tmp_path, LITERALS))]


def test_the_same_inputs_written_in_variables_pass(tmp_path):
    assert _found(_tree(tmp_path, VARIABLES)) == set()


@pytest.mark.parametrize("declaration", [
    "color: rgb(1 2 3)", "color: hsla(1, 2%, 3%, .5)", "color: rebeccapurple", "border: 1px solid Red",
    "background: linear-gradient(white, var(--bg))", "color: color-mix(in srgb, red 50%, var(--a))",
    "color: var(--missing, #fff)", "--brand: gold", "font-size: 120%", "font-size: small",
    "font-size: calc(10px + 2px)", "font-size: var(--missing, 14px)", "font: 600 1rem var(--font)",
    "border-radius: 50%", "border-radius: var(--radius) 4px", "border-bottom-right-radius: 2px",
])
def test_a_literal_is_refused(tmp_path, declaration):
    assert len(_found(_tree(tmp_path, VARIABLES, **{"page.css": f".x {{ {declaration} }}"}))) == 1


@pytest.mark.parametrize("css", [
    ".x { color: transparent; border-color: currentColor; background: inherit; }",
    ".x { color: color-mix(in srgb, var(--accent) 40%, transparent); }",
    ".x { width: 150px; height: 56px; gap: 3px; margin: 4px 0; line-height: 20px; }",
    ".x { border-radius: 0; } .y { border-radius: calc(var(--radius) - 2px) 0 0; }",
    ".x { font: inherit; } .y { font: var(--weight) var(--text-sm)/var(--leading) var(--font); }",
    ".x { font-size: calc(var(--text-sm) * 2); content: '#fff red'; }",
    "#add:hover, .red { background: url(#bad) var(--bg); animation-name: gold; }",
    "/* color: red; */ .x { font-weight: 600; white-space: nowrap; }",
])
def test_layout_and_variables_pass(tmp_path, css):
    assert _found(_tree(tmp_path, VARIABLES, **{"page.css": css})) == set()


@pytest.mark.parametrize("script, literals", [
    ("el.style.color = on ? 'red' : 'var(--text)';", {"red"}),
    ("el.style.borderRadius = '4px';", {"4px"}),
    ("el.style.borderRadius = r + 'px';", {"¤px"}),
    ("el.style['borderRadius'] = '4px';", {"4px"}),
    ("Object.assign(el.style, { background: 'red', 'font-size': '12px' });", {"red", "12px"}),
    ("el.style.cssText = 'display:none; font-size:12px';", {"12px"}),
    ("el.style.setProperty('border-radius', '4px');", {"4px"}),
    ("el.setAttribute('style', 'color: navy');", {"navy"}),
    ("el.setAttribute('fill', 'red');", {"red"}),
    ("const colour = '#e94560';", {"#e94560"}),
    ("ctx.fillStyle = 'white';", {"white"}),
    ("const chart = { borderRadius: 4 };", {"4"}),
    ("""h = '<i style="color:' + c + '; border-radius:2px">';""", {"2px"}),
    ("""h = '<i style="width:' + size(w, 2) + 'px;color:red">';""", {"red"}),
    ("""h = '<div style="' + 'font-size:12px' + '">';""", {"12px"}),
    ("""h = f('<b style="color: tan">') + `<i style="color:${c}` + ';border-radius:3px">';""", {"tan", "3px"}),
    ("""h = `<i style="border-radius:${r}px"></i>`;""", {"¤px"}),
    ("""h = '<svg><rect fill="red" stroke="none"/></svg>';""", {"red"}),
    ("s.textContent = `.x { color: red; }`;", {"red"}),
    ("""h = `<i style="color:${on ? "red" : "blue"}">`;""", {"red", "blue"}),
    ("""h = `<i style="font-size:${big ? '20px' : '12px'}">`;""", {"20px", "12px"}),
    ("""h = '<i style="color:' + (on ? 'red' : 'var(--ok)') + '">';""", {"red"}),
    ("""h = `<svg><rect fill="${c || 'red'}"/></svg>`;""", {"red"}),
    ("el.style.color = a\n  ? 'red'\n  : 'blue';", {"red", "blue"}),
    ("el.style.color = on ?\n  'red' :\n  'var(--ok)'\nrest();", {"red"}),
    ("el.style.setProperty('color', a\n  ? 'red'\n  : 'blue');", {"red", "blue"}),
    ("""h = "<i style=color:red>";""", {"red"}),
    ("""h = '<svg><rect fill=red stroke=none/></svg>';""", {"red"}),
])
def test_what_a_script_writes_is_read(tmp_path, script, literals):
    found = _found(_tree(tmp_path, VARIABLES, **{"page.js": script}))
    assert {literal for _, _, literal in found} == literals


def test_a_paint_attribute_in_a_page_is_read(tmp_path):
    page = (PAGE % VARIABLES) + '<svg>\n<rect fill="#fff" stroke="currentColor"/></svg>'
    assert _found(_tree(tmp_path, VARIABLES, **{"page.html": page})) == {("page.html", 13, "#fff")}


@pytest.mark.parametrize("script", [
    "el.style.display = 'none'; el.style.color = 'var(--ok)';",
    "const card = { name: 'Gold Red', rarity: 'common' }; // color: #fff",
    "document.querySelector('#add'); const re = /'#fff'/; const id = `#${n}`;",
    "el.innerHTML = `<i style=\"background:${c};width:var(--space-${n})\"></i>`;",
])
def test_data_in_a_script_passes(tmp_path, script):
    assert _found(_tree(tmp_path, VARIABLES, **{"page.js": script})) == set()


def test_what_a_covered_page_loads_is_covered_through_imports(tmp_path):
    tree = _tree(
        tmp_path, VARIABLES,
        **{"page.css": '@import "more.css";', "more.css": ".m { color: red }"},
    )
    assert _found(tree) == {("more.css", 1, "red")}


def test_the_tree_as_it_stands_passes():
    assert STATIC / "tokens.html" in covered(STATIC)
    assert STATIC / "theme.js" in covered(STATIC)
    assert {STATIC / "index.html", STATIC / "ingest_corners.html"} <= covered(STATIC)
    assert [str(f) for f in lint(STATIC)] == []


def test_only_a_shared_sheet_may_give_a_defined_token_a_fallback(tmp_path):
    sheet = ".a { color: var(--accent, #e94560);\n  font-size: var(--nope, 13px); border-radius: var(--radius, 6px) }"
    own = "<style>.b { color: var(--accent, #123456) }</style>"
    page = PAGE % VARIABLES + '<link rel="stylesheet" href="shared.css">' + own
    tree = _tree(tmp_path, VARIABLES, **{"page.html": page, "shared.css": sheet})
    assert _found(tree) == {("shared.css", 2, "13px"), ("page.html", page.count("\n") + 1, "#123456")}
