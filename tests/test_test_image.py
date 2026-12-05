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


def _containerfile_lines():
    return (REPO_ROOT / "Containerfile.test").read_text().splitlines()


def test_every_file_the_image_build_reads_is_an_input_of_its_tag():
    """A new COPY, or a new context entry, that is not in INPUTS leaves the tag stale."""
    copied = {
        src
        for line in _containerfile_lines()
        if line.startswith("COPY ")
        for src in line.split()[1:-1]
    }
    allowed = {
        line[1:]
        for line in (REPO_ROOT / "Containerfile.test.containerignore").read_text().splitlines()
        if line.startswith("!")
    }
    assert copied == allowed
    assert copied <= set(INPUTS)


def test_the_image_builds_what_the_run_no_longer_installs():
    text = "\n".join(_containerfile_lines())
    assert "uv sync --frozen --no-install-project" in text  # the dev group is the default group
    assert "deploy/ocr_model.py" in text and "python deploy/ocr_model.py" in text
    assert "playwright install --with-deps chromium-headless-shell" in text
    assert "UV_NO_SYNC=1" in text
