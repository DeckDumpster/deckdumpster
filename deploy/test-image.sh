#!/usr/bin/env bash
#
# The test image for the lint and unit tiers (sp-s2bcjl): its tag, and making it exist.
#
#   test-image.sh --ref      print localhost/deckdumpster-test:<hash>
#   test-image.sh --hash     print <hash>
#   test-image.sh --ensure   build it into the local Podman store unless it is there
#
# The hash covers every input of the image's layers: uv.lock, pyproject.toml, the
# image definition and its build context list (with them the Playwright and rapidocr
# pins), and the two files the RapidOCR model fetch reads. `.spira/testenv.toml` names
# the tag and tests/test_test_image.py fails when it is not this hash. One build per
# hash, kept in the local store and reused by every run; nothing is published, so
# there is no registry, login or push to keep.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
# shellcheck source=deploy/store-lib.sh
. "$SCRIPT_DIR/store-lib.sh"

INPUTS=(uv.lock pyproject.toml Containerfile.test Containerfile.test.containerignore deploy/ocr_model.py mtg_collector/services/ocr.py)
HASH="$(cd "$REPO_DIR" && cat "${INPUTS[@]}" | sha256sum | cut -c1-16)"
REF="localhost/deckdumpster-test:${HASH}"

case "${1:---ref}" in
    --hash) printf '%s\n' "$HASH" ;;
    --ref) printf '%s\n' "$REF" ;;
    --ensure)
        if podman image exists "$REF" >&2; then
            echo "==> test image ${HASH}: in local store" >&2
        else
            echo "==> test image ${HASH}: new, building" >&2
            podman build -t "$REF" -f "$REPO_DIR/Containerfile.test" \
                --ignorefile "$REPO_DIR/Containerfile.test.containerignore" "$REPO_DIR" >&2
        fi
        printf '%s\n' "$REF"
        ;;
    *) echo "usage: test-image.sh --ref|--hash|--ensure" >&2; exit 2 ;;
esac
