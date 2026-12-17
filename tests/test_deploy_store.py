"""MTGC_STORE_ROOT: an opt-in alternate container store (de-3mo).

Rootless Podman's store lives under `$HOME`, which on the deployment box is the
disk prod runs from. `MTGC_STORE_ROOT` points non-prod container storage at
another filesystem via `--root`/`--runroot`.

Two properties carry the whole design, and both are tested here:

* **Unset is a strict no-op.** Prod never opts in, so prod's generated units and
  every podman call must come out exactly as they did before `deploy/store-lib.sh`
  existed. A host `store.env` that opts in must not change that either: `setup.sh`
  reads that file for every instance except `prod`, which it excludes by name
  (de-oqu).
* **The unit is the record.** An instance's Quadlet names the store it lives in,
  and `teardown.sh` / `prune-instances.sh` read it back, so they never remove the
  record while leaving the image and volume somewhere they can no longer be found.

These drive the real scripts with podman/systemd/loginctl stubbed out, so they
exercise the same code paths a deploy triggers. The podman stub logs its argv,
which is how "was this call scoped to the right store" is asserted.
"""

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from tests.deploy_host import declared_host_env

from tests.subprocess_run import DEFAULT_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY = REPO_ROOT / "deploy"
SETUP = DEPLOY / "setup.sh"
TEARDOWN = DEPLOY / "teardown.sh"
PRUNE = DEPLOY / "prune-instances.sh"
STORE_TEARDOWN = DEPLOY / "store-teardown.sh"
STORE_LIB = DEPLOY / "store-lib.sh"

# Logs every invocation, then behaves like the stub in test_deploy_regeneration:
# `volume` fails so setup.sh does not splice in the shared reference volume.
# The store flags come first when a store is active, so they are shifted off
# before the subcommand is inspected.
PODMAN_STUB = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$PODMAN_LOG"
while [ $# -gt 0 ]; do
    case "$1" in
        --root=*|--runroot=*) shift ;;
        *) break ;;
    esac
done
case "${1:-}" in
    volume) exit 1 ;;
    --version) echo "podman version 0.0.0-stub" ;;
esac
exit 0
"""

NOOP_STUB = "#!/usr/bin/env bash\nexit 0\n"
# Records what a script asked systemd to do when $SYSTEMCTL_LOG names a file,
# and is the NOOP_STUB otherwise — so every existing test is unaffected and a
# test that cares about the sequence can ask for it.
SYSTEMCTL_STUB = (
    "#!/usr/bin/env bash\n"
    '[ -n "${SYSTEMCTL_LOG:-}" ] && printf \'%s\\n\' "$*" >> "$SYSTEMCTL_LOG"\n'
    "exit 0\n"
)
LINGER_STUB = "#!/usr/bin/env bash\necho 'Linger=yes'\nexit 0\n"


class Host:
    """A fake box: stubbed podman/systemctl/loginctl and an empty $HOME."""

    def __init__(self, tmp_path, podman_stub=PODMAN_STUB):
        self.tmp_path = tmp_path
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir(exist_ok=True)
        for name, body in (
            ("podman", podman_stub),
            ("systemctl", SYSTEMCTL_STUB),
            ("loginctl", LINGER_STUB),
        ):
            stub = bin_dir / name
            stub.write_text(body)
            stub.chmod(0o755)

        self.home = tmp_path / "home"
        self.home.mkdir(exist_ok=True)
        self.log = tmp_path / "podman.log"
        self.log.write_text("")
        self.store = tmp_path / "store"

        self.env = declared_host_env(bin_dir)
        self.env["HOME"] = str(self.home)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        self.env["XDG_RUNTIME_DIR"] = str(tmp_path / "run")
        self.env["PODMAN_LOG"] = str(self.log)
        # Inherited from the developer's own shell it would silently opt every
        # test into a real store. Since de-xz8, CI's own deploy/ci.sh activates
        # a real store before `uv run pytest` even starts -- inherited unpopped,
        # mtgc_store_activate's own idempotency guard (store-lib.sh: "already
        # activated if MTGC_STORE_PREV_TMPDIR is set") saw that flag already
        # set from ci.sh's real activation and skipped moving TMPDIR at all, so
        # a subprocess here saw the CI runner's real, unmoved TMPDIR instead of
        # one derived from this fixture's own tmp_path-based store (de-af5w).
        self.env.pop("MTGC_STORE_ROOT", None)
        self.env.pop("MTGC_STORE_GLOBAL_ARGS", None)
        # deploy.sh ends in reclaim.sh, which removes stale entries from the
        # build cache under TMPDIR: never let that be the host's (sp-nj3mgb).
        (tmp_path / "tmp").mkdir()
        self.env["TMPDIR"] = str(tmp_path / "tmp")
        self.env.pop("MTGC_STORE_PREV_TMPDIR", None)

    def run(self, script, *args, store=None, check=True, env_extra=None):
        env = dict(self.env)
        if store is not None:
            env["MTGC_STORE_ROOT"] = str(store)
        env.update(env_extra or {})
        result = subprocess.run(
            ["bash", str(script), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(REPO_ROOT),
            timeout=DEFAULT_TIMEOUT,
        )
        if check:
            assert result.returncode == 0, result.stdout + result.stderr
        return result

    def setup(self, *args, **kw):
        return self.run(SETUP, *args, **kw)

    def calls(self):
        return [ln for ln in self.log.read_text().splitlines() if ln]

    def quadlet(self, instance):
        return self.home / ".config/containers/systemd" / f"mtgc-{instance}.container"

    def service(self, prefix, instance):
        return self.home / ".config/systemd/user" / f"{prefix}-{instance}.service"

    def store_env(self):
        return self.home / ".config/mtgc/store.env"


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


# --- Unset means unchanged -------------------------------------------------


def test_unset_leaves_the_quadlet_without_a_store(host):
    """Prod never opts in, so prod's unit must carry no GlobalArgs at all."""
    host.setup("inst", "8083")

    assert "GlobalArgs" not in host.quadlet("inst").read_text()


def test_unset_leaves_every_podman_call_unflagged(host):
    host.setup("inst", "8083")

    assert host.calls(), "expected the stub to have recorded something"
    for call in host.calls():
        assert "--root=" not in call
        assert "--runroot=" not in call


def test_unset_leaves_the_timer_units_unflagged(host):
    host.setup("inst", "8083")

    text = host.service("mtgc-prices", "inst").read_text()
    assert "ExecStart=podman run --rm " in text
    assert "--entrypoint mtg localhost/mtgc:inst data fetch-prices --force" in text
    assert "--root=" not in text


def _opt_in(host):
    conf = host.store_env()
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(f"MTGC_STORE_ROOT={host.store}\n")
    return conf


def test_setup_ignores_a_store_env_that_opts_in_for_prod(host):
    """THE PROD GUARANTEE. setup.sh installs prod, so a host config file does
    not get to decide where prod's 19 G data volume lives. de-3mo bought this by
    having setup.sh never read store.env at all; de-oqu makes it an
    instance-name check instead, because the file-is-unreadable version enforced
    the store on the CI path only. Same guarantee, stated positively."""
    _opt_in(host)

    host.setup("prod", "8081")

    assert "GlobalArgs" not in host.quadlet("prod").read_text()
    for call in host.calls():
        assert "--root=" not in call


def test_setup_reads_a_store_env_that_opts_in_for_non_prod(host):
    """de-oqu. The documented way to bring an instance up is a by-hand
    `bash deploy/setup.sh <inst> --test`, which never goes through ci.yml. If
    that path ignores the box's store.env then MTGC_STORE_ROOT is enforced on
    the CI path only, and the largest non-prod producer of container bytes on
    the box keeps writing them to the disk prod runs from."""
    _opt_in(host)

    host.setup("inst", "8083")

    unit = host.quadlet("inst").read_text()
    assert f"GlobalArgs=--root={host.store}/storage" in unit
    assert _flags(host), host.calls()


def test_an_explicit_empty_store_root_overrides_the_host_config(host):
    """How a single run opts back out on a box that opted in. An explicit value
    wins over the file even when it is empty — `unset` and `set to nothing` are
    different statements, and only the first one means "no opinion"."""
    _opt_in(host)

    host.setup("inst", "8083", store="")

    assert "GlobalArgs" not in host.quadlet("inst").read_text()
    for call in host.calls():
        assert "--root=" not in call


def test_an_existing_default_store_instance_ignores_a_later_opt_in(host):
    """The unit is the record, and it outranks host config. Adopting an
    unstamped unit is a positive statement — "the default store" — so a
    store.env added after the instance was created must not move its image and
    volume out from under it, leaving the unit pointing at neither."""
    host.setup("inst", "8083")
    original = host.quadlet("inst").read_text()
    _opt_in(host)
    host.log.write_text("")

    host.setup("inst", "8083")

    assert host.quadlet("inst").read_text() == original
    for call in host.calls():
        assert "--root=" not in call


def test_setup_scaffolds_store_env_commented_out(host):
    """The knob is visible on a new box without changing anything."""
    host.setup("inst", "8083")

    text = host.store_env().read_text()
    assert "#MTGC_STORE_ROOT=" in text
    assert not any(
        line.startswith("MTGC_STORE_ROOT=") for line in text.splitlines()
    )


def test_setup_does_not_clobber_an_existing_store_env(host):
    # A real (writable) directory, because setup.sh now acts on what it reads
    # here rather than only scaffolding it.
    chosen = host.tmp_path / "chosen"
    conf = host.store_env()
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(f"MTGC_STORE_ROOT={chosen}\n")

    host.setup("inst", "8083")

    assert conf.read_text() == f"MTGC_STORE_ROOT={chosen}\n"


# --- Set means the store is used, everywhere -------------------------------


def _flags(host):
    graph = host.store / "storage"
    return [c for c in host.calls() if f"--root={graph} --runroot=" in c]


def test_set_stamps_the_quadlet_with_the_store(host):
    host.setup("inst", "8083", store=host.store)

    unit = host.quadlet("inst").read_text()
    line = next(ln for ln in unit.splitlines() if ln.startswith("GlobalArgs="))
    assert f"--root={host.store}/storage" in line
    assert "--runroot=" in line
    # systemd reads the unit top-down; the key has to be inside [Container].
    assert unit.index("[Container]") < unit.index("GlobalArgs=")
    assert unit.index("GlobalArgs=") < unit.index("[Service]")


def test_set_scopes_the_build_and_the_tag(host):
    host.setup("inst", "8083", store=host.store)

    scoped = _flags(host)
    assert any(" build " in c for c in scoped), host.calls()
    assert any(" tag " in c for c in scoped), host.calls()


def test_set_scopes_every_podman_call_after_activation(host):
    """A shim rather than an argument per call site, precisely so that missing
    one is impossible. `podman --version` runs before activation by design."""
    host.setup("inst", "8083", store=host.store)

    unscoped = [
        c for c in host.calls() if "--root=" not in c and not c.startswith("--version")
    ]
    assert unscoped == [], unscoped


def test_set_flags_the_timer_units(host):
    """systemd does not inherit our PATH, so the shim cannot reach them."""
    host.setup("inst", "8083", store=host.store)

    text = host.service("mtgc-prices", "inst").read_text()
    assert f"ExecStart=podman --root={host.store}/storage --runroot=" in text
    assert "--entrypoint mtg localhost/mtgc:inst data fetch-prices --force" in text


def test_set_flags_every_podman_in_a_multi_execstart_chain_unit(host):
    """mtgc-land runs two job containers, one ExecStart each; the stamp has to
    reach both, not just the first."""
    host.setup("inst", "8083", store=host.store)

    text = host.service("mtgc-land", "inst").read_text()
    assert text.count(f"podman --root={host.store}/storage") == 2


def test_the_backup_timer_has_no_podman_to_flag(host):
    """It runs backup.sh, which adopts the instance itself."""
    host.setup("inst", "8083", store=host.store)

    assert "--root=" not in host.service("mtgc-backup", "inst").read_text()


def test_the_runroot_is_keyed_to_the_graph_root(host):
    """Two stores sharing a runroot would drop each other's mount records, and
    prod is one of those stores."""
    other = host.tmp_path / "other-store"
    host.setup("a", "8083", store=host.store)
    host.setup("b", "8084", store=other)

    def runroot(instance):
        unit = host.quadlet(instance).read_text()
        line = next(ln for ln in unit.splitlines() if ln.startswith("GlobalArgs="))
        return line.split("--runroot=")[1].strip()

    assert runroot("a") != runroot("b")


def _activate(host, *, path_only=False, script=None):
    """Run a command in a shell that has the store, one of the two ways a shell
    can get it: the documented source-and-activate, or PATH alone."""
    inherit = (
        'export PATH="$MTGC_STORE_ROOT/bin:$PATH"'
        if path_only
        else f". {DEPLOY}/store-lib.sh && mtgc_store_activate"
    )
    return subprocess.run(
        ["bash", "-c", f"{inherit}{'; ' if path_only else ' && '}{script or 'true'}"],
        capture_output=True,
        text=True,
        env={**host.env, "MTGC_STORE_ROOT": str(host.store)},
        cwd=str(REPO_ROOT),
        timeout=DEFAULT_TIMEOUT,
    )


def test_a_path_only_activation_still_stamps_the_quadlet(host):
    """de-nu5. `export PATH="$MTGC_STORE_ROOT/bin:$PATH"` is enough to put every
    podman call in the store — that is the whole point of the shim, and it is
    what mtgc_store_is_activated already reads as "in a store". The flags have
    to be derived from the store root rather than assumed to have been exported
    by an ancestor, or setup.sh renders a unit with no GlobalArgs=: systemd goes
    to the DEFAULT store, finds no image, and sits in a restart loop pinging
    localhost:443 while the image is in the alternate store."""
    _activate(host)  # a first activation, which is what writes the shim to disk

    result = _activate(host, path_only=True, script=f"bash {SETUP} inst 8083")
    assert result.returncode == 0, result.stdout + result.stderr

    unit = host.quadlet("inst").read_text()
    line = next(ln for ln in unit.splitlines() if ln.startswith("GlobalArgs="))
    assert f"--root={host.store}/storage" in line


def test_a_path_only_activation_flags_the_timer_units(host):
    """Same omission, one step further out: unflagged timers fire against the
    default store and fail with "no such container"."""
    _activate(host)

    result = _activate(host, path_only=True, script=f"bash {SETUP} inst 8083")
    assert result.returncode == 0, result.stdout + result.stderr

    text = host.service("mtgc-prices", "inst").read_text()
    assert f"ExecStart=podman --root={host.store}/storage --runroot=" in text


def test_a_path_only_activation_moves_tmpdir(host):
    """Build staging is why TMPDIR moves at all: left at its default it lands on
    /var/tmp, the disk prod runs from. A script reached this way — setup.sh is
    one — sources this file and activates like any other, so it is the activate
    call that has to move TMPDIR, not the ancestor that never made one."""
    _activate(host)

    result = _activate(
        host,
        path_only=True,
        script=f'. {DEPLOY}/store-lib.sh && mtgc_store_activate && printf %s "$TMPDIR"',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == f"{host.store}/tmp"


def test_a_nested_activation_keeps_the_original_tmpdir_to_restore(host):
    """TMPDIR is moved by whichever activation gets there first; a second one
    inside the same tree must not record the store's own tmp as the value
    mtgc_store_deactivate puts back."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            f". {DEPLOY}/store-lib.sh && mtgc_store_activate && mtgc_store_activate "
            f"&& mtgc_store_deactivate && printf %s \"$TMPDIR\"",
        ],
        capture_output=True,
        text=True,
        env={**host.env, "MTGC_STORE_ROOT": str(host.store), "TMPDIR": "/var/tmp"},
        cwd=str(REPO_ROOT),
        timeout=DEFAULT_TIMEOUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "/var/tmp"


def test_a_shim_on_path_that_is_gone_is_refused(host):
    """What a shell that ran mtgc_store_teardown looks like: the shim lived
    inside the store root it deleted. Proceeding would stamp units for a store
    that no longer exists while `podman` resolved to the real one on the default
    store — the split this file exists to prevent."""
    _activate(host)
    (host.store / "bin" / "podman").unlink()

    result = _activate(host, path_only=True, script=f"bash {SETUP} inst 8083")

    assert result.returncode != 0
    assert "no podman shim" in result.stdout + result.stderr
    assert not host.quadlet("inst").exists()


def test_a_teardown_after_the_shim_is_gone_refuses(host):
    """The sharp end of the same check. Every removal in mtgc_store_teardown is
    a bare `podman` that relies on the shim for its scoping, and every one ends
    in `|| true`. With the shim deleted but its directory still on PATH, the
    shell resolves `podman` to the real one on the DEFAULT store — prod's — and
    `rm -af` / `volume rm -af` / `rmi -af` run there, silently."""
    _activate(host)
    (host.store / "bin" / "podman").unlink()
    host.log.write_text("")

    result = _activate(
        host,
        path_only=True,
        script=f". {DEPLOY}/store-lib.sh && mtgc_store_teardown",
    )

    assert result.returncode != 0
    assert "no podman shim" in result.stdout + result.stderr
    assert host.calls() == [], host.calls()


def test_a_relative_store_root_is_refused(host):
    result = host.setup("inst", "8083", store="relative/dir", check=False)

    assert result.returncode != 0
    assert "must be an absolute path" in result.stdout + result.stderr


def test_a_store_root_with_shell_metacharacters_is_refused(host):
    """It is pasted into a systemd unit and a sed replacement; a truncated
    GlobalArgs would send systemd to the default store — prod's."""
    result = host.setup("inst", "8083", store="/tmp/a b|c", check=False)

    assert result.returncode != 0
    assert "may only contain" in result.stdout + result.stderr


def test_the_root_filesystem_is_refused_as_a_store(host):
    result = host.setup("inst", "8083", store="/", check=False)

    assert result.returncode != 0
    assert "must not be /" in result.stdout + result.stderr


# --- The unit is the record ------------------------------------------------


def test_an_existing_instance_keeps_the_store_it_was_created_in(host):
    """Re-running setup.sh is how unit changes reach an instance. It must not
    move the image and volume into whatever store the calling shell had."""
    host.setup("inst", "8083", store=host.store)
    original = host.quadlet("inst").read_text()

    host.setup("inst", "8083")  # no MTGC_STORE_ROOT this time

    assert host.quadlet("inst").read_text() == original


def test_teardown_removes_from_the_store_the_unit_names(host):
    """With no MTGC_STORE_ROOT in the environment at all."""
    host.setup("inst", "8083", store=host.store)
    host.log.write_text("")

    host.run(TEARDOWN, "inst", "--purge")

    graph = f"--root={host.store}/storage"
    assert any(graph in c and " rmi " in c for c in host.calls()), host.calls()
    assert any(graph in c and " volume rm " in c for c in host.calls()), host.calls()


def test_teardown_of_an_unstamped_instance_drops_an_inherited_store(host):
    """An unstamped unit is a statement, not a missing value. A shell that had
    activated a store, tearing down an instance that is not in one — CI cleaning
    up after itself — must fall back OUT of the store, not through it: aiming
    the removals at a store the instance was never in makes both no-op through
    their `|| true`, and then teardown deletes the unit, the only record of
    where the image and volume actually are."""
    host.setup("plain", "8083")
    host.log.write_text("")

    # Not `MTGC_STORE_ROOT=... bash teardown.sh`, which is an explicit decision
    # about this instance (below). This is a PARENT that activated: the shim is
    # on PATH, and that is an inherited store, which the unit outranks.
    result = subprocess.run(
        [
            "bash",
            "-c",
            f". {DEPLOY}/store-lib.sh && mtgc_store_activate "
            f"&& bash {TEARDOWN} plain --purge",
        ],
        capture_output=True,
        text=True,
        env={**host.env, "MTGC_STORE_ROOT": str(host.store)},
        cwd=str(REPO_ROOT),
        timeout=DEFAULT_TIMEOUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    removals = [c for c in host.calls() if "rmi " in c or "volume rm " in c]
    assert removals, host.calls()
    for call in removals:
        assert "--root=" not in call, call


def test_an_explicit_store_overrides_a_missing_record(host):
    """The escape hatch for a unit that is wrong: an EXPLICIT variable with no
    shim on PATH is a decision about this instance, and still wins."""
    host.setup("inst", "8083")
    unit = host.quadlet("inst")
    unit.write_text(
        "\n".join(
            ln for ln in unit.read_text().splitlines() if not ln.startswith("GlobalArgs=")
        )
    )
    host.log.write_text("")

    host.run(TEARDOWN, "inst", "--purge", store=host.store)

    assert any(f"--root={host.store}/storage" in c for c in host.calls()), host.calls()


# --- prune-instances -------------------------------------------------------

# Reports a container as running only when the call carries the store flags, so
# an instance in an alternate store looks stopped to anything asking the default
# store. Discovery output is empty; the candidate comes from the Quadlet scan.
PRUNE_PODMAN_STUB = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$PODMAN_LOG"
SCOPED=false
while [ $# -gt 0 ]; do
    case "$1" in
        --root=*|--runroot=*) SCOPED=true; shift ;;
        *) break ;;
    esac
done
case "${1:-}" in
    inspect) [ "$SCOPED" = "true" ] && echo "true" || echo "" ;;
    images|volume) ;;
esac
exit 0
"""


@pytest.fixture
def prune_host(tmp_path):
    return Host(tmp_path, podman_stub=PRUNE_PODMAN_STUB)


def test_prune_does_not_orphan_a_running_alternate_store_instance(prune_host):
    """The running-container check is what protects live instances. Asking the
    wrong store answers "not running", and the instance is then removed out from
    under itself."""
    prune_host.setup("inst", "8083", store=prune_host.store)
    prune_host.log.write_text("")

    result = prune_host.run(PRUNE)  # no MTGC_STORE_ROOT

    assert "inst (running)" in result.stdout, result.stdout
    assert prune_host.quadlet("inst").exists()
    assert not any(" rmi " in c for c in prune_host.calls())


def test_prune_removes_an_orphans_artifacts_before_its_unit(prune_host):
    """The unit is the only record of where the image and volume are."""
    prune_host.setup("inst", "8083", store=prune_host.store)
    # Nothing running: strip the flags so the stub reports "not running".
    stub = prune_host.tmp_path / "bin" / "podman"
    stub.write_text(PRUNE_PODMAN_STUB.replace('echo "true"', 'echo ""'))
    stub.chmod(0o755)
    prune_host.log.write_text("")

    prune_host.run(PRUNE)

    graph = f"--root={prune_host.store}/storage"
    assert any(graph in c and " rmi " in c for c in prune_host.calls()), prune_host.calls()
    assert any(
        graph in c and " volume rm " in c for c in prune_host.calls()
    ), prune_host.calls()
    assert not prune_host.quadlet("inst").exists()


# --- The rootless-netns repair ---------------------------------------------
#
# Podman 4.9 lets one rootless store's cleanup delete the scaffolding directory
# BOTH stores share, leaving the other holding a netns file that still looks
# valid and mounts into nothing — permanently, and silently. The repair drops
# our own store's stale netns name so podman rebuilds it.
#
# deckdumpster's Quadlet template sets no Network=, so nothing here creates that
# scaffolding today and a live run never reaches either branch. These drive the
# function directly, under the same `set -euo pipefail` every deploy script uses,
# because a guard that has never executed is a guard nobody has checked.


def _netns_case(host, scaffolding: bool):
    rundir = host.tmp_path / "run"
    script = f"""
        set -euo pipefail
        . {STORE_LIB}
        export XDG_RUNTIME_DIR={rundir}
        export MTGC_STORE_ROOT={host.store}
        mkdir -p "$XDG_RUNTIME_DIR/netns"
        touch "$XDG_RUNTIME_DIR/netns/$(mtgc_store_netns_name "$MTGC_STORE_ROOT/storage")"
        {'mkdir -p "$XDG_RUNTIME_DIR/libpod/tmp/rootless-netns/run/user/$(id -u)"'
         if scaffolding else ''}
        mtgc_store_netns_repair
        echo REACHED_THE_END
    """
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=host.env,
        timeout=DEFAULT_TIMEOUT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "REACHED_THE_END" in result.stdout, result.stdout + result.stderr
    return list((rundir / "netns").iterdir())


def test_a_stale_netns_is_dropped_when_the_scaffolding_is_gone(host):
    assert _netns_case(host, scaffolding=False) == []


def test_a_live_netns_is_left_alone(host):
    """The guard against being a live-namespace killer: scaffolding present
    means some store is using it, so nothing is removed. The function must still
    return cleanly — under `set -e` a bare `[ -d x ] && return 0` that takes the
    false branch is the kind of thing that kills the caller instead."""
    assert len(_netns_case(host, scaffolding=True)) == 1


# --- Removing a store ------------------------------------------------------


def test_store_teardown_refuses_without_a_store(host):
    """Podman's default store is prod's. Defaulting to it is the whole danger."""
    result = host.run(STORE_TEARDOWN, check=False)

    assert result.returncode != 0
    assert "No alternate container store configured" in result.stdout


def test_store_teardown_reads_the_host_store_env(host):
    """Unlike setup.sh: this command exists to remove a non-prod store, and the
    host config file is where the box says which one that is."""
    conf = host.store_env()
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(f"MTGC_STORE_ROOT={host.store}\n")

    result = host.run(STORE_TEARDOWN, check=False)

    assert f"Store to remove: {host.store}" in result.stdout


def test_store_teardown_scopes_every_removal(host):
    result = host.run(STORE_TEARDOWN, store=host.store)

    assert result.returncode == 0, result.stdout + result.stderr
    graph = f"--root={host.store}/storage"
    for verb in ("stop -a", "rm -af", "volume rm -af", "rmi -af", "network prune -f"):
        assert any(graph in c and verb in c for c in host.calls()), (verb, host.calls())
    assert not host.store.exists()


def test_no_script_runs_podman_system_reset():
    """It is not scoped by --root/--runroot. Aimed at a throwaway store it took
    prod down, taking user-global rootless state no flag pointed at. Removing a
    store is `rm -rf` on the paths, which is scoped by construction."""
    offenders = []
    scripts = sorted(DEPLOY.rglob("*.sh")) + sorted((REPO_ROOT / "tests").rglob("*.sh"))
    for path in scripts:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue  # store-lib.sh's header explains at length why not to
            if "system reset" in stripped:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}: {stripped}")
    assert offenders == [], offenders


def test_nothing_forces_an_image_removal_outside_a_scoped_store_teardown():
    """`podman rmi -f` is not "try harder": podman documents it as *remove all
    containers that are using the image before removing the image*. A gate run
    aimed one at an image it had attributed to itself, took prod's running
    container and its `mtgc:prod` tag with it in the same second, and left the
    unit restarting into a name that resolved to nothing for 15.5 hours
    (de-z9xj).

    The one legitimate `-af` is inside `mtgc_store_teardown`, which is removing a
    whole ALTERNATE store and refuses to run without `MTGC_STORE_ROOT` — nothing
    of prod's is reachable from there. Everywhere else, a removal that something
    is standing on must fail rather than win, and the guard for the case that has
    to remove an unattributable image anyway is
    `mtgc_remove_default_store_build_image`."""
    forced = re.compile(r"podman\b[^|;&]*\brmi\b[^|;&]*(-f\b|--force\b|-[a-z]*f[a-z]*\b)")
    offenders = []
    scripts = sorted(DEPLOY.rglob("*.sh")) + sorted((REPO_ROOT / "tests").rglob("*.sh"))
    for path in scripts:
        in_store_teardown = False
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if line.startswith("mtgc_store_teardown()"):
                in_store_teardown = True
            elif line == "}":
                in_store_teardown = False
            stripped = line.strip()
            if stripped.startswith("#") or in_store_teardown:
                continue
            if forced.search(stripped):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}: {stripped}")
    assert offenders == [], offenders


def test_store_lib_is_sourced_by_every_deploy_script_that_runs_podman():
    """Missing one is the silent failure this whole mechanism exists to avoid.
    mac-*.sh are excluded: on macOS the store lives inside the podman machine
    VM, not in the host $HOME this is about."""
    for script in sorted(DEPLOY.glob("*.sh")):
        text = script.read_text()
        if script.name.startswith("mac-") or script.name == "store-lib.sh":
            continue
        # Matched in COMMAND POSITION, not by mentioning the word. The
        # substring test this replaces flagged `apt_install podman ...` (a
        # package name), `lack podman "..."` (an argument) and three sentences
        # of English prose that happen to say "podman" -- while a real
        # invocation inside `$( )` only matched by luck. Command position is
        # both stricter and narrower: it catches `podman build`, `$(podman
        # port ...)`, `| podman ...` and a sudo-prefixed one, and it does not
        # care how often the word appears in a message.
        #
        # A capability probe is then excluded on top of that. `command -v
        # podman` and `podman --version` answer "is the binary here"; they
        # never read or write a store, and requiring store-lib.sh for them
        # would mean sourcing it into scripts that have no store to respect.
        # Everything else still counts, including any subcommand added later --
        # this deliberately does not enumerate the ones that touch a store,
        # because such a list is what would miss the next one.
        probe = re.compile(r"command -v podman\b|\bpodman\s+(?:--version|-v)\b")
        invocation = re.compile(
            r"(?:^|[|&;(`]|\$\()\s*(?:sudo\s+|env\s+\S+=\S+\s+)*podman\s"
        )
        runs_podman = any(
            invocation.search(line)
            for line in (probe.sub("", raw) for raw in text.splitlines())
            if not line.strip().startswith("#")
        )
        if not runs_podman:
            continue
        assert "store-lib.sh" in text, f"{script.name} runs podman without store-lib.sh"


# --- The default-store build lock (2026-08-30) ------------------------------
#
# prod builds into Podman's DEFAULT store, and since 4c5d9b2 a prod deploy and a
# PR's store-isolation-gate.sh run happen on two runners on one box at the same
# time. On 2026-08-30 21:38 the gate read three of a running deploy's layers as
# a leak and `podman rmi -f`'d them; the build died on the missing layer and the
# merge never reached prod.
#
# The gate's half is pinned in tests/test_store_isolation_gate.py. This is the
# deploy's half, and it is worth its own test for the reason this project keeps
# relearning: an exclusion only one side takes is not an exclusion, and nothing
# about a deploy that quietly skipped the lock would look wrong until the next
# time a gate ran beside it.

DEPLOY_SH = DEPLOY / "deploy.sh"


def _hold_lock(home):
    lock = home / ".local/share/mtgc/default-store.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(["flock", "-x", str(lock), "sleep", "120"])
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if subprocess.run(["flock", "-n", "-x", str(lock), "true"], timeout=5).returncode != 0:
            return holder
        time.sleep(0.05)
    holder.kill()
    pytest.fail("could not get the stand-in holder to take the lock")


def test_a_default_store_deploy_waits_for_the_build_lock(host):
    """Held by a gate run, prod's deploy must not build anyway. It fails instead,
    which is loud; building on layers something else is about to delete is the
    quiet version and it produced a green deploy serving the old image."""
    host.setup("lockprod", "8099")
    holder = _hold_lock(host.home)
    try:
        result = host.run(
            DEPLOY_SH, "lockprod", check=False,
            env_extra={"MTGC_DEPLOY_LOCK_TIMEOUT": "1"},
        )
    finally:
        holder.kill()
        holder.wait()
    out = result.stdout + result.stderr
    assert "no default-store build lock" in out
    # The load-bearing half. With stubs the run exits non-zero either way, so
    # "it failed" proves nothing; "it never started the build" is the property.
    assert "Building container image" not in out


def test_a_deploy_with_its_own_store_does_not_wait(host):
    """An instance with a store of its own writes nowhere near prod's disk, and
    queueing it behind CI would re-create the starvation 4c5d9b2 fixed."""
    store = host.tmp_path / "own-store"
    host.setup("lockalt", "8098", store=store)
    holder = _hold_lock(host.home)
    try:
        result = host.run(
            DEPLOY_SH, "lockalt", store=store, check=False,
            env_extra={"MTGC_DEPLOY_LOCK_TIMEOUT": "1"},
        )
    finally:
        holder.kill()
        holder.wait()
    assert "no default-store build lock" not in result.stdout + result.stderr


def test_a_redeploy_clears_a_start_limited_units_failed_state(host):
    """The cost of the start limit the Quadlet now carries (de-z9xj): a unit that
    hit it is `failed`, and systemd will not restart it out of that state on its
    own — that is the point. A redeploy is the fix for whatever caused the loop,
    so it is the one path that must not be blocked by it.

    Asserted as an ORDER, because a reset after the restart is a reset that
    changed nothing."""
    host.setup("relimit", "8098")
    log = host.tmp_path / "systemctl.log"

    # Non-zero at the health check: podman is stubbed, so nothing is listening.
    host.run(DEPLOY_SH, "relimit", check=False, env_extra={"SYSTEMCTL_LOG": str(log)})

    calls = log.read_text().splitlines()
    reset = [i for i, c in enumerate(calls) if "reset-failed" in c and "mtgc-relimit" in c]
    restart = [i for i, c in enumerate(calls) if "restart mtgc-relimit" in c]

    assert reset, calls
    assert restart, calls
    assert reset[0] < restart[0], calls


DEMO_PODMAN_STUB = PODMAN_STUB.replace(
    "    volume) exit 1 ;;", '    volume) [ "${2:-}" = exists ] && exit 1 ;;')


@pytest.fixture
def seeding_host(tmp_path):
    return Host(tmp_path, podman_stub=DEMO_PODMAN_STUB)


def _test_setup(host, instance, env_extra):
    """`setup.sh --test` as far as a stubbed podman takes it: the demo load is
    recorded, and the backup after it has no real volume to read."""
    host.setup(instance, "--test", check=False, env_extra={"USER": "ci", **env_extra})
    (call,) = [ln for ln in host.calls() if "setup --demo" in ln]
    return call, (host.home / f".config/mtgc/{instance}.env").read_text().splitlines()


def test_a_test_instance_loads_its_demo_photos_with_the_fake_agent(seeding_host):
    """`setup --demo` reads the demo photos there and then. A CI instance holds no
    key, so the fake agent has to be in force for the load, not only afterwards."""
    demo_load, env_file = _test_setup(seeding_host, "inst", {"MTGC_FAKE_AGENT": "1"})

    assert "-e MTGC_FAKE_AGENT=1" in demo_load
    assert "MTGC_FAKE_AGENT=1" in env_file


@pytest.mark.parametrize("instance, asked", [("inst", {}), ("prod", {"MTGC_FAKE_AGENT": "1"})])
def test_the_fake_agent_is_never_set_unasked_or_on_prod(seeding_host, instance, asked):
    demo_load, env_file = _test_setup(seeding_host, instance, asked)

    assert "MTGC_FAKE_AGENT" not in demo_load
    assert not [line for line in env_file if line.startswith("MTGC_FAKE_AGENT")]
