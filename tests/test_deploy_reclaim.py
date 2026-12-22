"""deploy/reclaim.sh bounds the build cache and this repo's unused images (sp-nj3mgb).

2026-11-29: a prod deploy was refused at 8G free because 17G of stale build cache
sat on / and nothing removed it. These tests spawn bash with a stubbed podman: the
justified exception to law-a-unit-test-calls-no-binary, because the behaviour under
test is a shell script. TMPDIR points at a temp dir holding a fake build cache.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

from tests.deploy_host import declared_host_env, with_signed_read

from tests.subprocess_run import DEFAULT_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parent.parent
RECLAIM = REPO_ROOT / "deploy" / "reclaim.sh"
DEPLOY = REPO_ROOT / "deploy" / "deploy.sh"

# `podman images` prints 12-character ids and `image inspect` full ones, as the
# real podman does; comparing them naively would delete a kept image.
SERVING = "a" * 64
DEPS = "b" * 64
ORPHAN = "c" * 64

PODMAN_STUB = f"""#!/usr/bin/env bash
# deploy.sh's store shim puts --root/--runroot ahead of the verb.
while [[ "${{1:-}}" == --root* || "${{1:-}}" == --runroot* ]]; do shift; done
printf '%s\\n' "$*" >> "$PODMAN_LOG"
case "$1 ${{2:-}}" in
    "--version "*) echo "podman version 0.0.0-stub" ;;
    "port "*) echo "0.0.0.0:8083" ;;
    "image exists") [ "$3" = mtgc:stopped ]; exit ;;
    "images --filter") printf '%s\\n' {SERVING[:12]} {DEPS[:12]} {ORPHAN[:12]} ;;
    "image inspect")
        case "${{!#}}" in
            mtgc:stopped) echo {ORPHAN} ;;
            mtgc:latest|mtgc:prod) echo {SERVING} ;;
            *deps*) echo {DEPS} ;;
            *) exit 125 ;;
        esac ;;
    "rmi "*) exit "${{RMI_EXIT:-0}}" ;;
esac
exit 0
"""
NOOP_STUB = "#!/usr/bin/env bash\nexit 0\n"
# Echoed to stdout so its order against the script's own lines can be read.
SYSTEMCTL_STUB = '#!/usr/bin/env bash\necho "systemctl $*"\nexit 0\n'


def write_stubs(bin_dir, stubs):
    bin_dir.mkdir()
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    write_stubs(bin_dir, {"podman": PODMAN_STUB})
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    env = declared_host_env(bin_dir)
    env.update(
        HOME=str(tmp_path / "home"),
        PATH=f"{bin_dir}:{env['PATH']}",
        TMPDIR=str(tmpdir),
        PODMAN_LOG=str(tmp_path / "podman.log"),
    )

    class Box:
        cache = tmpdir / f"buildah-cache-{os.getuid()}"

        def __init__(self):
            self.env = env
            self.podman_log = tmp_path / "podman.log"

        def entry(self, name, *ages_in_days):
            """A cache entry with one file per age; directories take the oldest."""
            nested = self.cache / name / "release"
            nested.mkdir(parents=True)
            now = time.time()
            for i, age in enumerate(ages_in_days):
                f = nested / f"obj{i}"
                f.write_bytes(b"x" * 8192)
                os.utime(f, (now - age * 86400,) * 2)
            for d in (nested, nested.parent):
                os.utime(d, (now - max(ages_in_days) * 86400,) * 2)
            return self.cache / name

        def run(self, *args):
            return subprocess.run(
                ["bash", str(RECLAIM), *args], capture_output=True, text=True,
                env=env, cwd=str(REPO_ROOT), timeout=DEFAULT_TIMEOUT,
            )

        def rmi_calls(self):
            return [c for c in self.podman_log.read_text().splitlines() if c.startswith("rmi")]

    return Box()


def lines_about(r, text):
    return [line for line in r.stdout.splitlines() if text in line]


def test_stale_cache_entry_is_removed_and_named_with_its_size(box):
    stale = box.entry("pkdump-target-old", 8, 8)
    live = box.entry("app", 8, 0)
    r = box.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert not stale.exists()
    assert live.exists()
    [line] = lines_about(r, "pkdump-target-old")
    assert line.startswith("reclaim: cache pkdump-target-old ") and line.endswith(" removed")
    assert line.split()[3][0].isdigit()
    assert lines_about(r, "cache app") == []
    [end] = lines_about(r, "reclaim: freed")
    assert "(cache 1 entries, images " in end
    assert " free " in end and " -> " in end


def test_dry_run_names_the_stale_entry_and_removes_nothing(box):
    stale = box.entry("pkdump-target-old", 8)
    live = box.entry("app", 0)
    r = box.run("--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert stale.exists() and live.exists()
    assert lines_about(r, "cache pkdump-target-old ")
    assert lines_about(r, "cache app") == []
    assert box.rmi_calls() == []
    assert lines_about(r, "reclaim: freed") == []


def test_a_cache_removal_that_fails_is_printed_and_counted(box, tmp_path):
    stale = box.entry("pkdump-target-old", 8)
    write_stubs(tmp_path / "badrm", {"rm": "#!/usr/bin/env bash\nexit 1\n"})
    box.env["PATH"] = f"{tmp_path / 'badrm'}:{box.env['PATH']}"
    r = box.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert stale.exists()
    assert lines_about(r, "cache pkdump-target-old removal failed")
    assert lines_about(r, "failed 1")
    assert "(cache 0 entries" in r.stdout


def test_an_entry_that_cannot_be_walked_is_not_judged_stale(box, tmp_path):
    entry = box.entry("unreadable", 8)
    write_stubs(tmp_path / "badfind", {"find": (
        '#!/usr/bin/env bash\n'
        'case "$*" in *-newermt*) exit 1 ;; esac\n'
        'exec /usr/bin/find "$@"\n'
    )})
    box.env["PATH"] = f"{tmp_path / 'badfind'}:{box.env['PATH']}"
    r = box.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert entry.exists()
    assert lines_about(r, "cache unreadable")
    assert lines_about(r, "failed 1")


def test_only_the_unused_image_is_removed_and_never_by_force(box):
    r = box.run("--keep", "mtgc:latest", "--keep", "mtgc:prod", "--keep", "ghcr.io/x/deps:1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.rmi_calls() == [f"rmi {ORPHAN[:12]}"]
    assert ("images --filter label=cards.dumpster.mtgc.build=1 --filter until=168h "
            "--format {{.ID}}") in box.podman_log.read_text().splitlines()
    assert "images 1)" in r.stdout


def test_a_refused_image_removal_counts_it_as_kept(box):
    box.env["RMI_EXIT"] = "1"
    r = box.run("--keep", "mtgc:latest", "--keep", "ghcr.io/x/deps:1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert lines_about(r, f"image {ORPHAN[:12]} kept")
    assert lines_about(r, "images kept 1 after")
    assert "images 0)" in r.stdout


def test_a_keep_ref_that_cannot_be_resolved_removes_no_image(box):
    r = box.run("--keep", "mtgc:typo")
    assert r.returncode != 0
    assert box.rmi_calls() == []


def test_the_image_of_a_stopped_instance_with_a_unit_is_kept(box):
    units = Path(box.env["HOME"]) / ".config/containers/systemd"
    units.mkdir(parents=True)
    (units / "mtgc-stopped.container").write_text("")
    r = box.run("--keep", "mtgc:latest", "--keep", "ghcr.io/x/deps:1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.rmi_calls() == []


def test_a_missing_cache_directory_is_named_and_is_not_an_error(box):
    r = box.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"reclaim: no build cache at {box.cache}" in r.stdout
    assert lines_about(r, "reclaim: freed")


@pytest.fixture
def host(tmp_path):
    """The `host` shape from test_deploy_freeze.py: an existing prod instance."""
    bin_dir = tmp_path / "bin"
    write_stubs(bin_dir, {
        "podman": PODMAN_STUB,
        "systemctl": SYSTEMCTL_STUB,
        "loginctl": NOOP_STUB,
        "curl": with_signed_read(NOOP_STUB),
        "sleep": NOOP_STUB,
    })
    home = tmp_path / "home"
    (home / ".config/containers/systemd").mkdir(parents=True)
    (home / ".config/containers/systemd/mtgc-prod.container").write_text("")
    (tmp_path / "tmp").mkdir()
    env = declared_host_env(bin_dir)
    env.update(
        TMPDIR=str(tmp_path / "tmp"),
        HOME=str(home),
        PATH=f"{bin_dir}:{env['PATH']}",
        XDG_RUNTIME_DIR=str(tmp_path / "run"),
        PODMAN_LOG=str(tmp_path / "podman.log"),
        MTGC_DISK_FLOOR_GB="0",
        MTGC_STORE_ROOT=str(tmp_path / "store"),
        MTGC_FREEZE_DIR=str(tmp_path / "freeze"),
    )
    return env, tmp_path / "podman.log"


def test_deploy_reclaims_after_the_restart_and_keeps_its_images(host):
    env, podman_log = host
    r = subprocess.run(
        ["bash", str(DEPLOY), "prod"], capture_output=True, text=True,
        env=env, cwd=str(REPO_ROOT), timeout=DEFAULT_TIMEOUT,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    restart = r.stdout.index("systemctl --user restart mtgc-prod")
    assert r.stdout.index("reclaim: freed") > restart
    calls = podman_log.read_text().splitlines()
    kept = [c.split()[-1] for c in calls if c.startswith("image inspect --format {{.Id}} ")]
    assert kept[:2] == ["mtgc:latest", "mtgc:prod"]
    assert "deckdumpster-deps:" in kept[2]
    assert [c for c in calls if c.startswith("rmi")] == [f"rmi {ORPHAN[:12]}"]
