"""The production container shape with two tenants, for the integration and UI tiers (sp-ntlyxy).

Two defects reached multi-tenant prod untested because every earlier check ran
somewhere other than where prod runs: the isolation gate drives the app
in-process, and the listener bug only exists behind a published port. So this
stands up the instance's own image the way the Quadlet does -- a container,
`-p 127.0.0.1::8080`, `MTGC_MULTITENANT=1`, Cloudflare Access verified against a
JWKS -- and every request goes through the published port.

The data is the demo dataset (collection, decks, binders, sealed, batches,
wishlist, orders) moved onto tenant `alice` by `mtg tenant legacy-migrate`, the
route prod takes. `bobby` is created empty. The pre-tenancy `collection.sqlite`
stays on the volume as `MTGC_DB`, as it does in prod: a handler that falls back to
the server's own file serves it to everybody, and that is the defect this exists
to catch.

The JWKS server runs in a sidecar container that joins the main container's
network namespace, so the verifier's URL is the container's own loopback. A
published-port container cannot reach the host's loopback, which is why
`handles.sh`'s host-network arm could never have noticed the bind bug.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from tests import local_instance, s3_minio
from tests.container_store import podman_argv
from tests.stored_series import container_script

HEADER = "Cf-Access-Jwt-Assertion"
JWKS_PORT = 18099
TOKEN_TTL_S = 6 * 3600
ALICE = "alice@example.org"
BOBBY = "bobby@example.org"
_JWKS_SCRIPT = Path(__file__).resolve().parent / "jwks_server.py"

_ACCESS_ENV = {
    "MTGC_ACCESS_TEAM_DOMAIN": "https://gate.cloudflareaccess.com",
    "MTGC_ACCESS_AUD": "gate-aud-tag",
    "MTGC_ACCESS_JWKS_URL": f"http://127.0.0.1:{JWKS_PORT}/certs",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Tenant:
    """One tenant's view of the stack: JSON over the published port."""

    def __init__(self, base: str, email: str, token: str):
        self.base, self.email, self.token = base, email, token

    @property
    def headers(self) -> dict:
        return {HEADER: self.token}

    def raw(self, method: str, path: str, data: dict | None = None):
        status, _, body = self.raw_noredirect(method, path, data, follow=True)
        return status, body

    def raw_noredirect(self, method: str, path: str, data: dict | None = None, *, follow=False):
        """(status, headers, body); a 3xx is returned, not followed, unless `follow`."""
        body = None if data is None else json.dumps(data).encode()
        headers = dict(self.headers)
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
        try:
            resp = opener.open(req, timeout=60)
            return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def json(self, method: str, path: str, data: dict | None = None):
        status, body = self.raw(method, path, data)
        return status, json.loads(body)

    def get(self, path: str):
        return self.json("GET", path)

    def text(self, path: str) -> str:
        status, body = self.raw("GET", path)
        assert status == 200, f"{path} -> {status}"
        return body.decode("utf-8", "replace")


class TwoTenantStack:
    def __init__(self, instance: str):
        self.instance = instance
        self.image = f"localhost/mtgc:{instance}"
        self.podman = podman_argv(instance)
        tag = f"{int(time.time())}-{id(self) % 10000}"
        self.volume = f"mtgc-twot-{tag}"
        self.container = f"mtgc-twot-{tag}"
        self.sidecar = f"mtgc-twot-jwks-{tag}"
        self.minio = f"mtgc-twot-minio-{tag}"
        self.network = f"mtgc-twot-net-{tag}"
        self.ids: dict = {}  # handle -> database_id
        self.s3 = None  # a boto3 client on the host-published MinIO, set by start()
        self.bucket = f"mtgc-twot-{tag}".lower()
        self.work = Path(tempfile.mkdtemp(prefix="twot."))
        self.data = "/data"  # where the tenants' volume is, as the server sees it
        self.fixture = "/app/test-data.sqlite"
        self.base = ""
        self.alice: Tenant
        self.bobby: Tenant

    # -- podman ---------------------------------------------------------------
    def _run(self, *args, check=True, timeout=600):
        result = subprocess.run(
            [*self.podman, *args], capture_output=True, text=True, timeout=timeout,
        )
        if check and result.returncode != 0:
            raise RuntimeError(
                f"podman {' '.join(args[:6])} failed ({result.returncode}):\n"
                f"{result.stdout}\n{result.stderr}"
            )
        return result

    def _mtg(self, *args):
        return self._run(
            "run", "--rm", "--network", self.network, "-v", f"{self.volume}:/data:Z",
            "-e", f"MTGC_HOME={self.data}", "-e", "MTGC_MULTITENANT=1", *self._s3_env_args(),
            "--entrypoint", "mtg", self.image, *args,
        )

    @property
    def _s3_endpoint(self) -> str:
        return f"http://{self.minio}:9000"

    def _s3_env_args(self) -> list:
        env = s3_minio.aws_env(self._s3_endpoint, self.bucket)
        return [a for k, v in env.items() for a in ("-e", f"{k}={v}")]

    def _start_minio(self):
        """MinIO on its own network, published to the host so tests can look in the bucket."""
        self._run("network", "create", self.network)
        s3_minio.run_minio(self.podman, self.minio, "--network", self.network, "-p", "127.0.0.1::9000")
        out = self._run("port", self.minio, "9000/tcp").stdout.strip()
        host_endpoint = f"http://127.0.0.1:{out.splitlines()[0].rsplit(':', 1)[1]}"
        s3_minio.wait_healthy(host_endpoint)
        self.s3 = s3_minio.client(host_endpoint)
        s3_minio.make_versioned_bucket(self.s3, self.bucket)

    def sql(self, handle: str, statement: str, *params):
        """Run one write against a tenant's own database file, from inside the container."""
        script = (
            "import sqlite3, sys, json; c = sqlite3.connect(sys.argv[1]); "
            "c.execute(sys.argv[2], json.loads(sys.argv[3])); c.commit()"
        )
        db = f"{self.data}/tenants/{self.ids[handle]}.sqlite"
        return self._python(script, db, statement, json.dumps(params))

    def _python(self, script: str, *args: str) -> bytes:
        """Run `script` where the server runs; its stdout."""
        out = subprocess.run(
            [*self.podman, "exec", self.container, "python3", "-c", script, *args],
            capture_output=True, timeout=60,
        )
        assert out.returncode == 0, out.stderr
        return out.stdout

    def fetch_in_container(self, url: str) -> bytes:
        """GET `url` from inside the container: a signed link names the in-network endpoint."""
        script = "import sys, urllib.request; sys.stdout.buffer.write(urllib.request.urlopen(sys.argv[1]).read())"
        return self._python(script, url)

    @contextlib.contextmanager
    def image_store_down(self):
        """The server cannot reach the bucket for the length of the block."""
        self._run("network", "disconnect", self.network, self.minio)
        try:
            yield
        finally:
            self._run("network", "connect", self.network, self.minio)

    def keys(self, prefix: str = "") -> list:
        """Every object key in the stack's bucket under `prefix`."""
        pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return sorted(o["Key"] for p in pages for o in p.get("Contents", []))

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> "TwoTenantStack":
        try:
            self._start()
        except BaseException:
            self.stop()
            raise
        return self

    def _create(self):
        if self._run("image", "exists", self.image, check=False).returncode != 0:
            raise RuntimeError(
                f"no image {self.image}: run deploy/setup.sh {self.instance} --test first"
            )
        self._run("volume", "create", self.volume)

    def _start(self):
        self._create()
        self._start_minio()
        shared = f"{self.data}/shared.sqlite"
        self._mtg("setup", "--demo", "--from-fixture", self.fixture)
        self._mtg("db", "split", "--shared-out", shared, "--prune")
        self._mtg("tenant", "legacy-migrate", ALICE, f"{self.data}/collection.sqlite",
                  "--legacy-shared", shared)
        self._mtg("tenant", "create", BOBBY)
        listing = self._mtg("tenant", "list").stdout.split("\n")
        self.ids = {}
        for line in listing:
            cols = line.split()
            name = {ALICE: "alice", BOBBY: "bobby"}.get(cols[-1] if cols else None)
            if name:
                self.ids[name] = cols[0]
        # No lake runs here: alice's value history is written as its valuation would.
        self._write_value_history(f"{self.data}/tenants/{self.ids['alice']}.sqlite", shared)
        # `setup --demo` ran single-tenant, so its source photos sit under `single/`; legacy-migrate
        # moves the database, not the bucket. Alice is that data, so she holds its photos.
        for key in self.keys("tenant-files/single/source/"):
            self.s3.copy_object(
                Bucket=self.bucket, Key=key.replace("tenant-files/single/", f"tenant-files/{self.ids['alice']}/", 1),
                CopySource={"Bucket": self.bucket, "Key": key})

        shutil.copy(_JWKS_SCRIPT, self.work / "jwks_server.py")
        (self.work / "out").mkdir()
        self._serve()
        self._wait("/health")
        ready = self.work / "out" / "ready"
        self._until(ready.exists, "the JWKS server to write its tokens")
        tok = lambda email: (self.work / "out" / f"token.{email}").read_text()  # noqa: E731
        self.alice = Tenant(self.base, ALICE, tok(ALICE))
        self.bobby = Tenant(self.base, BOBBY, tok(BOBBY))
        # Both have had their first login: until then every page leads to /welcome.
        for tenant in (self.alice, self.bobby):
            status, _ = tenant.json("PUT", "/api/settings", {"first_login_shown": "1"})
            assert status == 200, f"{tenant.email}: {status}"

    def _write_value_history(self, db: str, shared: str):
        self._run("run", "--rm", "-v", f"{self.volume}:/data:Z", "--entrypoint", "python3", self.image,
                  "-c", container_script(db, shared))

    def _server_env(self) -> dict:
        return {
            "MTGC_HOME": self.data, "MTGC_DB": f"{self.data}/collection.sqlite",
            "MTGC_MULTITENANT": "1", **_ACCESS_ENV,
            **s3_minio.aws_env(self._s3_endpoint, self.bucket),
        }

    def _serve(self):
        """Start the server and the JWKS server it verifies against; set `base`."""
        env = []
        for k, v in {**self._server_env(), "MTGC_HTTP_PORT": "8080"}.items():
            env += ["-e", f"{k}={v}"]
        self._run("run", "-d", "--name", self.container, "--network", self.network,
                  "-p", "127.0.0.1::8080", "-v", f"{self.volume}:/data:Z", *env, self.image)
        self._run(
            "run", "-d", "--name", self.sidecar, "--network", f"container:{self.container}",
            "-v", f"{self.work}:/jwks:Z",
            "-e", f"JWKS_PORT={JWKS_PORT}", "-e", f"JWKS_TOKEN_TTL={TOKEN_TTL_S}",
            "--entrypoint", "python", self.image,
            "/jwks/jwks_server.py", "serve", "/jwks/out", ALICE, BOBBY,
        )
        self.base = f"http://127.0.0.1:{self._published_port()}"

    def _published_port(self) -> str:
        out = self._run("port", self.container, "8080/tcp").stdout.strip()
        return out.splitlines()[0].rsplit(":", 1)[1]

    def _until(self, predicate, what: str, tries: int = 120):
        for _ in range(tries):
            if predicate():
                return
            time.sleep(1)
        raise RuntimeError(f"timed out waiting for {what}\n{self._logs()}")

    def _logs(self) -> str:
        logs = self._run("logs", "--tail", "60", self.container, check=False)
        return f"{logs.stdout}\n{logs.stderr}"

    def _wait(self, path: str):
        def up():
            try:
                return urllib.request.urlopen(self.base + path, timeout=3).status == 200
            except (urllib.error.URLError, OSError):
                return False
        self._until(up, f"{self.base}{path}")

    def stop(self):
        for name in (self.sidecar, self.container, self.minio):
            self._run("rm", "-f", name, check=False)
        self._run("network", "rm", "-f", self.network, check=False)
        self._run("volume", "rm", "-f", self.volume, check=False)
        shutil.rmtree(self.work, ignore_errors=True)


class LocalTwoTenantStack(TwoTenantStack):
    """The same two tenants where there is no container engine: the server, its JWKS
    server and MinIO are processes (tests/local_instance.py). The published port and
    the multi-tenant front door are still real; CI's run keeps the image and network."""

    def __init__(self, instance: str):
        super().__init__(instance)
        self.data = str(self.work / "data")
        self.fixture = str(_JWKS_SCRIPT.parent / "fixtures" / "test-data.sqlite")
        self.log = self.work / "server.log"
        self.minio_proc = None
        self.procs: list = []
        self.jwks_port = local_instance.free_port()  # one stack a pytest worker

    def _env(self, **extra) -> dict:
        return local_instance.base_env(**extra)

    def _create(self):
        Path(self.data).mkdir()

    def _start_minio(self):
        self.minio_proc, endpoint = s3_minio.start_minio_process(self.work)
        self.minio_port = int(endpoint.rsplit(":", 1)[1])
        self.s3 = s3_minio.client(endpoint)
        s3_minio.make_versioned_bucket(self.s3, self.bucket)

    @property
    def _s3_endpoint(self) -> str:
        return f"http://127.0.0.1:{self.minio_port}"

    def _mtg(self, *args):
        env = self._env(MTGC_HOME=self.data, MTGC_MULTITENANT="1",
                        **s3_minio.aws_env(self._s3_endpoint, self.bucket))
        out = local_instance.run([*local_instance.MTG, *args], env)
        return subprocess.CompletedProcess(args, 0, out)

    def _python(self, script: str, *args: str) -> bytes:
        out = subprocess.run(
            [sys.executable, "-c", script, *args], env=self._env(),
            capture_output=True, timeout=60,
        )
        assert out.returncode == 0, out.stderr
        return out.stdout

    def _write_value_history(self, db: str, shared: str):
        self._python(container_script(db, shared))

    def _serve(self):
        http, https = local_instance.free_port(), local_instance.free_port()
        env = self._env(**{
            **self._server_env(), "MTGC_HTTP_PORT": str(http),
            "MTGC_ACCESS_JWKS_URL": f"http://127.0.0.1:{self.jwks_port}/certs",
        })
        self.procs.append(local_instance.spawn(
            [*local_instance.MTG, "crack-pack-server", "--port", str(https), "--https"], env, self.log))
        self.procs.append(local_instance.spawn(
            [sys.executable, str(self.work / "jwks_server.py"), "serve", str(self.work / "out"), ALICE, BOBBY],
            self._env(JWKS_PORT=str(self.jwks_port), JWKS_TOKEN_TTL=str(TOKEN_TTL_S)), self.work / "jwks.log"))
        self.base = f"http://127.0.0.1:{http}"

    def _logs(self) -> str:
        return self.log.read_text(errors="replace")[-4000:]

    @contextlib.contextmanager
    def image_store_down(self):
        local_instance.stop(self.minio_proc)
        try:
            yield
        finally:
            self.minio_proc, _ = s3_minio.start_minio_process(self.work, self.minio_port)

    def stop(self):
        for proc in (*self.procs, self.minio_proc):
            if proc is not None:
                local_instance.stop(proc)
        shutil.rmtree(self.work, ignore_errors=True)


def image_exists(instance: str) -> bool:
    return subprocess.run(
        [*podman_argv(instance), "image", "exists", f"localhost/mtgc:{instance}"],
        capture_output=True, timeout=60,
    ).returncode == 0


def start_stack(instance: str) -> TwoTenantStack:
    cls = LocalTwoTenantStack if local_instance.active() else TwoTenantStack
    return cls(instance).start()


__all__ = ["ALICE", "BOBBY", "Tenant", "TwoTenantStack", "image_exists", "start_stack"]
