"""`deploy/restore.sh` must put back everything the nightly tarball carries.

The tarball holds `registry.sqlite` and `tenants/*.sqlite` beside
`collection.sqlite` (sp-5sq7wk), but restore copied back only the pre-tenancy
files, so restoring a multi-tenant instance silently dropped every tenant
(sp-oddzuw).

`podman`, `systemctl` and `sleep` are PATH shims. The podman shim maps
`cp SRC <ctr>:/data/X`, `exec <ctr> rm -rf /data/X` and `exec <ctr> mkdir -p
/data/X` onto a temp "volume" directory.
"""

import os
import sqlite3
import tarfile
from pathlib import Path

import pytest

from tests.subprocess_run import run

REPO_ROOT = Path(__file__).resolve().parent.parent
RESTORE = REPO_ROOT / "deploy" / "restore.sh"

PODMAN_SHIM = """#!/usr/bin/env bash
vol="$FAKE_VOLUME"
case "$1" in
  cp)
    dest="${3#*:/data/}"
    mkdir -p "$(dirname "$vol/$dest")"
    cp -r "$2" "$vol/$dest" ;;
  exec)
    shift; shift   # exec <ctr>
    if [ "$1" = "rm" ] && [ "$2" = "-rf" ]; then
      shift 2; for p in "$@"; do rm -rf "$vol/${p#/data/}"; done
    elif [ "$1" = "mkdir" ] && [ "$2" = "-p" ]; then mkdir -p "$vol/${3#/data/}"
    elif [ "$1" = "python3" ]; then echo OK
    fi ;;
esac
exit 0
"""

T1, T2, T3 = "01J0000000000000000000000A", "01J0000000000000000000000B", "01J0000000000000000000000C"


def _db(path: Path, marker: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (marker,))
    conn.commit()
    conn.close()


def _tarball(tmp: Path, *, tenancy: bool) -> Path:
    src = tmp / "src"
    _db(src / "collection.sqlite", "collection")
    if tenancy:
        _db(src / "registry.sqlite", "registry")
        _db(src / "tenants" / f"{T1}.sqlite", "t1")
        _db(src / "tenants" / f"{T2}.sqlite", "t2")
    out = tmp / "backup.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        for p in sorted(src.iterdir()):
            tf.add(p, arcname=p.name)
    return out


def _restore(tmp: Path, tarball: Path, volume: Path):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("podman", PODMAN_SHIM),
        ("systemctl", '#!/usr/bin/env bash\necho "$@" >> "$HOME/systemctl.log"\nexit 0\n'),
        ("sleep", "#!/usr/bin/env bash\nexit 0\n"),
    ):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_VOLUME": str(volume),
        "HOME": str(tmp / "home"),
        "XDG_RUNTIME_DIR": str(tmp),
        "MTGC_STORE_ROOT": "",
    }
    units = tmp / "home/.config/containers/systemd"
    units.mkdir(parents=True)
    (units / "mtgc-materializer-rig.container").write_text("")
    return run(
        ["bash", str(RESTORE), "--yes", str(tarball), "rig"],
        env=env, capture_output=True, text=True,
    )


def test_a_multi_tenant_tarball_restores_the_registry_and_every_tenant(tmp_path):
    tarball = _tarball(tmp_path, tenancy=True)
    volume = tmp_path / "volume"
    volume.mkdir()
    r = _restore(tmp_path, tarball, volume)
    assert r.returncode == 0, r.stderr + r.stdout
    src = tmp_path / "src"
    for rel in ("collection.sqlite", "registry.sqlite", f"tenants/{T1}.sqlite", f"tenants/{T2}.sqlite"):
        assert (volume / rel).read_bytes() == (src / rel).read_bytes(), rel
    assert f"tenants/{T1}.sqlite" in r.stdout


def test_a_tenant_absent_from_the_tarball_does_not_survive_the_restore(tmp_path):
    tarball = _tarball(tmp_path, tenancy=True)
    volume = tmp_path / "volume"
    _db(volume / "tenants" / f"{T3}.sqlite", "t3")
    r = _restore(tmp_path, tarball, volume)
    assert r.returncode == 0, r.stderr + r.stdout
    assert not (volume / "tenants" / f"{T3}.sqlite").exists()
    assert (volume / "tenants" / f"{T1}.sqlite").exists()


def test_a_single_tenant_tarball_restores_as_before(tmp_path):
    tarball = _tarball(tmp_path, tenancy=False)
    volume = tmp_path / "volume"
    volume.mkdir()
    r = _restore(tmp_path, tarball, volume)
    assert r.returncode == 0, r.stderr + r.stdout
    assert (volume / "collection.sqlite").is_file()
    assert not (volume / "source_images").exists()
    assert not (volume / "ingest_images").exists()
    assert not (volume / "registry.sqlite").exists()
    assert not (volume / "tenants").exists()


@pytest.mark.parametrize("tenancy", [True, False], ids=["multi-tenant", "no-registry"])
def test_who_may_see_whose_cards_does_not_survive_a_restore(tmp_path, tenancy):
    tarball = _tarball(tmp_path, tenancy=tenancy)
    volume = tmp_path / "volume"
    volume.mkdir()
    held = [volume / f"sharing.sqlite{suffix}" for suffix in ("", "-wal", "-shm")]
    for path in held:
        path.write_bytes(b"permissions")
    r = _restore(tmp_path, tarball, volume)
    assert r.returncode == 0, r.stderr + r.stdout
    assert not [p.name for p in held if p.exists()]


@pytest.mark.parametrize("tenancy", [True, False], ids=["multi-tenant", "no-tenants"])
def test_friends_files_do_not_survive_and_the_materializer_stops_first(tmp_path, tenancy):
    tarball = _tarball(tmp_path, tenancy=tenancy)
    volume = tmp_path / "volume"
    held = [volume / "friends" / f"{T1}.sqlite{suffix}" for suffix in ("", "-wal", "-shm")]
    held[0].parent.mkdir(parents=True)
    for path in held:
        path.write_bytes(b"cards")
    r = _restore(tmp_path, tarball, volume)
    assert r.returncode == 0, r.stderr + r.stdout
    assert not [p.name for p in held if p.exists()]
    calls = (tmp_path / "home" / "systemctl.log").read_text().splitlines()
    assert calls.index("--user stop mtgc-materializer-rig") < calls.index("--user stop mtgc-rig")
