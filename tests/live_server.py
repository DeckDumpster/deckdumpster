"""The app on a real socket, for tests that need one: the listener the command builds."""

import contextlib
import socket
import threading
from pathlib import Path
from types import SimpleNamespace

from mtg_collector.asgi_app import create_app
from mtg_collector.cli.crack_pack_server import _new_listener
from mtg_collector.db.connection import open_connection


@contextlib.contextmanager
def serving(static_dir, db_path):
    """Serve ``db_path`` and ``static_dir`` on a free port; yields ``.server_address``."""
    if Path(db_path).is_file():
        # As the command's startup does, open the file before listening: that puts it in
        # WAL mode, which concurrent first requests cannot all switch it to.
        open_connection(str(db_path)).close()
    with serving_app(create_app(None, Path(static_dir), str(db_path))) as server:
        yield server


@contextlib.contextmanager
def serving_app(app):
    """Serve an app already built, on a free port."""
    server = _new_listener(app, 0)
    # Listening before the thread starts, so an early request waits rather than fails.
    sock = socket.create_server(("127.0.0.1", 0))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(server_address=sock.getsockname())
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
