"""Local design server for the UI rebuild: serves docs/design/ and accepts
inventory uploads.

    python3 docs/design/system/serve.py                       # http://127.0.0.1:8765/system/
    python3 docs/design/system/serve.py --host 192.168.x.y    # on that address, to open it from a phone

GET  serves files under docs/design/.
POST /system/inventory/census/<name>.json writes the body there. The census
script (inventory/census.js) runs on the live site and posts each page's
component census here, so CORS is open to that origin only.
"""

import http.server
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent  # docs/design
CENSUS = ROOT / "system" / "inventory" / "census"
STATIC = (ROOT.parent.parent / "mtg_collector" / "static").resolve()
ORIGIN = "https://magic.dumpster.cards"
NAME = re.compile(r"^/system/inventory/census/([a-z0-9-]+)\.json$")


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def translate_path(self, path):
        # /static/vendor/… serves the app's own vendored fonts (Mana, Keyrune), so mockups use the real art.
        if path.startswith("/static/vendor/"):
            rel = path.split("?", 1)[0][len("/static/"):]
            target = (STATIC / rel).resolve()
            if STATIC in target.parents:
                return str(target)
        return super().translate_path(path)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", ORIGIN)
        self.send_header("Access-Control-Allow-Headers", "content-type")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        m = NAME.match(self.path)
        if not m:
            self.send_error(404)
            return
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        CENSUS.mkdir(parents=True, exist_ok=True)
        (CENSUS / f"{m.group(1)}.json").write_bytes(body)
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Local design server.")
    ap.add_argument("--host", default="127.0.0.1", help="address to bind (default loopback)")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    print(f"http://{a.host}:{a.port}/system/", flush=True)
    http.server.ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
