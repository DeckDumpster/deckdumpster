"""setup.sh and deploy.sh install only on the declared production host (sp-9qmwuq).

2026-12-02: a builder ran the repo's own documented `setup.sh <inst> --test` on the
Spira host and installed 29 user units. These drive the real scripts with `hostname`,
podman, systemctl and loginctl stubbed on PATH; every stub logs its argv.
"""
import os
import subprocess

import pytest

from tests.deploy_host import PROD_HOST_FILE, REPO_ROOT, install_hostname_stub
from tests.subprocess_run import DEFAULT_TIMEOUT

SETUP = REPO_ROOT / "deploy" / "setup.sh"
DEPLOY = REPO_ROOT / "deploy" / "deploy.sh"
DECLARED = PROD_HOST_FILE.read_text().strip()

LOGGING_STUB = '#!/usr/bin/env bash\necho "$(basename "$0") $*" >> "$STUB_LOG"\n{body}\nexit 0\n'
PODMAN_BODY = 'case "$1" in volume) exit 1 ;; --version) echo "podman version 0.0.0-stub" ;; esac'
LINGER_BODY = "echo Linger=yes"


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("podman", PODMAN_BODY), ("systemctl", ""), ("loginctl", LINGER_BODY)):
        stub = bin_dir / name
        stub.write_text(LOGGING_STUB.format(body=body))
        stub.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "stub.log"
    log.write_text("")

    class Box:
        pass

    b = Box()
    b.home, b.log, b.bin = home, log, bin_dir

    def run(script, *args, hostname=DECLARED, claim=None, runner=None):
        install_hostname_stub(bin_dir, hostname)
        env = dict(os.environ)
        env.pop("MTGC_CI_RUNNER", None)
        env.pop("RUNNER_NAME", None)
        env.update(
            HOME=str(home),
            PATH=f"{bin_dir}:{env['PATH']}",
            XDG_RUNTIME_DIR=str(tmp_path / "run"),
            STUB_LOG=str(log),
            MTGC_DISK_FLOOR_GB="0",
            MTGC_STORE_ROOT="",
            MTGC_FREEZE_DIR=str(tmp_path / "freeze"),
        )
        if claim is not None:
            env["MTGC_CI_RUNNER"] = claim
        if runner is not None:
            env["RUNNER_NAME"] = runner
        return subprocess.run(
            ["bash", str(script), *args], capture_output=True, text=True,
            env=env, cwd=str(REPO_ROOT), timeout=DEFAULT_TIMEOUT,
        )

    b.run = run
    return b


def assert_refused(box, r, host="agent-swarm-test"):
    assert r.returncode != 0, r.stdout + r.stderr
    lines = r.stderr.strip().splitlines()
    assert len(lines) == 1, r.stderr
    assert host in lines[0] and DECLARED in lines[0]
    assert not [p for p in box.home.rglob("*") if p.is_file()], "refusal wrote under $HOME"
    assert box.log.read_text() == "", "a stub was invoked"


def test_setup_refuses_an_undeclared_host(box):
    r = box.run(SETUP, "ykougm-t", "--test", hostname="agent-swarm-test")
    assert_refused(box, r)


@pytest.mark.parametrize("args", [("inst",), ("inst", "--init"), ("prod", "8081")])
def test_setup_refuses_an_undeclared_host_for_every_mode(box, args):
    r = box.run(SETUP, *args, hostname="agent-swarm-test")
    assert_refused(box, r)


def test_deploy_refuses_an_undeclared_host(box):
    quadlet = box.home / ".config/containers/systemd/mtgc-inst.container"
    quadlet.parent.mkdir(parents=True)
    quadlet.write_text("[Container]\n")
    before = quadlet.read_bytes()
    r = box.run(DEPLOY, "inst", hostname="agent-swarm-test")
    assert r.returncode != 0, r.stdout + r.stderr
    lines = r.stderr.strip().splitlines()
    assert len(lines) == 1 and "agent-swarm-test" in lines[0] and DECLARED in lines[0]
    assert quadlet.read_bytes() == before
    assert [p for p in box.home.rglob("*") if p.is_file()] == [quadlet]
    assert box.log.read_text() == ""


def test_ci_runner_claim_admits_a_test_instance(box):
    # No --test: that mode seeds data through real podman, which a stub cannot do.
    r = box.run(SETUP, "ci-test", hostname="ip-10-0-0-1",
                claim="ci-deckdumpster-1-1", runner="ci-deckdumpster-1-1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (box.home / ".config/containers/systemd/mtgc-ci-test.container").is_file()


@pytest.mark.parametrize("runner", [None, "some-other-runner"])
def test_ci_runner_claim_must_match_runner_name(box, runner):
    r = box.run(SETUP, "ci-test", "--test", hostname="ip-10-0-0-1",
                claim="ci-deckdumpster-1-1", runner=runner)
    assert_refused(box, r, host="ip-10-0-0-1")


def test_ci_runner_claim_never_admits_prod(box):
    r = box.run(SETUP, "prod", "8081", hostname="ip-10-0-0-1",
                claim="ci-deckdumpster-1-1", runner="ci-deckdumpster-1-1")
    assert_refused(box, r, host="ip-10-0-0-1")


def test_declared_host_installs(box):
    r = box.run(SETUP, "inst", hostname=DECLARED)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (box.home / ".config/containers/systemd/mtgc-inst.container").is_file()
