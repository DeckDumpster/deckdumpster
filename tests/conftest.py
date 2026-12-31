"""Top-level conftest for search test infrastructure."""

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from tests.fixture_db import FIXTURE, CopyPool, migrated_fixture, relax_durability

# ---------------------------------------------------------------------------
# Progress file — write test results as JSONL for real-time monitoring
# ---------------------------------------------------------------------------


def _default_progress_path(repo_root):
    """Progress-file path for one checkout.

    A fixed name in the shared temp dir is not one file per run, it is one file
    per box: several worktrees of this repo sit side by side and their agents
    run the unit tier at the same time, so each session truncated and then
    interleaved into the other's file — a live progress view showed another
    run's nodeids, and a finished run read as hung (de-bj7). The checkout is
    what makes a run distinct, so the file lives in it.

    It goes under `.pytest_cache/` because a monitor has to *find* it, and this
    is the one per-checkout location it can name before the run has produced any
    output: a path carrying a hash of the root would have to be read back out of
    the run's own stdout, which is block-buffered the moment it is redirected to
    a file — exactly the case a monitor is for. The directory is also already
    ignored by git (pytest writes `.pytest_cache/.gitignore`) and by
    `.containerignore`, so the file is invisible to `git status` and to the
    image build.
    """
    return os.path.join(repo_root, ".pytest_cache", "progress.jsonl")


_PROGRESS_PATH = os.environ.get(
    "PYTEST_PROGRESS_FILE",
    _default_progress_path(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))),
)
_worker = os.environ.get("PYTEST_XDIST_WORKER")
if _worker:
    # One file per xdist worker: workers truncating one shared file would
    # interleave each other's nodeids.
    _root, _ext = os.path.splitext(_PROGRESS_PATH)
    _PROGRESS_PATH = f"{_root}-{_worker}{_ext}"
_progress_file = None
_session_start = None


def pytest_report_header(config):
    return f"progress file: {_PROGRESS_PATH}"


def pytest_sessionstart(session):
    global _progress_file, _session_start
    _session_start = time.monotonic()
    cache_dir = os.path.dirname(_PROGRESS_PATH)
    os.makedirs(cache_dir, exist_ok=True)
    # pytest's own cacheprovider only writes .gitignore when IT creates
    # .pytest_cache -- and we may beat it to that here, so write it ourselves
    # rather than depend on hook ordering (de-bj7).
    gitignore = os.path.join(cache_dir, ".gitignore")
    if not os.path.exists(gitignore):
        with open(gitignore, "w") as f:
            f.write("# Created by pytest automatically.\n*\n")
    _progress_file = open(_PROGRESS_PATH, "w")
    _progress_file.write(json.dumps({
        "event": "session_start",
        "collected": 0,
        "ts": time.time(),
    }) + "\n")
    _progress_file.flush()


def pytest_collection_finish(session):
    if _progress_file:
        _progress_file.write(json.dumps({
            "event": "collected",
            "total": len(session.items),
            "ts": time.time(),
        }) + "\n")
        _progress_file.flush()


def pytest_runtest_logstart(nodeid, location):
    # Written before the test runs, so a hang leaves the hung test's name as the
    # last test_start with no test_result after it (sp-undk0p).
    if _progress_file:
        _progress_file.write(json.dumps({
            "event": "test_start",
            "nodeid": nodeid,
            "ts": time.time(),
        }) + "\n")
        _progress_file.flush()


def pytest_runtest_logreport(report):
    if _progress_file and report.when == "call":
        elapsed = time.monotonic() - _session_start
        _progress_file.write(json.dumps({
            "event": "test_result",
            "nodeid": report.nodeid,
            "outcome": report.outcome,
            "duration": round(report.duration, 2),
            "elapsed": round(elapsed, 1),
        }) + "\n")
        _progress_file.flush()


def pytest_sessionfinish(session, exitstatus):
    global _progress_file
    if _progress_file:
        elapsed = time.monotonic() - _session_start
        _progress_file.write(json.dumps({
            "event": "session_end",
            "exitstatus": exitstatus,
            "elapsed": round(elapsed, 1),
            "ts": time.time(),
        }) + "\n")
        _progress_file.close()
        _progress_file = None


# ---------------------------------------------------------------------------
# CLI options and markers
# ---------------------------------------------------------------------------


def pytest_addoption(parser):
    parser.addoption(
        "--scryfall",
        action="store_true",
        default=False,
        help="Enable Scryfall API tests (requires network)",
    )
    parser.addoption(
        "--seeds",
        action="store",
        default="200",
        help="Number of generative test seeds (default: 200)",
    )
    parser.addoption(
        "--seed",
        action="store",
        default=None,
        help="Run a single generative seed (for reproduction)",
    )
    parser.addoption(
        "--search-db",
        action="store",
        default=None,
        help="Path to DB for search tests (default: test fixture, or ~/.mtgc/collection.sqlite with --scryfall)",
    )


def pytest_collection_modifyitems(config, items):
    if not config.getoption("--scryfall"):
        skip = pytest.mark.skip(reason="need --scryfall option to run")
        for item in items:
            if "scryfall" in item.keywords:
                item.add_marker(skip)


def pytest_configure(config):
    config.addinivalue_line("markers", "scryfall: tests requiring Scryfall API access")
    config.addinivalue_line("markers", "generative: seed-based generative tests")


def _resolve_search_db_path(request) -> str:
    """Resolve which DB to use for search tests.

    Priority:
    1. --search-db explicit path
    2. ~/.mtgc/collection.sqlite (if --scryfall and it exists — Scryfall
       comparison only makes sense against the full DB)
    3. tests/fixtures/test-data.sqlite (default for offline tests)
    """
    import pathlib

    explicit = request.config.getoption("--search-db")
    if explicit:
        path = pathlib.Path(explicit)
        if not path.exists():
            pytest.skip(f"--search-db path not found: {explicit}")
        return str(path)

    if request.config.getoption("--scryfall"):
        full_db = pathlib.Path.home() / ".mtgc" / "collection.sqlite"
        if full_db.exists():
            return str(full_db)

    if not FIXTURE.exists():
        pytest.skip("test-data.sqlite fixture not found")
    return str(FIXTURE)


# ---------------------------------------------------------------------------
# Copies of the fixture database (tests/fixture_db.py says why they are shared)
# ---------------------------------------------------------------------------

_FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed:
        item.stash[_FAILED] = True
    return report


@pytest.fixture(scope="session")
def migrated_fixture_db(tmp_path_factory):
    """The fixture at the current schema, one per run. Read-only: copy it to write."""
    base = tmp_path_factory.getbasetemp()
    # Under xdist each worker's basetemp sits inside the run's own directory.
    return migrated_fixture(base.parent if _worker else base)


@pytest.fixture(scope="session")
def db_pool(tmp_path_factory):
    pool = CopyPool(tmp_path_factory.mktemp("db-spares"))
    yield pool
    pool.close()


@pytest.fixture
def copy_db(request, db_pool, tmp_path):
    """``copy_db(template, dest)``: a writable copy for this test only.

    The file is taken back when the test ends; a failed test keeps its own.
    """
    handed_out = []

    def copy(template, dest):
        handed_out.append(db_pool.copy(template, dest))
        return dest

    yield copy

    if not request.node.stash.get(_FAILED, False):
        for dest in handed_out:
            db_pool.release(dest)


@pytest.fixture
def fixture_copy(copy_db, migrated_fixture_db, tmp_path):
    """This test's own writable copy of the migrated fixture."""
    return copy_db(migrated_fixture_db, tmp_path / "test-data.sqlite")


@pytest.fixture(scope="session")
def search_db(request, tmp_path_factory, db_pool):
    """Session-scoped migrated copy of the search DB.

    With --scryfall: uses ~/.mtgc/collection.sqlite (full Scryfall corpus)
    if available, since comparison only makes sense against the complete DB.
    Without --scryfall: uses the 16-set test fixture for fast offline tests.
    Explicit --search-db overrides both.
    """
    from mtg_collector.db.schema import init_db

    source = _resolve_search_db_path(request)
    path = tmp_path_factory.mktemp("search-db") / "search.sqlite"
    pooled = source == str(FIXTURE)
    if pooled:
        db_pool.copy(request.getfixturevalue("migrated_fixture_db"), path)
    else:
        # Copy so we can migrate without touching the original
        shutil.copy2(source, path)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    # Big sorts otherwise spill to temp files on disk, query after query.
    conn.execute("PRAGMA temp_store = MEMORY")

    yield conn

    conn.close()
    if pooled:
        db_pool.release(path)
    else:
        path.unlink()


@pytest.fixture(scope="session")
def known_printing_ids(search_db):
    """All non-digital printing_ids in the search DB."""
    rows = search_db.execute(
        "SELECT printing_id FROM printings WHERE digital = 0"
    ).fetchall()
    return frozenset(row["printing_id"] for row in rows)


@pytest.fixture(scope="session")
def known_oracle_ids(search_db):
    """All oracle_ids that have at least one non-digital printing in the search DB.

    Used for Scryfall comparison — we deduplicate by oracle_id to match
    Scryfall's default unique:cards behavior.
    """
    rows = search_db.execute(
        "SELECT DISTINCT oracle_id FROM printings WHERE digital = 0"
    ).fetchall()
    return frozenset(row["oracle_id"] for row in rows)


@pytest.fixture(scope="session")
def scryfall_cache(request):
    """SQLite cache for Scryfall API responses. Only created when --scryfall is used.

    Cached responses persist across runs — only uncached queries hit the API.
    """
    import pathlib

    from tests.search_helpers.scryfall_client import init_cache

    cache_path = pathlib.Path(__file__).parent / ".scryfall_cache.sqlite"
    conn = init_cache(cache_path)

    yield conn

    conn.close()


@pytest.fixture
def seed_range(request):
    """Range of seeds for generative tests."""
    single = request.config.getoption("--seed")
    if single is not None:
        return range(int(single), int(single) + 1)
    count = int(request.config.getoption("--seeds"))
    return range(count)


# ---------------------------------------------------------------------------
# Throwaway test databases need no durability
# ---------------------------------------------------------------------------
# Most unit tests build a fresh SQLite file per test through init_db, whose
# ~90 autocommitted DDL statements each fsync and journal.  Neither buys
# anything on a database the test deletes, so connections handed to init_db are
# relaxed.  Test-only: production init_db is untouched.


def _install_unsynced_init_db():
    import functools

    import mtg_collector.db as db
    import mtg_collector.db.schema as schema

    original = schema.init_db

    @functools.wraps(original)
    def init_db(conn, *args, **kwargs):
        relax_durability(conn)
        return original(conn, *args, **kwargs)

    schema.init_db = init_db
    # The package re-exports it; `from mtg_collector.db import init_db` binds this.
    db.init_db = init_db


_install_unsynced_init_db()


@pytest.fixture(autouse=True)
def _no_cached_connection_outlives_its_test():
    """get_connection() caches by path, and tmp_path names repeat.

    A passed test's directory is deleted, so the next test with the same
    (truncated) name gets the same paths and would be handed the old connection.
    """
    yield
    from mtg_collector.db.connection import close_connection

    close_connection()


@pytest.fixture(autouse=True)
def _single_tenant_bound():
    """Run every test inside the one configured tenant, as a request would.

    `_get_conn()` raises outside a resolved request, so a handler built by hand
    needs the binding the front door's middleware gives a real one. A test that
    wants the unbound state runs its call in a fresh `contextvars.Context()`.
    """
    from mtg_collector.tenancy import SingleTenantResolver, bind

    with bind(SingleTenantResolver().resolve(None)):
        yield


@pytest.fixture(scope="session")
def two_tenants(request, instance_name):
    """The production container shape with tenants alice (the demo data) and bobby (nothing).

    Built from the instance's own image, so it needs the same `setup.sh` bring-up the
    integration and UI tiers do; a named instance with no image is an error. Only those
    two directories define `instance_name`, so a unit run never asks for this.
    """
    from tests.two_tenant_stack import image_exists, start_stack

    if not request.config.getoption("--instance") and not image_exists(instance_name):
        pytest.skip(f"no image for the default instance '{instance_name}'")
    stack = start_stack(instance_name)
    yield stack
    stack.stop()


# ---------------------------------------------------------------------------
# s3_server — a real MinIO for integration and UI tests (sp-ykougm)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _minio_endpoint(instance):
    """A MinIO of this session's own: a container, or under a local instance a process."""
    import uuid

    from tests import local_instance, s3_minio
    from tests.container_store import podman_argv

    if local_instance.active():
        proc, endpoint = s3_minio.start_minio_process(Path(tempfile.mkdtemp(prefix="s3.")))
        try:
            yield endpoint
        finally:
            local_instance.stop(proc)
        return
    podman = podman_argv(instance)
    name = f"mtgc-s3-{uuid.uuid4().hex[:10]}"
    s3_minio.run_minio(podman, name, "-p", "127.0.0.1::9000")
    try:
        out = subprocess.run(
            [*podman, "port", name, "9000/tcp"], capture_output=True, text=True, check=True, timeout=60
        ).stdout.strip()
        endpoint = f"http://127.0.0.1:{out.splitlines()[0].rsplit(':', 1)[1]}"
        s3_minio.wait_healthy(endpoint)
        yield endpoint
    finally:
        subprocess.run([*podman, "rm", "-f", name], capture_output=True, timeout=120)


@pytest.fixture(scope="session")
def s3_server(request):
    """Start the pinned MinIO; yield endpoint, keys, bucket and a boto3 client.

    Needs podman or a local instance, so it belongs to tests/integration and tests/ui
    (a unit test starts no server). The bucket is fresh and versioned; the server is
    removed on exit. Stores are resolved the way the instance's own are (container_store).
    """
    import uuid
    from types import SimpleNamespace

    from tests import s3_minio

    try:
        instance = request.config.getoption("--instance")
    except ValueError:
        instance = None
    with _minio_endpoint(instance or "integration-test") as endpoint:
        bucket = f"mtgc-test-{uuid.uuid4().hex[:10]}"
        client = s3_minio.client(endpoint)
        s3_minio.make_versioned_bucket(client, bucket)
        yield SimpleNamespace(
            endpoint=endpoint, access_key=s3_minio.ROOT_USER,
            secret_key=s3_minio.ROOT_PASSWORD, region=s3_minio.REGION,
            bucket=bucket, client=client,
        )


@pytest.fixture
def empty_image_store(monkeypatch):
    """For a unit test that purges a tenant but is not about images.

    `registry.purge_tenant` lists the tenant's objects to delete them; with no
    bucket configured that refuses, by design. The image store itself is tested
    against a real S3 server (tests/integration/test_image_store.py).
    """
    monkeypatch.setattr("mtg_collector.tenancy.images.names", lambda tenant_id, kind: [])
