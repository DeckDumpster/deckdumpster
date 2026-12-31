"""The test instance as plain processes, for a container that has no container engine (sp-6sku28).

    python -m tests.local_instance [-n <workers>] tests/integration/test_x.py [pytest args]

CI installs a real instance with `deploy/setup.sh`. A testenv tier runs in one
throwaway container, where there is no podman to install one with, so this does
`setup.sh --test`'s data load there: the demo dataset at /data, a MinIO process
for the image bucket, the app over HTTPS. It then runs pytest with
`--instance local` and stops them. With `-n`, each pytest-xdist worker has an
instance of its own, since the tests write to theirs and restore it.

The tests reach an instance through `podman` (tests/container_store.py). Here that
is this file: `port` and `exec` against the processes above.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Names the file that describes the running instance; set for the pytest run.
STATE_VAR = "MTGC_LOCAL_INSTANCE"
NAME = "local"
# The instance's volume, at the path the tests' `exec` scripts name.
DATA = Path("/data")
MTG = [sys.executable, "-m", "mtg_collector"]


def active() -> bool:
    return STATE_VAR in os.environ


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def base_env(**extra) -> dict:
    """What every process of an instance is started with. No Anthropic key: its photos
    are read by the offline fake agent, as CI's instance's are."""
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", STATE_VAR)}
    return {**env, "PYTHONPATH": str(REPO_ROOT), "MTGC_FAKE_AGENT": "1", **extra}


def run(argv: list, env: dict) -> str:
    result = subprocess.run(argv, env=env, cwd=REPO_ROOT, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, argv))} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout


def spawn(argv: list, env: dict, log: Path) -> subprocess.Popen:
    with open(log, "ab") as out:
        return subprocess.Popen(argv, env=env, cwd=REPO_ROOT, stdout=out, stderr=subprocess.STDOUT)


def stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def wait_for(url: str, proc: subprocess.Popen, log: Path, tries: int = 240) -> None:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    for _ in range(tries):
        if proc.poll() is not None:
            break
        try:
            urllib.request.urlopen(url, context=ctx, timeout=3)
            return
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    raise RuntimeError(f"nothing answered at {url}:\n{log.read_text(errors='replace')[-4000:]}")


def podman(argv: list) -> int:
    """The subset of `podman` the tests use against an installed instance."""
    instances = json.loads(Path(os.environ[STATE_VAR]).read_text())
    # xdist names its workers gw0, gw1, ..., and a test's subprocesses inherit the name.
    state = instances[int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))]
    match argv:
        case ["container", "exists", _] | ["image", "exists", _]:
            return 0
        case ["port", _, "8081/tcp"]:
            print(f"127.0.0.1:{state['port']}")
            return 0
        case ["port", _, spec]:
            print(f"no public port '{spec}' published", file=sys.stderr)
            return 125
        case ["exec", _, *command]:
            data = state["env"]["MTGC_HOME"]
            # The tests' scripts name the volume as an installed instance mounts it.
            command = [a.replace(f"{DATA}/", f"{data}/") for a in command]
            return subprocess.run(command, env=state["env"], cwd=data, timeout=600).returncode
    print(f"a local instance has no `podman {' '.join(argv)}`", file=sys.stderr)
    return 125


class Instance:
    """One app over its own demo data and its own bucket."""

    def __init__(self, data: Path, work: Path, endpoint: str):
        from mtg_collector.tenancy.keycrypt import generate_master_key
        from tests import s3_minio

        data.mkdir()
        self.log = work / f"{data.name}.log"
        bucket = f"mtgc-{data.name}-images"
        s3_minio.make_versioned_bucket(s3_minio.client(endpoint), bucket)
        env = base_env(
            MTGC_HOME=str(data), MTGC_MASTER_KEY=generate_master_key(),
            **s3_minio.aws_env(endpoint, bucket),
        )
        run([*MTG, "setup", "--demo", "--from-fixture", "tests/fixtures/test-data.sqlite"], env)
        shared = str(data / "shared.sqlite")
        run([*MTG, "db", "split", "--shared-out", shared, "--prune"], env)
        env["MTGC_SHARED_DB"] = shared
        self.env = env
        self.port = free_port()
        self.server = spawn(
            [*MTG, "crack-pack-server", "--port", str(self.port), "--https"], env, self.log)


def serve_and_test(pytest_args: list) -> int:
    from tests import s3_minio

    if not Path("/run/.containerenv").exists() or DATA.exists():
        sys.exit(
            f"a local instance is made only in a throwaway container with no {DATA}: "
            "use deploy/test-file.sh or testenv"
        )
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-n", "--numprocesses", type=int, default=0)
    workers = parser.parse_known_args(pytest_args)[0].numprocesses
    dirs = [DATA, *(Path(f"{DATA}-{i}") for i in range(1, workers))]
    # Outside the data: tests look for uploaded files there, and MinIO names its own after them.
    work = Path(tempfile.mkdtemp(prefix="mtgc-local."))

    minio, endpoint = s3_minio.start_minio_process(work)
    instances: list = []
    try:
        with ThreadPoolExecutor(len(dirs)) as pool:
            for made in [pool.submit(Instance, d, work, endpoint) for d in dirs]:
                instances.append(made.result())
        for one in instances:
            wait_for(f"https://127.0.0.1:{one.port}/", one.server, one.log)

        state = work / "instances.json"
        state.write_text(json.dumps([{"port": i.port, "env": i.env} for i in instances]))
        rc = subprocess.run(
            [sys.executable, "-m", "pytest", *pytest_args, "--instance", NAME],
            cwd=REPO_ROOT,
            env={**{k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"},
                 STATE_VAR: str(state)},
            timeout=3600,  # past the longest tier's own bound in .spira/testenv.toml
        ).returncode
        if rc != 0:
            for one in instances:
                tail = one.log.read_text(errors="replace").splitlines()[-60:]
                print(f"==> {one.log.name} (last 60 lines)", *tail, sep="\n")
        return rc
    finally:
        for one in instances:
            stop(one.server)
        stop(minio)


if __name__ == "__main__":
    if sys.argv[1:2] == ["podman"]:
        sys.exit(podman(sys.argv[2:]))
    sys.exit(serve_and_test(sys.argv[1:]))
