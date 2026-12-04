"""The lint and unit tiers run in an image tagged by the hash of its inputs (sp-s2bcjl).

Nothing builds that image inside a run: testenv pulls whatever `.spira/testenv.toml`
names. So the name is the whole guarantee, and a change to uv.lock or the image
definition that leaves the old tag in place leaves the tiers on a stale image, silently.
"""

import hashlib
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTENV = REPO_ROOT / ".spira" / "testenv.toml"
REGISTRY_REPO = "localhost/deckdumpster-test"
# Every file a layer of Containerfile.test reads; deploy/test-image.sh hashes the same list.
INPUTS = [
    "uv.lock",
    "pyproject.toml",
    "Containerfile.test",
    "Containerfile.test.containerignore",
    "deploy/ocr_model.py",
    "mtg_collector/services/ocr.py",
]


def _input_hash():
    blob = b"".join((REPO_ROOT / name).read_bytes() for name in INPUTS)
    return hashlib.sha256(blob).hexdigest()[:16]


@pytest.mark.parametrize("tier", ["lint", "unit"])
def test_the_tier_runs_in_the_image_its_inputs_hash_to(tier):
    config = tomllib.loads(TESTENV.read_text())
    assert config["tier"][tier]["image"] == f"{REGISTRY_REPO}:{_input_hash()}", (
        "the tag in .spira/testenv.toml is not the hash of the image's inputs; "
        "set it to `bash deploy/test-image.sh --ref`"
    )


def test_the_script_and_the_test_hash_the_same_inputs():
    from tests.subprocess_run import run

    out = run(
        ["bash", str(REPO_ROOT / "deploy" / "test-image.sh"), "--hash"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out == _input_hash()


@pytest.mark.parametrize("tier", ["lint", "unit"])
def test_the_tier_installs_nothing_before_its_check(tier):
    argv = tomllib.loads(TESTENV.read_text())["tier"][tier]["argv"]
    assert not any(w in " ".join(argv) for w in ("uv sync", "playwright install", "apt-get"))
