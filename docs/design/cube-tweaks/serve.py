"""Local mock server for the cube page tweaks: the branch's own static files, with the API
answered from snapshots of production taken in the browser.

    python3 docs/design/cube-tweaks/serve.py                      # http://127.0.0.1:8766/cubes/1
    python3 docs/design/cube-tweaks/serve.py --host 192.168.x.y   # to open it from a phone

GET  /cubes/<id>              serves mtg_collector/static/cube.html, as the app routes it.
GET  /static/...              serves mtg_collector/static/ from this checkout.
GET  /api/cubes/<id>          serves data/cube-<id>.json, with any holds made since the server started.
POST /api/cubes/<id>/hold     moves the named free copies to held, in memory only: a restart forgets.
GET  /api/card/by-set-cn      serves data/card-<set>-<cn>.json, else {}.
POST /__snap/<name>.json      writes the body to data/<name>.json. A snippet run on the live
                              site posts its own API answers here, so CORS is open to it only.
POST /__bundle                a form post (field "bundle": a JSON object of name -> answer)
                              writes each answer to data/<name>.json. Chrome holds a fetch from the
                              live site to a local address behind a permission prompt; a top-level
                              form post is not held.
"""

import http.server
import json
import pathlib
import re
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "data"
STATIC = (HERE.parent.parent.parent / "mtg_collector" / "static").resolve()
ORIGIN = "https://magic.dumpster.cards"
SNAP = re.compile(r"^/__snap/([a-z0-9-]+)\.json$")
SAFE = re.compile(r"^[a-z0-9-]+$")


CUBES = {}


def cube(cube_id):
    if cube_id not in CUBES:
        path = DATA / f"cube-{cube_id}.json"
        CUBES[cube_id] = json.loads(path.read_text()) if path.exists() else {}
    return CUBES[cube_id]


def hold(cube_id, copy_ids):
    """What the server's hold does to the answer: each named free copy leaves the line's free
    list for its held list, and the line's counts follow."""
    wanted = set(copy_ids)
    for line in cube(cube_id).get("lines", []):
        moving = [c for c in line.get("free") or [] if c["copy_id"] in wanted]
        if not moving:
            continue
        line["free"] = [c for c in line["free"] if c["copy_id"] not in wanted]
        line["held"] = line.get("held", []) + moving
        n = line["counts"]
        n["held"] += len(moving)
        n["free"] -= len(moving)
        n["short"] = max(0, n["short"] - len(moving))
    return cube(cube_id)


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(STATIC), **kw)

    def send_json(self, path):
        self.send_body(path.read_bytes() if path and path.exists() else b"{}")

    def send_body(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if m := re.match(r"^/cubes/(\d+)/?$", url.path):
            self.path = "/cube.html"
        elif url.path.startswith("/static/"):
            self.path = url.path[len("/static"):]
        elif m := re.match(r"^/api/cubes/(\d+)$", url.path):
            return self.send_body(json.dumps(cube(m.group(1))).encode())
        elif url.path == "/api/card/by-set-cn":
            q = urllib.parse.parse_qs(url.query)
            name = f"card-{q.get('set', [''])[0]}-{q.get('cn', [''])[0]}".lower()
            return self.send_json(DATA / f"{name}.json" if SAFE.match(name) else None)
        elif url.path.startswith("/api/"):
            return self.send_json(None)
        return super().do_GET()

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", ORIGIN)
        self.send_header("Access-Control-Allow-Headers", "content-type")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        if m := re.match(r"^/api/cubes/(\d+)/hold$", self.path):
            ids = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))["copy_ids"]
            return self.send_body(json.dumps(hold(m.group(1), ids)).encode())
        if self.path == "/__bundle":
            raw = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
            bundle = json.loads(urllib.parse.parse_qs(raw)["bundle"][0])
            DATA.mkdir(parents=True, exist_ok=True)
            for name, answer in bundle.items():
                if SAFE.match(name):
                    (DATA / f"{name}.json").write_text(json.dumps(answer))
            body = f"wrote {len(bundle)} snapshots".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body)
            return
        m = SNAP.match(self.path)
        if not m:
            self.send_error(404)
            return
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        json.loads(body)  # refuse anything that is not JSON
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / f"{m.group(1)}.json").write_bytes(body)
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)
    a = p.parse_args()
    print(f"http://{a.host}:{a.port}/cubes/1")
    http.server.ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
