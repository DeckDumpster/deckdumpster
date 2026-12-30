"""The web server command: mtg crack-pack-server --port 8080

It builds the app (``mtg_collector/asgi_app.py``) and binds its listeners; the
routes are in ``mtg_collector/routes/``.
"""

import os
import sqlite3
import threading
from pathlib import Path

from mtg_collector.access import multitenant_enabled
from mtg_collector.db.connection import get_db_path, open_catalog_connection
from mtg_collector.services.pack_generator import PackGenerator

# The photo steps live in services; these names are still found here by the
# server's startup, demo setup and the suites written against this module.
from mtg_collector.services.photo_ingest import (  # noqa: F401
    _batch_ingest_query,
    _refinish_ingest_image,
    _reset_ingest_image,
    recent_ingest_images,
)
from mtg_collector.services.recognition import (  # noqa: F401
    _process_image_background,
    _recover_pending_images,
)
from mtg_collector.tenancy import paths as tenant_paths
from mtg_collector.tenancy.fairpool import FairPool

# ── Background ingest worker ──
_ingest_executor: FairPool | None = None
_background_db_path: str | None = None
_shared_db_path: str | None = None


def register(subparsers):
    """Register the crack-pack-server subcommand."""
    parser = subparsers.add_parser(
        "crack-pack-server",
        help="Start the crack-a-pack web UI",
        description="Start a local web server for the crack-a-pack visual UI.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to serve on (default: 8080)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to collection SQLite database (default: ~/.mtgc/collection.sqlite)",
    )
    parser.add_argument(
        "--https",
        action="store_true",
        help="Serve over HTTPS with a self-signed certificate (enables camera on mobile)",
    )
    parser.set_defaults(func=run)


def _resolve_http_port():
    """Resolve the optional second, plain-HTTP listener's port from the environment.

    Presence of ``MTGC_HTTP_PORT`` is the switch for the listener, and a blank
    value is absence: ``MTGC_HTTP_PORT=`` means unset, the same rule
    ``MTGC_TLS_CERT`` / ``MTGC_TLS_KEY`` already read themselves by, and the same
    rule ``setup.sh``'s ``record`` writes by — it deletes a key rather than
    writing an empty one. Blanking a line is how operators disable a setting, so
    two switches introduced in the same epic must not disagree about what one
    means; here it used to raise out of ``int('')`` and crash-loop the instance.

    A non-empty value that is not an integer is still a hard failure. There is no
    fallback to one listener for a typo'd port.
    """
    raw = os.environ.get("MTGC_HTTP_PORT", "").strip()
    if not raw:
        return None
    return int(raw)


def _resolve_external_tls_paths():
    """Resolve an operator-supplied certificate pair from the environment.

    Returns ``(cert_path, key_path)`` when both ``MTGC_TLS_CERT`` and
    ``MTGC_TLS_KEY`` are set, or ``None`` when neither is (the zero-config
    self-signed default). Raises when exactly one is set, or when either points
    at something that is not a readable file — a deployer who believes they are
    serving a trusted certificate must never be silently downgraded to the
    self-signed one.
    """
    cert = os.environ.get("MTGC_TLS_CERT", "").strip()
    key = os.environ.get("MTGC_TLS_KEY", "").strip()

    if not cert and not key:
        return None

    if not cert or not key:
        set_var, unset_var = ("MTGC_TLS_KEY", "MTGC_TLS_CERT") if not cert else ("MTGC_TLS_CERT", "MTGC_TLS_KEY")
        raise ValueError(
            f"{set_var} is set but {unset_var} is not. "
            "Set both to serve an externally-provided certificate, or neither to auto-generate a self-signed one."
        )

    paths = {"MTGC_TLS_CERT": Path(cert), "MTGC_TLS_KEY": Path(key)}
    for var, path in paths.items():
        if not path.is_file():
            raise ValueError(f"{var}={path} is not a readable file.")
        with open(path, "rb"):
            pass

    return paths["MTGC_TLS_CERT"], paths["MTGC_TLS_KEY"]


def _generate_self_signed(cert_file, key_file):
    """Write a self-signed certificate/key pair to the given paths."""
    import socket
    import subprocess

    print("Generating self-signed certificate...")
    san = "DNS:localhost,IP:127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        san += f",IP:{local_ip}"
    except Exception:
        pass
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key_file), "-out", str(cert_file),
            "-days", "3650", "-nodes",
            "-subj", "/CN=mtgc-local",
            "-addext", f"subjectAltName={san}",
        ],
        check=True,
    )


def _tls_cert_paths(cert_dir):
    """The certificate pair to serve: the operator's, else a generated one."""
    external = _resolve_external_tls_paths()
    if external is not None:
        cert_file, key_file = external
        print(f"[startup] Using externally-provided certificate: {cert_file}", flush=True)
    else:
        cert_file = cert_dir / "server.pem"
        key_file = cert_dir / "server-key.pem"
        if not cert_file.exists() or not key_file.exists():
            _generate_self_signed(cert_file, key_file)
    return cert_file, key_file


def _build_tls_context(cert_dir):
    """Build an SSL context for the certificate pair ``_tls_cert_paths`` picks."""
    import ssl

    cert_file, key_file = _tls_cert_paths(cert_dir)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx


def _new_listener(app, port, tls_paths=None, host="0.0.0.0"):
    """One uvicorn listener for the ASGI app; TLS when ``tls_paths`` is given."""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        ssl_certfile=str(tls_paths[0]) if tls_paths else None,
        ssl_keyfile=str(tls_paths[1]) if tls_paths else None,
        # The MCP session manager runs under it, once per listener's event loop.
        lifespan="on",
        access_log=False,
        log_level="warning",
        timeout_keep_alive=30,
    )
    return uvicorn.Server(config)


def _build_oidc():
    """The native sign-in when MTGC_OIDC_* is set, None when it is not; partial is fatal."""
    from mtg_collector import oidc

    cfg = oidc.load_config()
    if cfg is None:
        return None
    return oidc.Oidc(cfg)


def run(args):
    """Run the crack-pack-server command."""
    from mtg_collector import access

    # Fatal before anything else starts: multi mode without Access, or any
    # partial Access configuration, must not serve.
    if multitenant_enabled():
        access.require_config()
    else:
        access.load_config()

    db_path = get_db_path(getattr(args, "db", None))

    global _ingest_executor, _background_db_path, _shared_db_path
    if multitenant_enabled():
        # A tenant file holds no catalogue: every connection to one, startup
        # recovery included, must ATTACH $MTGC_HOME/shared.sqlite. Pinned in the
        # environment so open_catalog_connection and every other reader agree.
        shared = tenant_paths.shared_file()
        if not shared.exists():
            raise SystemExit(f"multi-tenant mode needs the shared catalogue at {shared}")
        os.environ["MTGC_SHARED_DB"] = str(shared)
    _shared_db_path = os.environ.get("MTGC_SHARED_DB")
    if _shared_db_path:
        print(f"[startup] Shared reference DB: {_shared_db_path}", flush=True)
        from mtg_collector.db.connection import require_catalogue_current

        require_catalogue_current(_shared_db_path)
    # Presence of MTGC_HTTP_PORT is the switch for the second, plain-HTTP
    # listener; blank is absence. A non-empty non-integer raises and the process
    # exits non-zero.
    http_port = _resolve_http_port()
    _background_db_path = db_path
    _ingest_executor = FairPool(max_workers=4)
    _recover_pending_images(db_path)

    # The web process never writes the catalogue (N8): an empty MTGJSON table is
    # filled by `mtg data refresh-catalog` (daily timer), not here.
    _conn = open_catalog_connection(db_path) if multitenant_enabled() else sqlite3.connect(db_path)
    _has_data = _conn.execute("SELECT COUNT(*) FROM mtgjson_booster_configs").fetchone()[0]
    _conn.close()
    if not _has_data:
        print("[startup] WARNING: MTGJSON tables empty. Crack-a-Pack set search will not work. "
              "Run: mtg data refresh-catalog", flush=True)

    gen = PackGenerator(db_path)

    static_dir = Path(__file__).resolve().parent.parent / "static"

    from mtg_collector.asgi_app import create_app

    multi = multitenant_enabled()
    if multi:
        # Fatal before anything binds: multi mode without Access, or with it
        # half-configured, must not serve.
        from mtg_collector.tenancy import MultiTenantResolver

        oidc = _build_oidc()
        verifier = access.AccessVerifier(access.require_config())
        app = create_app(gen, static_dir, db_path,
                         resolver=MultiTenantResolver(verifier, oidc=oidc),
                         multi=True, oidc=oidc)
        if http_port is None:
            raise SystemExit(
                "MTGC_MULTITENANT needs MTGC_HTTP_PORT: the loopback listener is "
                "the only one multi-tenant mode serves (N5)"
            )
        # N5: 8081 bypasses Access, so it is not bound at all. The one listener
        # binds the container's interface: in the container, loopback is the
        # container's own and a published port could never reach it (sp-7mib1t).
        # Exposure is the Quadlet's decision (PublishPort=127.0.0.1:...), and
        # every request still needs an Access token.
        print(f"[startup] multi-tenant: listener http://0.0.0.0:{http_port}; "
              f"port {args.port} is not served", flush=True)
        plain = _new_listener(app, http_port)
        try:
            plain.run()
        finally:
            print("\nShutting down.")
            _ingest_executor.shutdown(wait=False)
        return

    oidc = _build_oidc()
    app = create_app(gen, static_dir, db_path, oidc=oidc)

    tls_paths = None
    if args.https:
        cert_dir = Path(os.environ.get("MTGC_HOME", Path.home() / ".mtgc"))
        tls_paths = _tls_cert_paths(cert_dir)
        scheme = "https"
    else:
        scheme = "http"

    server = _new_listener(app, args.port, tls_paths)
    plain_server = _new_listener(app, http_port) if http_port is not None else None

    print(f"Server running at {scheme}://localhost:{args.port}")
    print(f"Crack-a-Pack: {scheme}://localhost:{args.port}/crack")
    print(f"Explore Sheets: {scheme}://localhost:{args.port}/sheets")
    print(f"Collection: {scheme}://localhost:{args.port}/collection")
    print(f"Upload: {scheme}://localhost:{args.port}/upload")
    print(f"Review: {scheme}://localhost:{args.port}/recent")
    print(f"Ingestor (Manual ID): {scheme}://localhost:{args.port}/import?k=ids")
    print(f"Ingestor (Orders): {scheme}://localhost:{args.port}/import?k=order")
    if plain_server is not None:
        print(f"Plain HTTP listener: http://localhost:{http_port}")
    print("Press Ctrl+C to stop.")

    if plain_server is not None:
        # Not the main thread, so uvicorn installs no signal handlers on it;
        # the primary's Ctrl+C handling stops both below.
        threading.Thread(target=plain_server.run, daemon=True).start()

    try:
        server.run()
    finally:
        print("\nShutting down.")
        _ingest_executor.shutdown(wait=False)
        if plain_server is not None:
            plain_server.should_exit = True
