#!/usr/bin/env bash
#
# The weekly package update `.spira/upgrade.toml` declares (sp-71z3tb): upgrade uv.lock,
# then name the test image of the new lock in .spira/testenv.toml. Run it with the dev
# shell's tools (flake.nix).

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

uv lock --upgrade

ref="$(bash deploy/test-image.sh --ref)"
sed -i -E "s|localhost/deckdumpster-test:[0-9a-f]{16}|${ref}|g" .spira/testenv.toml
