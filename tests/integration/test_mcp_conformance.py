"""dumpster-kit's own conformance suite against /mcp on a real listener (sp-oargj8).

Needs no container: the app is served here, over the fixture tenant, with the fake
issuer. It does need the kit's ``mcp-conformance`` binary on PATH, at the release
flake.nix pins (``deploy/runner-deps.sh`` installs it); without it this fails.
"""

import shutil
import socket
import subprocess
import threading
from pathlib import Path

from mtg_collector.cli.crack_pack_server import _new_listener
from tests import mcp_world
from tests.fake_oidc import FakeProvider
from tests.subprocess_run import DEFAULT_TIMEOUT

KEYWORDS = Path(__file__).resolve().parents[2] / "mtg_collector/search/search_keywords.json"


def test_the_kits_conformance_suite_passes(tmp_path, monkeypatch, migrated_fixture_db):
    binary = shutil.which("mcp-conformance")
    assert binary, "mcp-conformance is not on PATH: run bash deploy/runner-deps.sh"
    template_home = tmp_path / "template"
    template_home.mkdir()
    mcp_world.build_home(template_home, migrated_fixture_db)
    with FakeProvider() as provider:
        app = mcp_world.build_app(tmp_path / "home", monkeypatch, provider, template_home)
        # Listening before the server starts: an early request waits in the backlog.
        sock = socket.create_server(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        # The production listener's own configuration, lifespan included.
        server = _new_listener(app, port, host="127.0.0.1")
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            report = subprocess.run(
                [binary, "--url", f"http://127.0.0.1:{port}/mcp",
                 "--keywords", str(KEYWORDS), "--query", "t:creature",
                 "--authorization", f"Bearer {mcp_world.token_for(provider, 'alice')}"],
                capture_output=True, text=True, timeout=DEFAULT_TIMEOUT)
        finally:
            server.should_exit = True
            thread.join(DEFAULT_TIMEOUT)
            sock.close()
    assert report.returncode == 0, f"{report.stdout}{report.stderr}"
