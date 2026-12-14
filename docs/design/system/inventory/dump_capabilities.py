"""Dump the capability surface the UI is designed against.

Writes capabilities.json: every MCP tool (module, name, description's first
sentence) and every HTML page route. The design inventory is built from this,
not from the pages, so the UI is checked against what the system can do.

Parses the source statically (no import), so it runs with a bare python3:

    python3 docs/design/system/inventory/dump_capabilities.py
"""

import ast
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[4]
PKG = ROOT / "mtg_collector"
OUT = pathlib.Path(__file__).with_name("capabilities.json")


def literal(node):
    try:
        return ast.literal_eval(node)
    except ValueError:
        return None


def first_sentence(text: str) -> str:
    text = " ".join(text.split())
    head, dot, _ = text.partition(". ")
    return head + dot.strip()


def tools():
    for path in sorted((PKG / "mcp_tools").glob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ToolSpec"
                    and len(node.args) >= 2):
                name, desc = literal(node.args[0]), literal(node.args[1])
                if isinstance(name, str):
                    yield {"module": path.stem, "name": name,
                           "summary": first_sentence(desc or "")}


def pages():
    tree = ast.parse((PKG / "cli" / "page_routes.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "PageRoute":
            path, template = literal(node.args[0]), literal(node.args[1])
            param = any(k.arg == "parametrized" and literal(k.value) for k in node.keywords)
            yield {"path": path + (":id" if param else ""), "template": template}


def main() -> None:
    data = {"tools": list(tools()), "pages": list(pages())}
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{len(data['tools'])} tools, {len(data['pages'])} pages -> {OUT}")


if __name__ == "__main__":
    main()
