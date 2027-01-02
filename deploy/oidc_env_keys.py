"""Bring a filled oidc.env up to the keys the deployed code needs (sp-oqatp3).

deploy/oidc-env.sh is the only writer of a filled oidc.env, and a redeploy does
not run it. So deploy.sh runs this before the restart: a key that follows from
the file itself is appended, and a key that needs the secret store refuses the
deploy, naming the command that sets it. A file with nothing set (the scaffold)
is left alone. Key values are never printed. stdlib only.

    python3 deploy/oidc_env_keys.py converge <instance>
"""

import os
import re
import sys
import tempfile
from pathlib import Path

REDIRECT_KEY = "MTGC_OIDC_REDIRECT_URL"
NEEDS_SECRET = None
OPTIONAL_SECRET = object()

# Every key oidc-env.sh writes: a function of the host for one this can derive,
# NEEDS_SECRET for one only oidc-env.sh can set, OPTIONAL_SECRET for one an
# instance may omit (the writing routes it unlocks answer 404 without it).
KEYS = {
    "MTGC_OIDC_ISSUER": lambda host: "https://id.gantt.pub",
    "MTGC_OIDC_CLIENT_ID": NEEDS_SECRET,
    "MTGC_OIDC_CLIENT_SECRET": NEEDS_SECRET,
    REDIRECT_KEY: NEEDS_SECRET,
    "MTGC_OIDC_REQUIRED_GROUP": lambda host: "magic-users",
    "MTGC_OIDC_COOKIE_KEY": NEEDS_SECRET,
    "MTGC_MCP_RESOURCE": lambda host: f"https://{host}/mcp",
    "MTGC_AUTOMATION_TOKEN": NEEDS_SECRET,
    "MTGC_MACHINE_CLIENTS": NEEDS_SECRET,
    "MTGC_HEALTH_REQUIRE_AUTH": lambda host: "0",
    "MTGC_TABLE_KEY": OPTIONAL_SECRET,
}


class Refusal(Exception):
    """The file lacks something only oidc-env.sh can set. Nothing was written."""


def _settings(text):
    settings = {}
    for line in text.splitlines():
        key, equals, value = line.strip().partition("=")
        if equals and not key.startswith(("#", ";")):
            settings[key] = value
    return settings


def converge(path, instance):
    """Append the derivable keys `path` lacks, or raise Refusal."""
    path = Path(path)
    if not path.exists():
        return
    original = path.read_bytes()
    settings = _settings(original.decode())
    if not settings:
        return

    redirect = re.fullmatch(r"https://([^/\s?#@]+)/auth/callback", settings.get(REDIRECT_KEY, ""))
    host = redirect.group(1) if redirect else None
    # The server strips these and reads a blank one as unset (mtg_collector/oidc.py).
    missing = [
        k for k, derive in KEYS.items()
        if derive is NEEDS_SECRET and not settings.get(k, "").strip()
    ]
    problems = [f"is missing {', '.join(missing)}"] if missing else []
    if REDIRECT_KEY not in missing and not redirect:
        problems.append(f"has a {REDIRECT_KEY} that is not https://<host>/auth/callback")
    if problems:
        raise Refusal(
            f"oidc.env: {path} {' and '.join(problems)}. Nothing was changed. Run:\n"
            f"  bash deploy/oidc-env.sh {instance} {host or '<host>'}"
        )

    added = [k for k, derive in KEYS.items() if callable(derive) and k not in settings]
    if not added:
        return
    if not original.endswith(b"\n"):
        original += b"\n"
    lines = "".join(f"{k}={KEYS[k](host)}\n" for k in added)

    # mkstemp creates the file 0600, so the secrets are never readable by others.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(original + lines.encode())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    path.chmod(0o600)
    for key in added:
        print(f"oidc.env: added {key}")


def main(argv):
    if len(argv) != 2 or argv[0] != "converge":
        print("usage: oidc_env_keys.py converge <instance>", file=sys.stderr)
        return 2
    instance = argv[1]
    try:
        converge(Path.home() / ".config/mtgc" / instance / "oidc.env", instance)
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
