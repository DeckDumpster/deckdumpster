"""A production cutover can freeze deploys; deploy.sh must honour it (sp-4vlkdc).

2026-10-14: a merge during the multi-tenancy cutover ran `deploy.sh prod`, which
restarted mtgc-prod mid-migration. These drive the real deploy.sh with podman and
systemctl stubbed, and assert the unit is never restarted while a marker exists.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

from tests.deploy_host import declared_host_env, with_signed_read

from tests.subprocess_run import DEFAULT_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY = REPO_ROOT / "deploy" / "deploy.sh"
FREEZE = REPO_ROOT / "deploy" / "freeze.sh"

# The store flags (--root/--runroot, <value>) precede the subcommand when
# MTGC_STORE_ROOT is set, so they are dropped before the subcommand is read.
PODMAN_STUB = """#!/usr/bin/env bash
while [ "${1#--}" != "$1" ] && [ "$1" != "--version" ]; do shift 2; done
printf '%s\\n' "$*" >> "$PODMAN_LOG"
case "$1" in
    --version) echo "podman version 0.0.0-stub" ;;
    port) echo "0.0.0.0:8083" ;;
    build) exit "${PODMAN_BUILD_EXIT:-0}" ;;
esac
exit 0
"""
NOOP_STUB = "#!/usr/bin/env bash\nexit 0\n"
SYSTEMCTL_STUB = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$SYSTEMCTL_LOG"\nexit 0\n'
CURL_STUB = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$CURL_LOG"\nexit 0\n'


@pytest.fixture
def host(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("podman", PODMAN_STUB),
        ("systemctl", SYSTEMCTL_STUB),
        ("loginctl", NOOP_STUB),
        ("curl", with_signed_read(CURL_STUB)),
    ):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    home = tmp_path / "home"
    (home / ".config/containers/systemd").mkdir(parents=True)
    # An existing instance: the Quadlet is there, so deploy.sh takes the
    # rebuild-and-restart path.
    (home / ".config/containers/systemd/mtgc-prod.container").write_text("")
    # A deploy that gets past the build ends in reclaim.sh, which removes stale
    # entries from the build cache under TMPDIR: never let that be the host's.
    (tmp_path / "tmp").mkdir()
    env = declared_host_env(bin_dir)
    env.update(
        TMPDIR=str(tmp_path / "tmp"),
        HOME=str(home),
        PATH=f"{bin_dir}:{env['PATH']}",
        XDG_RUNTIME_DIR=str(tmp_path / "run"),
        SYSTEMCTL_LOG=str(tmp_path / "systemctl.log"),
        CURL_LOG=str(tmp_path / "curl.log"),
        PODMAN_LOG=str(tmp_path / "podman.log"),
        MTGC_STORE_ROOT=str(tmp_path / "store"),
        MTGC_FREEZE_DIR=str(tmp_path / "freeze"),
        PUSHOVER_TOKEN="t",
        PUSHOVER_USER="u",
        PUSHOVER_API_URL="https://pushover.example/m.json",
    )

    class Host:
        def __init__(self):
            self.bin = bin_dir
            self.env = env
            self.systemctl_log = tmp_path / "systemctl.log"
            self.curl_log = tmp_path / "curl.log"
            self.podman_log = tmp_path / "podman.log"
            self.marker = tmp_path / "freeze" / "freeze-prod"

        def run(self, script, *args):
            return subprocess.run(
                ["bash", str(script), *args],
                capture_output=True, text=True, env=env,
                cwd=str(REPO_ROOT), timeout=DEFAULT_TIMEOUT,
            )

        def image_builds(self):
            calls = self.podman_log.read_text().splitlines()
            return [c for c in calls if c.startswith("build -t mtgc:latest ")]

        def restarts(self):
            if not self.systemctl_log.exists():
                return []
            return [c for c in self.systemctl_log.read_text().splitlines() if " restart " in f" {c} "]

    return Host()


def freeze(host, until):
    r = host.run(FREEZE, "set", "prod", "--holder", "concierge",
                 "--reason", "tenant cutover", "--until", str(until))
    assert r.returncode == 0, r.stderr


def proceeds_past_freeze(host, r):
    """deploy.sh is run with a failing image build, so a deploy the freeze lets
    through stops there, before any restart. The decision under test is the
    freeze; the rest of the deploy path is not this helper's subject."""
    assert "DEPLOY FROZEN" not in r.stderr
    assert r.returncode != 0
    assert len(host.image_builds()) == 1
    assert host.restarts() == []


def test_deploy_without_marker_proceeds_as_before(host):
    host.env["PODMAN_BUILD_EXIT"] = "1"
    proceeds_past_freeze(host, host.run(DEPLOY, "prod"))


def test_deploy_with_marker_refuses_and_does_not_restart(host):
    freeze(host, int(time.time()) + 3600)
    r = host.run(DEPLOY, "prod")
    assert r.returncode != 0
    assert "DEPLOY FROZEN" in r.stderr
    assert "concierge" in r.stderr and "tenant cutover" in r.stderr
    assert host.restarts() == []


def test_clearing_the_marker_lets_deploy_proceed(host):
    host.env["PODMAN_BUILD_EXIT"] = "1"
    freeze(host, int(time.time()) + 3600)
    assert host.run(FREEZE, "clear", "prod").returncode == 0
    proceeds_past_freeze(host, host.run(DEPLOY, "prod"))


def test_stale_marker_still_blocks_and_alarms(host):
    freeze(host, int(time.time()) - 10)
    r = host.run(DEPLOY, "prod")
    assert r.returncode != 0 and host.restarts() == []
    alarm = host.run(FREEZE, "alarm", "prod")
    assert alarm.returncode == 1
    assert "overdue" in host.curl_log.read_text()


def test_alarm_is_quiet_within_the_window_and_without_a_marker(host):
    assert host.run(FREEZE, "alarm", "prod").returncode == 0
    freeze(host, int(time.time()) + 3600)
    assert host.run(FREEZE, "alarm", "prod").returncode == 0
    assert not host.curl_log.exists()


def test_a_second_freeze_does_not_overwrite_the_first(host):
    freeze(host, int(time.time()) + 3600)
    r = host.run(FREEZE, "set", "prod", "--holder", "x", "--reason", "y",
                 "--until", str(int(time.time()) + 60))
    assert r.returncode != 0
    assert "concierge" in host.marker.read_text()


# Every df reading is 1G free on /, in whichever column is asked for.
DF_FULL_STUB = """#!/usr/bin/env bash
for arg in "$@"; do
    case "$arg" in
        --output=avail) printf 'Avail\\n1048576\\n'; exit 0 ;;
        --output=source) printf 'Filesystem\\n/dev/prod\\n'; exit 0 ;;
        --output=target) printf 'Mounted on\\n/\\n'; exit 0 ;;
        --output=pcent) printf 'Use%%\\n99%%\\n'; exit 0 ;;
    esac
done
printf 'Filesystem Size Used Avail Use%% Mounted on\\n/dev/prod 98G 97G 1G 99%% /\\n'
"""


def test_a_nearly_full_disk_does_not_refuse_a_deploy(host):
    for name, body in (("df", DF_FULL_STUB), ("sleep", NOOP_STUB)):
        (host.bin / name).write_text(body)
        (host.bin / name).chmod(0o755)
    host.env.pop("MTGC_DISK_FLOOR_GB", None)

    r = host.run(DEPLOY, "prod")

    assert r.returncode == 0, r.stdout + r.stderr
    assert len(host.restarts()) == 1
    assert "floor" not in r.stdout + r.stderr


def test_a_failed_build_never_restarts_the_running_service(host):
    """`set -e` is what protects the live service from a build that ran out."""
    host.env["PODMAN_BUILD_EXIT"] = "1"

    r = host.run(DEPLOY, "prod")

    assert r.returncode != 0, r.stdout + r.stderr
    assert len(host.image_builds()) == 1
    assert host.restarts() == []
