"""TEMPORARY: replay the card page scenarios against a demo server. Not to be kept."""
import importlib.util, os, shutil, socket, subprocess, sys, time, urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from tests.ui.generator import _load_hints
from tests.ui.replay import ReplayHarness

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "tests" / "ui"
NAMES = sorted(p.stem for p in (UI / "implementations").glob("card_detail_*.py")) + ["deck_detail_card_links_to_card_page"]


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    home = tmp_path_factory.mktemp("demo")
    env = {**os.environ, "MTGC_HOME": str(home), "MTGC_DB": str(home / "collection.sqlite")}
    for v in ("MTGC_SHARED_DB", "MTGC_MULTITENANT", "MTGC_HTTP_PORT", "ANTHROPIC_API_KEY"):
        env.pop(v, None)
    r = subprocess.run([sys.executable, "-m", "mtg_collector", "setup", "--from-fixture",
                        str(ROOT / "tests/fixtures/test-data.sqlite")], env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    seed = ("import os\nfrom mtg_collector.tenancy import images\nimages.put = lambda *a, **k: None\n"
            "import mtg_collector.cli.crack_pack_server as cps\ncps._process_image_background = lambda *a, **k: None\n"
            "from mtg_collector.db.connection import get_connection\nfrom mtg_collector.db.schema import init_db\n"
            "from mtg_collector.cli.demo_data import load_demo_data\n"
            "c = get_connection(os.environ['MTGC_DB'])\ninit_db(c)\nassert load_demo_data(c)\nc.commit()\n")
    r = subprocess.run([sys.executable, "-c", seed], env=env, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    return home


@pytest.mark.parametrize("name", NAMES)
def test_replay(name, demo, tmp_path):
    db = tmp_path / "collection.sqlite"
    shutil.copyfile(demo / "collection.sqlite", db)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "MTGC_HOME": str(tmp_path), "MTGC_DB": str(db)}
    for v in ("MTGC_SHARED_DB", "MTGC_MULTITENANT", "MTGC_HTTP_PORT", "ANTHROPIC_API_KEY"):
        env.pop(v, None)
    server = subprocess.Popen([sys.executable, "-m", "mtg_collector", "crack-pack-server", "--port", str(port), "--db", str(db)],
                              env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "/", timeout=5).close()
                break
            except OSError:
                time.sleep(0.3)
        spec = importlib.util.spec_from_file_location(name, UI / "implementations" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            h = ReplayHarness(page, base, tmp_path, name)
            h.db_exec = lambda script: subprocess.run(
                [sys.executable, "-c", script], env={**os.environ, "MTGC_SHARED_DB": str(db)}, check=True)
            h.navigate((_load_hints(UI / "intents" / f"{name}.yaml") or {}).get("start_page") or "/")
            mod.steps(h)
            assert not errors, errors
            browser.close()
    finally:
        server.terminate()
        server.wait()
