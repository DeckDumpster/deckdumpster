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


#: The first lines of a curl stub: answers signed-read.sh's four reads of a prod instance (what a
#: person reads, through the public address) and leaves every other URL to the stub below it.
SIGNED_READ_ANSWERS = r"""url=""; out=""; prev=""
for a in "$@"; do [ "$prev" = -o ] && out="$a"; prev="$a"; url="$a"; done
case "$url" in
    https://public.test/api/decks) body='[{"id":1}]' ;;
    https://public.test/api/decks/1/cards) body='[]' ;;
    https://public.test/api/collection) body='{"rows":[{"printing_id":"p"}]}' ;;
    https://public.test/api/card/p) body='{"name":"x"}' ;;
    *) body= ;;
esac
if [ -n "$body" ]; then
    [ -n "$out" ] && printf '%s' "$body" > "$out"
    case "$*" in *-w*) printf 200 ;; esac
    exit 0
fi
"""
#: The environment those reads need: a machine token in hand and the public address.
SIGNED_READ_ENV = {"MTGC_MACHINE_TOKEN": "stub-token", "MTGC_PUBLIC_URL": "https://public.test"}


def with_signed_read(stub: str) -> str:
    """A curl stub that also answers the signed-in read."""
    first, _, rest = stub.partition("\n")
    return first + "\n" + SIGNED_READ_ANSWERS + rest


def declared_host_env(bin_dir, name=None):
    """os.environ as the declared host would run the installers: stub on PATH, no CI claim."""
    install_hostname_stub(bin_dir, name)
    env = dict(os.environ)
    env.pop("MTGC_CI_RUNNER", None)
    env.pop("RUNNER_NAME", None)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env.update(SIGNED_READ_ENV)
    return env
