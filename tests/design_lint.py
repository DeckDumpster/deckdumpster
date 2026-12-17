"""The lint behind the design tokens: no literal colour, type size or radius outside them.

`lint(static_dir)` covers every page that loads `tokens.css`, and every stylesheet and
script of ours such a page loads; `tokens.css` and `vendor/` are outside it. Today's
pages do not load `tokens.css`, so each comes under the lint when it is rebuilt.

In the sheets and scripts shared with pages not yet rebuilt (`SHARED`), a `var()` fallback
for a token `tokens.css` defines is not reported: it never paints on a page that loads the
tokens, and is what the other pages show.

It reads stylesheets, `<style>` blocks, `style` attributes, and the markup and style
assignments that scripts write. `test_design_lint.py` runs it over the tree, so it runs
wherever the unit tier does (`deploy/ci.sh`).
"""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

TOKENS = "tokens.css"
#: Loaded into every document by `static_assets.AssetHasher.rewrite`, not by its markup.
INJECTED = "session-guard.js"
#: A page fetches these as text to hand to another site (a bookmarklet); they never run or
#: paint on ours, where alone the tokens exist.
RUNS_ELSEWHERE = {"tcg-batched-entry.js"}

NAMED_COLOURS = frozenset("""
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue
blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk
crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki
darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue
dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite
gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen
lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen
magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen
mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream
mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum
powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown
seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen
steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow
yellowgreen
""".split())

#: Properties whose words can name a colour. Elsewhere `tan` or `gold` is a plain identifier.
COLOUR_PROPERTY = re.compile(
    r"^(color|fill|stroke|filter|-webkit-text-stroke)$|color$|^(background|border|outline|box-shadow|"
    r"text-shadow|text-decoration|column-rule|scrollbar|mask)(?!.*radius)"
)
HEX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])")
COLOUR_FUNCTION = re.compile(r"(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^()]*\)?", re.I)
WORD = re.compile(r"(?<![\w#.-])[a-zA-Z]+(?![\w(-])")

#: Loaded by rebuilt pages and by pages that load no tokens.
SHARED = {"shared.css", "site-header.css", "shared.js", "card-entry.css"}
#: `var(--name, fallback)`, the fallback holding no function of its own.
_FALLBACK = re.compile(r"var\(\s*(--[\w-]+)\s*,[^()]*\)")
#: A value the script computes (`${...}`): allowed alone, not with a unit of its own.
HOLE = "¤"
#: SVG and HTML attributes that paint without CSS.
PAINT = ("fill", "stroke", "stop-color", "flood-color", "lighting-color", "color", "bgcolor")
KEYWORDS = frozenset({"inherit", "initial", "unset", "revert", HOLE, "V"})
SIZE_TOKEN = re.compile(
    rf"^-?(?:\d*\.?\d+|{HOLE})(?:px|rem|em|ex|ch|pt|pc|%|vw|vh|vmin|vmax|cm|mm|in|q|lh|rlh|cqw|cqi)$"
    r"|^(?:xx-small|x-small|small|medium|large|x-large|xx-large|xxx-large|smaller|larger)$",
    re.I,
)


@dataclass(frozen=True, order=True)
class Finding:
    file: str
    line: int
    kind: str
    literal: str

    def __str__(self):
        return f"{self.file}:{self.line}: literal {self.kind} {self.literal!r}"


def lint(static_dir: Path) -> list[Finding]:
    """Every literal in every file the lint covers, in file and line order."""
    findings = set()
    tokens = static_dir / TOKENS
    defined = set(re.findall(r"(--[\w-]+)\s*:", _blank_comments(tokens.read_text()))) if tokens.exists() else set()
    for path in sorted(covered(static_dir)):
        name = path.relative_to(static_dir).as_posix()
        text = path.read_text(encoding="utf-8-sig")
        if name in SHARED:
            text = _FALLBACK.sub(
                lambda m: f"var({m[1]}{chr(10) * m[0].count(chr(10))})" if m[1] in defined else m[0], text)
        for line, kind, literal in _READERS[path.suffix](text):
            findings.add(Finding(name, line, kind, literal))
    return sorted(findings)


def covered(static_dir: Path) -> set[Path]:
    """The pages that load `tokens.css` and what they load, less tokens and vendored files."""
    static_dir = static_dir.resolve()
    tokens = static_dir / TOKENS
    files = set()
    for page in static_dir.rglob("*.html"):
        if page.is_relative_to(static_dir / "vendor"):
            continue
        loaded = _closure(static_dir, page)
        if tokens in loaded:
            files |= loaded | {static_dir / INJECTED}
    return {f for f in files
            if f != tokens and f.name not in RUNS_ELSEWHERE and not f.is_relative_to(static_dir / "vendor")}


def _closure(static_dir: Path, page: Path) -> set[Path]:
    seen, todo = set(), [page]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        if path.is_relative_to(static_dir / "vendor"):
            continue
        for ref in _references(path.suffix, path.read_text(encoding="utf-8-sig")):
            url = ref.split("?")[0].split("#")[0]
            if re.match(r"^([a-z][a-z0-9+.-]*:)?//", url, re.I):
                continue
            if url.startswith("/static/"):
                todo.append(static_dir / url[len("/static/"):])
            elif not url.startswith("/"):
                # A script's relative URL resolves against the page, a stylesheet's against itself.
                base = path.parent if path.suffix == ".css" else page.parent
                todo.append((base / url).resolve())
    return seen


def _references(suffix: str, text: str) -> list[str]:
    """The stylesheets and scripts a file loads."""
    if suffix == ".html":
        parsed = _Page(text)
        inline = [r for _, script in parsed.scripts for r in _references(".js", script)]
        styled = [r for _, style in parsed.styles for r in _references(".css", style)]
        return parsed.loads + inline + styled
    if suffix == ".css":
        return re.findall(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)""", _blank_comments(text))
    code, strings = _tokenize_js(text)
    refs = [s for _, s in strings if re.fullmatch(r"/static/[\w./-]+\.(?:js|css)", s)]
    for match in re.finditer(r"\b(?:import|from)\s*\(?\s*§(\d+)§", code):
        refs.append(strings[int(match[1])][1])
    return refs


class _Page(HTMLParser):
    """A page's style blocks, style attributes and scripts, each with the line it starts on."""

    def __init__(self, text: str):
        super().__init__()
        self.loads, self.styles, self.attributes, self.scripts = [], [], [], []
        self.paints = []
        self._inside = None
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        line = self.getpos()[0]
        if tag == "link" and "stylesheet" in (a.get("rel") or "").lower().split() and a.get("href"):
            self.loads.append(a["href"])
        if tag == "script" and a.get("src"):
            self.loads.append(a["src"])
        for name, value in a.items():
            if value and (name == "style" or name in PAINT):
                raw = self.get_starttag_text()
                at = re.search(rf"\s{name}\s*=", raw, re.I)
                where = line + raw[: at.end()].count("\n")
                if name == "style":
                    self.attributes.append((where, value))
                else:
                    self.paints.append((where, name, value))
        if tag in ("style", "script"):
            self._inside = tag

    def handle_endtag(self, tag):
        if tag == self._inside:
            self._inside = None

    def handle_data(self, data):
        if self._inside == "style":
            self.styles.append((self.getpos()[0], data))
        elif self._inside == "script":
            self.scripts.append((self.getpos()[0], data))


# ── CSS ─────────────────────────────────────────────────────────────────────


def _blank(match: re.Match) -> str:
    return "\n" * match[0].count("\n") or " "


def _blank_comments(css: str) -> str:
    return re.sub(r"/\*.*?(\*/|$)", _blank, css, flags=re.S)


def _css(text: str, first_line: int = 1):
    """(line, kind, literal) for each declaration in a stylesheet or a `style` value."""
    css = _blank_comments(text)
    # A string or a url() is not a colour, and may hold the `;` and `{` that delimit.
    css = re.sub(r"""url\(\s*(?:"[^"]*"|'[^']*'|[^)]*)\)""", _blank, css)
    css = re.sub(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""", _blank, css)
    for match in re.finditer(r"([^{};]*)([{};]|$)", css):
        if match[2] == "{":
            continue  # a selector or an at-rule's prelude
        declaration = re.match(r"\s*(--[\w-]+|-?[a-zA-Z][\w-]*)\s*:(.*)", match[1], re.S)
        if not declaration:
            continue
        line = first_line + css.count("\n", 0, match.start(1) + declaration.start(2))
        for offset, kind, literal in _value(declaration[1], declaration[2]):
            yield line + declaration[2].count("\n", 0, offset), kind, literal


def _value(prop: str, value: str):
    """(offset, kind, literal) for one property's value."""
    custom = prop.startswith("--")
    prop = prop if custom else prop.lower()
    value = value.replace("!important", "")
    bare = re.sub(r"--[\w-]+", lambda m: " " * len(m[0]), value)
    for match in HEX.finditer(bare):
        yield match.start(), "colour", match[0]
    for match in COLOUR_FUNCTION.finditer(bare):
        yield match.start(), "colour", match[0]
    if custom or COLOUR_PROPERTY.search(prop):
        for match in WORD.finditer(bare):
            if match[0].lower() in NAMED_COLOURS:
                yield match.start(), "colour", match[0]

    radius = (custom and "radius" in prop) or re.fullmatch(r"(-\w+-)?border(-\w+){0,2}-radius", prop)
    size = prop == "font-size" or (custom and re.match(r"--(font-size|text-(xs|sm|md|lg|xl|2xl))\b", prop))
    if radius or size or prop == "font":
        yield from _lengths(value, "radius" if radius else "type size", shorthand=prop == "font")


def _lengths(value: str, kind: str, *, shorthand: bool):
    rest = value
    while True:
        reduced = re.sub(rf"var\(\s*--[\w{HOLE}-]+\s*\)", "V", rest)  # --text-${{n}} names a token
        reduced = re.sub(rf"var\(\s*--[\w{HOLE}-]+\s*,([^()]*)\)", r"V \1", reduced)
        # calc() on a variable is the variable's business; calc() on literals is a literal.
        reduced = re.sub(r"calc\(([^()]*)\)", lambda m: "V" if "V" in m[1] else f"calc[{m[1]}]", reduced)
        if reduced == rest:
            break
        rest = reduced
    if shorthand:
        rest = re.sub(r"/\s*[^\s,]+", "", rest)  # line height
        literals = [t for t in re.split(r"[\s,()]+", rest) if SIZE_TOKEN.match(t)]
    else:
        allowed = KEYWORDS | ({"0", "0px"} if kind == "radius" else set())
        literals = [t for t in re.split(r"[\s/]+", rest) if t and t not in allowed]
        if any(t.startswith("calc[") or "(" in t for t in literals):
            literals = [" ".join(value.split())]
    for literal in literals:
        yield max(value.find(literal), 0), kind, literal


# ── scripts ─────────────────────────────────────────────────────────────────

_REGEX_MAY_FOLLOW = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%<>^~}]|\b(?:return|typeof|case|in|of))\s*$")


def _tokenize_js(text: str) -> tuple[str, list[tuple[int, str]]]:
    """The code with each string literal replaced by `§n§` and comments blanked, and the strings.

    A template literal's `${...}` reads as `¤` in its string; the code inside it follows.
    """
    strings: list[tuple[int, str]] = []
    code: list[str] = []

    def line_at(i):
        return text.count("\n", 0, i) + 1

    def scan(i, closing):
        depth = 0
        while i < len(text):
            c = text[i]
            if c == closing and depth == 0:
                return i + 1
            if text.startswith("//", i):
                end = text.find("\n", i)
                i = len(text) if end < 0 else end
            elif text.startswith("/*", i):
                end = text.find("*/", i + 2)
                end = len(text) if end < 0 else end + 2
                code.append("\n" * text.count("\n", i, end) or " ")
                i = end
            elif c in "\"'":
                match = re.compile(rf"{c}((?:\\.|[^{c}\\\n])*){c}?", re.S).match(text, i)
                code.append(f"§{len(strings)}§")
                strings.append((line_at(i), match[1].replace("\\" + c, c)))
                i = match.end()
            elif c == "`":
                i = template(i)
            elif c == "/" and _REGEX_MAY_FOLLOW.search("".join(code[-12:])):
                match = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*").match(text, i)
                code.append("R" if match else c)
                i = match.end() if match else i + 1
            else:
                depth += {"{": 1, "}": -1}.get(c, 0)
                code.append(c)
                i += 1
        return i

    def template(start):
        index = len(strings)
        strings.append((line_at(start), ""))
        code.append(f"§{index}§")
        parts, i = [], start + 1
        while i < len(text) and text[i] != "`":
            if text[i] == "\\":
                parts.append(text[i + 1] if text[i + 1] in "`\"'$" else text[i : i + 2])
                i += 2
            elif text.startswith("${", i):
                code.append(" (")
                end = scan(i + 2, "}")
                code.append(") ")
                parts.append(HOLE + "\n" * text.count("\n", i, end))
                i = end
            else:
                parts.append(text[i])
                i += 1
        strings[index] = (line_at(start), "".join(parts))
        return i + 1

    scan(0, None)
    return "".join(code), strings


def _operand(code: str, at: int) -> int:
    """Where the name, call, index or parenthesised expression starting at `at` ends."""
    depth, i = 0, at
    while i < len(code):
        c = code[i]
        if c in "([":
            depth += 1
        elif c in ")]":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and not (c.isalnum() or c in "_$."):
            break
        i += 1
    return i


def _choices(code: str, start: int, end: int, strings: list) -> list[str]:
    """The strings `code[start:end]` can evaluate to: ternary arms and `||` fallbacks.

    A string compared against, or handed to a call, is a key rather than a value.
    """
    found = []
    for match in re.compile(r"§(\d+)§").finditer(code, start, end):
        before = code[start : match.start()].rstrip()
        chosen = not before.strip(" (") and not re.search(r"[\w$]\s*\(", before)
        chosen = chosen or re.search(r"(?:[?:]|\|\||&&)[\s(]*$", before)
        if chosen and not re.match(r"\s*[=!]=", code[match.end() : end]):
            found.append(strings[int(match[1])][1])
    return found


def _concatenations(code: str, strings: list):
    """Each run of `'…' + x + '…'` as one string, a hole for each part that is not a literal.

    Yields (position in the code, the joined string, the line of each offset in it, and for
    each hole that chooses among strings its offset and those strings).
    """
    literal = re.compile(r"§(\d+)§")
    absorbed = set()
    for first in literal.finditer(code):
        if first.start() in absorbed:
            continue
        leading = HOLE if code[: first.start()].rstrip().endswith("+") else ""
        parts, lines, holes = [leading], [], []
        match, at = first, first.start()
        while True:
            if match:
                absorbed.add(match.start())
                line, string = strings[int(match[1])]
                offset = sum(map(len, parts))
                lines.append((offset, line))
                parts.append(string)
                at = match.end()
                # A template's `${...}` code follows its placeholder, one group per hole.
                marks = (offset + i for i, c in enumerate(string) if c == HOLE)
                while (group := re.compile(r"\s*\(").match(code, at)) is not None:
                    at = _operand(code, group.end() - 1)
                    holes.append((next(marks, None), _choices(code, group.end(), at - 1, strings)))
            plus = re.compile(r"\s*\+(?![+=])\s*").match(code, at)
            if not plus:
                break
            match = literal.match(code, plus.end())
            if not match:
                at = _operand(code, plus.end())
                if at == plus.end():
                    break
                holes.append((sum(map(len, parts)), _choices(code, plus.end(), at, strings)))
                parts.append(HOLE)
        yield first.start(), "".join(parts), lines, [(o, c) for o, c in holes if o is not None and c]


def _variants(joined: str, lines: list, holes: list):
    """The string as written, then with each choice of each hole filled in."""
    yield joined, lines
    for offset, choices in holes:
        for choice in choices:
            grown = len(choice) - 1
            yield (
                joined[:offset] + choice + joined[offset + 1 :],
                [(s + grown if s > offset else s, n) for s, n in lines],
            )


def _statement_end(code: str, at: int) -> int:
    """Where the expression starting at `at` ends, following it across lines."""
    depth = 0
    for i in range(at, len(code)):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return i
            depth -= 1
        elif depth == 0 and c == ";":
            return i
        elif depth == 0 and c == "\n":
            before, after = code[at:i].rstrip(), code[i:].lstrip()
            if before and not before.endswith(tuple("?:+|&=,")) and not after.startswith(tuple("?:+|&.")):
                return i
    return len(code)


def _line_of(joined: str, lines: list, offset: int) -> int:
    start, line = max((s, n) for s, n in lines if s <= offset or s == lines[0][0])
    return line + joined.count("\n", start, offset)


def _attribute(name: str) -> str:
    """`name="value"`, `name='value'` or `name=value`; the value is group 2 or 3."""
    return rf"""(?<![\w-]){name}\s*=\s*(?:(["'])(.*?)(?:\1|$)|([^\s"'=<>`]+))"""


def _markup(joined: str, lines: list):
    """(line in the script, kind, literal) for the markup or stylesheet one string holds."""

    def at(offset):
        return _line_of(joined, lines, offset)

    blocks = []
    for match in re.finditer(r"<style([^>]*)>(.*?)(?:</style>|$)", joined, re.S):
        blocks.append((match.start(2), match[2]))
    for match in re.finditer(_attribute("style"), joined, re.S):
        if match[1] or joined.rfind("<", 0, match.start()) > joined.rfind(">", 0, match.start()):
            group = 2 if match[1] else 3
            blocks.append((match.start(group), match[group]))
    if re.match(r"""\s*[.#:@*\w\s,>+~\-\[\]="'()]*\{[^{}]*[\w-]\s*:[^{}]*\}""", joined):
        blocks.append((0, joined))
    for start, css in blocks:
        for line, kind, literal in _css(css):
            yield at(start) + line - 1, kind, literal
    for tag in re.finditer(r"<[a-zA-Z][^<>]*", joined):
        for name in PAINT:
            for match in re.finditer(rf"\s{_attribute(name)}", tag[0]):
                group = 2 if match[1] else 3
                yield from _assigned(name, match[group], at(tag.start() + match.start(group)))


def _js(text: str, first_line: int = 1):
    """(line, kind, literal) for the styling a script writes."""
    code, strings = _tokenize_js(text)

    for index, (line, string) in enumerate(strings):
        # A string that is nothing but a colour is one, wherever it ends up.
        whole = string.strip()
        selector = re.search(rf"(?:querySelector(?:All)?|closest|matches|\$)\(\s*§{index}§", code)
        if not selector and (HEX.fullmatch(whole) or COLOUR_FUNCTION.fullmatch(whole)):
            yield first_line + line - 1, "colour", whole

    chains = list(_concatenations(code, strings))
    for _, joined, lines, holes in chains:
        for variant, starts in _variants(joined, lines, holes):
            for offset_line, kind, literal in _markup(variant, starts):
                yield first_line + offset_line - 1, kind, literal

    def written(prop, start, end):
        """The values a statement's right-hand side can write to `prop`."""
        for position, joined, lines, _ in chains:
            if start <= position < end:
                yield from _assigned(prop, joined, first_line + lines[0][1] - 1)

    def kebab(name):
        return re.sub(r"[A-Z]", lambda m: "-" + m[0].lower(), name)

    # `el.style.x = …`, `el.style['x'] = …`, `Object.assign(el.style, …)`, `setProperty`,
    # `setAttribute('style', …)`, and the same names as object keys or variables (a chart's
    # `color`, a canvas's `fillStyle`).
    for match in re.finditer(r"\.style(?:\.(\w+)|\[\s*§(\d+)§\s*\])\s*\+?=(?!=)\s*", code):
        prop = match[1] or strings[int(match[2])][1]
        yield from written(kebab(prop), match.end(), _statement_end(code, match.end()))
    for match in re.finditer(r"Object\.assign\(\s*[\w$.]*\.style\s*,\s*\{([^{}]*)\}", code):
        for entry in re.finditer(r"(?:(\w+)|§(\d+)§)\s*:\s*([^,]*)", match[1]):
            prop = entry[1] or strings[int(entry[2])][1]
            start = match.start(1)
            yield from written(kebab(prop), start + entry.start(3), start + entry.end(3))
    for match in re.finditer(r"\.(setProperty|setAttribute)\(\s*§(\d+)§\s*,\s*", code):
        name = strings[int(match[2])][1]
        start, end = match.end(), _statement_end(code, match.end())
        if match[1] == "setProperty":
            yield from written(name, start, end)
        elif name == "style":
            yield from written("css-text", start, end)
        elif name in PAINT:
            yield from written(name, start, end)
    named = re.compile(
        r"(?<!\.style\.)\b(\w*[cC]olor|fillStyle|strokeStyle|fontSize|borderRadius|font)\s*[:=](?!=)\s*"
        r"(?:§(\d+)§|(\d*\.?\d+)\b)"
    )
    for match in named.finditer(code):
        name = match[1]
        prop = {"fontSize": "font-size", "borderRadius": "border-radius", "font": "font"}.get(name, "color")
        if match[2] is not None:
            yield from written(prop, match.start(2) - 1, match.start(2))
        elif prop in ("font-size", "border-radius") and float(match[3]) != 0:
            line = first_line + code.count("\n", 0, match.start())
            yield line, "radius" if prop == "border-radius" else "type size", match[3]


def _assigned(prop: str, value: str, line: int):
    if prop == "css-text":
        for offset_line, kind, literal in _css(value):
            yield line + offset_line - 1, kind, literal
        return
    for _, kind, literal in _value(prop, value):
        yield line, kind, literal


# ── pages ───────────────────────────────────────────────────────────────────


def _html(text: str):
    page = _Page(text)
    for line, style in page.styles:
        yield from _css(style, line)
    for line, style in page.attributes:
        yield from _css(style, line)
    for line, name, value in page.paints:
        yield from _assigned(name, value, line)
    for line, script in page.scripts:
        yield from _js(script, line)


_READERS = {".html": _html, ".css": _css, ".js": _js}
