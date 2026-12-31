#!/usr/bin/env bash
#
# One test file of the integration or ui tier, in the container the testenv tier uses
# (.spira/testenv.toml), over this working tree:
#
#   bash deploy/test-file.sh tests/ui/test_scenarios.py [-k <name>]
#
# Arguments go to pytest. The instance is processes inside the container, with its own
# demo data (tests/local_instance.py); nothing on this machine is installed or touched.
set -euo pipefail

case "${1:-}" in
    tests/integration/*|tests/ui/*) ;;
    *) echo "usage: bash deploy/test-file.sh tests/{integration,ui}/<file> [pytest args]" >&2; exit 2 ;;
esac

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REF="$(bash "$REPO_DIR/deploy/test-image.sh" --ensure)"
exec podman run --rm -v "$REPO_DIR:/work" -w /work "$REF" \
    uv run python -m tests.local_instance "$@"
