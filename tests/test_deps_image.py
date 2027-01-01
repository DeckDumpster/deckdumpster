"""The dependency base image must not depend on the box's shared registry login.

`${XDG_RUNTIME_DIR}/containers/auth.json` is one file for every job running as
the deploy user. Another project's job left a ghcr login in it, ghcr answered
403 to everything sent with it, and a deploy of main failed: the 403 on the pull
looked like "this hash is new", and the fallback build then 403'd on its
`COPY --from=ghcr.io/...` (sp-6il9j5). Both images are public, so the fix is to
send no login at all unless the caller supplies one.

`podman` is a PATH stub that behaves like the registry did: any pull or build
made with an auth file holding a ghcr.io entry is refused.
"""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tests.subprocess_run import run

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "deploy" / "deps-image.sh"

STALE_LOGIN = json.dumps({"auths": {"ghcr.io": {"auth": "c3RhbGU6c3RhbGU="}}})

# One log line per call: subcommand, $REGISTRY_AUTH_FILE, and that file's content.
PODMAN_STUB = r"""#!/usr/bin/env bash
auth="${REGISTRY_AUTH_FILE:-$XDG_RUNTIME_DIR/containers/auth.json}"
content="$(tr -d '\n' < "$auth" 2>/dev/null)"
sub="$1"
[ "$1" = image ] && sub="image $2"
printf '%s\t%s\t%s\t%s\n' "$sub" "${REGISTRY_AUTH_FILE:-}" "$content" "$*" >> "$PODMAN_LOG"
case "$sub" in
    "image exists") exit 1 ;;
    pull|build)
        [ -f "$auth" ] || { echo "Error: checking authfile: $auth: no such file" >&2; exit 125; }
        if grep -q 'ghcr\.io' "$auth"; then
            echo "Error: invalid status code from registry 403 (Forbidden)" >&2
            exit 125
        fi
        if [ "$sub" = pull ] && [ -n "${PULL_UNKNOWN:-}" ]; then
            echo "Error: manifest unknown" >&2
            exit 125
        fi ;;
esac
exit 0
"""


class Rig:
    def __init__(self, tmp_path):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "podman"
        stub.write_text(PODMAN_STUB)
        stub.chmod(0o755)

        self.runtime = tmp_path / "runtime"
        self.shared_auth = self.runtime / "containers" / "auth.json"
        self.shared_auth.parent.mkdir(parents=True)
        self.shared_auth.write_text(STALE_LOGIN)

        self.tmpdir = tmp_path / "tmp"
        self.tmpdir.mkdir()
        self.log = tmp_path / "podman.log"
        self.env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "TMPDIR": str(self.tmpdir),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "PODMAN_LOG": str(self.log),
        }

    def run(self, **env):
        return run(
            ["bash", str(SCRIPT)],
            env={**self.env, **env},
            capture_output=True,
            text=True,
        )

    def calls(self):
        """{subcommand: (REGISTRY_AUTH_FILE, auth file content, argv)}"""
        rows = (line.split("\t") for line in self.log.read_text().splitlines())
        return {sub: (path, content, argv) for sub, path, content, argv in rows}


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.fixture
def ref():
    inputs = (REPO_ROOT / "uv.lock").read_bytes() + (REPO_ROOT / "Containerfile.deps").read_bytes()
    digest = hashlib.sha256(inputs).hexdigest()[:16]
    return f"ghcr.io/deckdumpster/deckdumpster-deps:{digest}"


def test_a_stale_shared_login_does_not_break_the_pull(rig, ref):
    result = rig.run()

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{ref}\n"
    calls = rig.calls()
    assert "pull" in calls and "build" not in calls
    path, content, _ = calls["pull"]
    assert path and Path(path) != rig.shared_auth
    assert content == "{}"


def test_the_fallback_build_also_ignores_the_shared_login(rig, ref):
    result = rig.run(PULL_UNKNOWN="1")

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{ref}\n"
    path, content, _ = rig.calls()["build"]
    assert path and Path(path) != rig.shared_auth
    assert content == "{}"


@pytest.mark.parametrize("env", [{}, {"PULL_UNKNOWN": "1"}], ids=["pull", "build"])
def test_the_shared_login_is_untouched_and_no_private_one_is_left_behind(rig, env):
    result = rig.run(**env)

    assert result.returncode == 0, result.stderr
    assert rig.shared_auth.read_text() == STALE_LOGIN
    private = Path(rig.calls()["image exists"][0])
    assert private.parent.parent == rig.tmpdir
    assert list(rig.tmpdir.iterdir()) == []


def test_a_callers_auth_file_is_used_for_the_push(rig, tmp_path):
    """CI logs in to a file of its own and the push has to authenticate with it."""
    mine = tmp_path / "mine.json"
    mine.write_text("{}")

    result = rig.run(REGISTRY_AUTH_FILE=str(mine), PULL_UNKNOWN="1", MTGC_DEPS_PUSH="1")

    assert result.returncode == 0, result.stderr
    calls = rig.calls()
    assert [calls[sub][0] for sub in ("pull", "build", "push")] == [str(mine)] * 3
    assert mine.read_text() == "{}"


# Writes the login where podman would, so a login to the shared file changes it.
LOGIN_STUB = r"""#!/usr/bin/env bash
if [ "$1" = login ]; then
    printf '%s\n' "$REGISTRY_AUTH_FILE" > "$LOGIN_LOG"
    echo '{"auths":{"ghcr.io":{}}}' > "${REGISTRY_AUTH_FILE:-$XDG_RUNTIME_DIR/containers/auth.json}"
fi
"""


def test_cis_login_is_private_to_the_run_and_removed_with_it(rig, tmp_path):
    """The real ci.sh, in a tree where every script and tool around it is a stub:
    its cleanup runs teardown.sh, which must not reach this machine."""
    deploy = tmp_path / "repo" / "deploy"
    deploy.mkdir(parents=True)
    for name in ("ci.sh", "store-lib.sh"):
        shutil.copy(REPO_ROOT / "deploy" / name, deploy / name)
    for name in ("runner-deps.sh", "diskcheck.sh", "teardown.sh"):
        (deploy / name).write_text("exit 0\n")
    bin_dir = tmp_path / "bin"
    (bin_dir / "podman").write_text(LOGIN_STUB)
    # Everything after the login, deps-image.sh's push included, inherits its file.
    uv = bin_dir / "uv"
    uv.write_text('#!/usr/bin/env bash\ncat "${REGISTRY_AUTH_FILE:-/dev/null}" >> "$UV_LOG"\n')
    uv.chmod(0o755)
    ruff = bin_dir / "ruff"
    ruff.write_text("#!/usr/bin/env bash\nexit 0\n")
    ruff.chmod(0o755)
    login_log, uv_log = tmp_path / "login.log", tmp_path / "uv.log"

    result = run(
        ["bash", str(deploy / "ci.sh")],
        env={
            **rig.env,
            "DECKDUMP_CI_TIERS": "lint",
            "GHCR_TOKEN": "tok",
            "GHCR_USER": "someone",
            "LOGIN_LOG": str(login_log),
            "UV_LOG": str(uv_log),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert rig.shared_auth.read_text() == STALE_LOGIN
    private = Path(login_log.read_text().strip())
    assert private.is_absolute() and private != rig.shared_auth
    assert '"ghcr.io"' in uv_log.read_text()
    assert not private.parent.exists()
