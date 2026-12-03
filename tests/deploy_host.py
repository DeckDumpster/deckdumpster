"""A stubbed `hostname` for tests that drive setup.sh / deploy.sh (sp-9qmwuq).

The installers refuse any host but the one in deploy/prod-host. The guard reads the
real `hostname`, so a test makes itself that host the way it already makes itself a
podman: a stub earlier on PATH. No override variable exists to set instead.
"""
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PROD_HOST_FILE = REPO_ROOT / "deploy" / "prod-host"


def install_hostname_stub(bin_dir, name=None):
    """Write a `hostname` stub into bin_dir printing `name` (default: the declared host)."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    name = name if name is not None else PROD_HOST_FILE.read_text().strip()
    stub = bin_dir / "hostname"
    stub.write_text(f"#!/usr/bin/env bash\necho '{name}'\n")
    stub.chmod(0o755)


def declared_host_env(bin_dir, name=None):
    """os.environ as the declared host would run the installers: stub on PATH, no CI claim."""
    install_hostname_stub(bin_dir, name)
    env = dict(os.environ)
    env.pop("MTGC_CI_RUNNER", None)
    env.pop("RUNNER_NAME", None)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    return env
