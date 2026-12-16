"""Serve the checked-out tree over fixture data and capture pages from it.

The `[shots]` argv of .spira/testenv.toml (`testenv shots`). Everything it needs is
in the test image: it makes a throwaway database from the test fixture plus
tests/fixtures/shots-seed.json (a deck and a cube; a capture of `/` alone is filled by
shots_home.py instead, and the Review page's addresses also get the photos of
shots_review.py), serves it with the tree's own
server (single-tenant mode: the one configured tenant, no production data), checks
every page answers 200, then runs $SHOTS_CAPTURE on Playwright's bundled node.
No network, podman or systemd.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "tests" / "fixtures" / "shots-seed.json"
FIXTURE = ROOT / "tests" / "fixtures" / "test-data.sqlite"
SERVER_WAIT_S = 120
sys.path.insert(0, str(ROOT))


def build_db(path: Path, pages: list[str] | None = None) -> None:
    """The database the captures are served from; `/` alone has its own figures."""
    from mtg_collector.db.models import (
        STATE_NAME_TO_ID,
        CollectionEntry,
        CollectionRepository,
        CubeRepository,
        Deck,
        DeckRepository,
    )
    from mtg_collector.db.schema import init_db

    shutil.copyfile(FIXTURE, path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    if pages == ["/"]:
        import shots_home  # beside this script
        shots_home.fill(conn)
        conn.commit()
        conn.close()
        return
    seed = json.loads(SEED.read_text())

    def printing(ref: str) -> sqlite3.Row:
        set_code, cn = ref.split("/")
        return conn.execute(
            "SELECT printing_id, oracle_id FROM printings WHERE set_code = ? AND collector_number = ?",
            (set_code, cn)).fetchone()

    copies = CollectionRepository(conn)
    copy_ids = {}
    for c in seed["copies"]:
        ref = f"{c['set']}/{c['cn']}"
        copy_ids[ref] = copies.add(CollectionEntry(
            id=None, printing_id=printing(ref)["printing_id"], finish=c["finish"]))

    d = seed["deck"]
    decks = DeckRepository(conn)
    deck_id = decks.add(Deck(id=None, name=d["name"], description=d["description"],
                             format=d["format"], state_id=STATE_NAME_TO_ID[d["state"]]))
    decks.add_cards(deck_id, [copy_ids[ref] for ref in d["cards"]])

    k = seed["cube"]
    cubes = CubeRepository(conn)
    cube_id = cubes.add({"name": k["name"], "description": k["description"]})
    cubes.set_list(cube_id, [
        {"oracle_id": printing(line["card"])["oracle_id"], "qty": line["qty"],
         "printing_id": printing(line["card"])["printing_id"]} for line in k["cards"]])
    if _review(pages):
        import shots_review  # beside this script
        shots_review.fill(conn)
    conn.commit()
    conn.close()


def _review(pages: list[str] | None) -> bool:
    import shots_review  # beside this script
    return any(path.split("?")[0] in shots_review.PAGES for path in pages or [])


def photos(db: Path, pages: list[str]):
    """The server's extra environment: a stand-in image store where photos are captured."""
    import shots_review  # beside this script
    return shots_review.photo_store(db) if _review(pages) else contextlib.nullcontext({})


def free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(base: str, server: subprocess.Popen) -> None:
    deadline = time.monotonic() + SERVER_WAIT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit(f"shots: the server exited {server.returncode} before it served")
        try:
            urllib.request.urlopen(base + "/", timeout=5).close()
            return
        except OSError:
            time.sleep(0.5)
    raise SystemExit("shots: the server did not answer in time")


def require_ok(base: str, pages: list[str]) -> None:
    """A 404 page screenshots fine, so say here which named page does not exist."""
    for path in pages:
        try:
            urllib.request.urlopen(base + path, timeout=60).close()
        except urllib.error.HTTPError as e:
            raise SystemExit(f"shots: {path} answered {e.code}")


@contextlib.contextmanager
def serve(work: Path, db: Path, pages: list[str]):
    """The tree's own server over `db`, once it answers; yields its address."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "MTGC_HOME": str(work), "MTGC_DB": str(db)}
    for var in ("MTGC_MULTITENANT", "MTGC_HTTP_PORT", "MTGC_SHARED_DB", "ANTHROPIC_API_KEY"):
        env.pop(var, None)
    with photos(db, pages) as store_env:
        server = subprocess.Popen(
            [sys.executable, "-m", "mtg_collector", "crack-pack-server",
             "--port", str(port), "--db", str(db)],
            cwd=ROOT, env={**env, **store_env}, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            wait_for(base, server)
            yield base
        finally:
            server.terminate()
            server.wait()


def main() -> int:
    pages = [w.split("=", 1)[1] for w in os.environ["SHOTS_PAGES"].split()]
    work = Path(tempfile.mkdtemp(prefix="shots-"))
    try:
        db = work / "collection.sqlite"
        build_db(db, pages)
        with serve(work, db, pages) as base:
            require_ok(base, pages)

            # The capture script imports `playwright`; the Python package ships the same
            # driver, so link it where node looks instead of installing a second runtime.
            import playwright
            driver = Path(playwright.__file__).parent / "driver"
            shots = work / "capture"
            (shots / "node_modules").mkdir(parents=True)
            (shots / "node_modules" / "playwright").symlink_to(driver / "package")
            script = shots / "shots-capture.mjs"
            shutil.copyfile(os.environ["SHOTS_CAPTURE"], script)
            return subprocess.run([str(driver / "node"), str(script)], cwd=shots,
                                  env={**os.environ, "SHOTS_BASE_URL": base}).returncode
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
