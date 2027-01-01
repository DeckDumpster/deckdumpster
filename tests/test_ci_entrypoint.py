"""CI is one script (de-xz8).

The rig's agent instructions say `.github/workflows/ci.yml` runs
`bash deploy/ci.sh`, so anything not invoked from that script never runs in CI.
That was false for a while -- the file did not exist and the workflow carried a
dozen inline steps -- and it cost de-3a0 a session, which read the instruction,
found no such file, and stopped.

This asserts the shape the instruction describes, and deliberately asserts
nothing about which steps the script runs: enumerating them here would recreate
the second list that went stale in the first place.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.subprocess_run import DEFAULT_TIMEOUT, run

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github/workflows/ci.yml"
CI_SCRIPT = REPO_ROOT / "deploy/ci.sh"
COMPUTE_TIERS = REPO_ROOT / "deploy/compute-tiers.sh"


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _run_steps(job_name=None):
    jobs = _jobs()
    chosen = jobs.values() if job_name is None else [jobs[job_name]]
    return [step["run"] for job in chosen for step in job["steps"] if "run" in step]


# What counts as a gate: anything that exercises the repository rather than
# preparing the machine to. Matched by what it runs, not by an allowlist of
# step names -- an allowlist is the second list this module exists to prevent.
# The job that runs the suite. Its NAME is load-bearing, and since 2026-09-23 it
# is load-bearing for a DIFFERENT consumer than it used to be. Spira's merge
# queue reads a batch pull request's result through `forge.sh check-status`,
# which looks for a check named exactly `gate` and is hardcoded in two places
# with no configuration key. A missing `gate` check reads as PENDING FOREVER,
# so a batch pull request sits until SPIRA_QUEUE_CI_MAXSEC and then faults.
SUITE_JOB = "gate"

# main's `pr-required` ruleset requires a STATUS CHECK of this name. That is a
# separate thing from the job name above, and the two are allowed to differ
# because the suite job posts a commit status under this context explicitly --
# see test_the_required_check_is_posted. Before that step existed the job name
# WAS the check name, which is why renaming the job away from `test` once cost
# a merge (de-323).
REQUIRED_CONTEXT = "test"

GATE = re.compile(r"\bpytest\b|\bruff\b|\buv run\b|deploy/ci\.sh")


def _gate_steps(job_name=None):
    return [s for s in _run_steps(job_name) if GATE.search(s)]


def test_the_test_job_runs_exactly_one_gate():
    """A second gate in the workflow is one `bash deploy/ci.sh` does not
    reproduce, which is how the doc and the workflow drift apart.

    Scoped to the job that runs the suite. When this was written the workflow
    had one job, so "every run: step" and "every gate" were the same sentence.
    CI now provisions an ephemeral VM and destroys it afterwards (de-323), and
    those jobs legitimately run commands -- cloning a VM, minting a runner
    token, tearing it down. None of them validates the repository, and holding
    them to "exactly one command" would only mean asserting a list of them
    here.

    Machine setup inside the test job is not a gate either, and deliberately
    does not weaken the guarantee: deploy/ci.sh calls
    `runner-deps.sh --check` itself, so running it by hand still reproduces
    the dependency requirement rather than trusting the workflow to have met
    it."""
    assert _gate_steps(SUITE_JOB) == ["bash deploy/ci.sh"]


def test_no_other_job_runs_a_gate():
    """The infrastructure jobs provision and destroy a machine. A gate that
    drifted into one of them would run outside deploy/ci.sh and could not be
    reproduced by hand at all."""
    for name in _jobs():
        if name == SUITE_JOB:
            continue
        assert _gate_steps(name) == [], f"{name} runs a gate outside deploy/ci.sh"


def test_the_script_exists_and_is_executable():
    assert CI_SCRIPT.exists()
    assert CI_SCRIPT.stat().st_mode & 0o111


def test_the_script_does_not_hardcode_an_instance_name():
    """Taking the runner's own `ci-test` by hand tears down a running CI job's
    container; the name has to stay overridable from the environment."""
    assert re.search(r'INSTANCE="\$\{INSTANCE:-[^}]+\}"', CI_SCRIPT.read_text())


def test_the_suite_job_exists_under_the_name_spira_reads():
    """Spira's merge queue finds the result by a check named exactly `gate`.

    `forge.sh check-status` does `next((c for c in checks if c["name"] ==
    "gate"), None)` and prints `pending` when that is None. Pending is not a
    failure, so nothing alerts: the batch pull request simply never settles."""
    assert SUITE_JOB in _jobs(), (
        f"no job named {SUITE_JOB!r}; Spira's queue will read every batch as pending"
    )


def test_the_required_check_is_posted():
    """main's `pr-required` ruleset requires a status check named `test`.

    GitHub does not fail a pull request whose required check never reports --
    it refuses the merge with "the base branch policy prohibits the merge"
    while every job in the run is green, so the workflow looks entirely
    healthy and the branch simply cannot land. Renaming the job away from
    `test` did exactly that and cost a merge (de-323).

    The job is now named `gate`, so the context is NOT supplied by the job
    name any more -- it is posted explicitly by a step inside that job. That
    step is therefore the only thing standing between a rename and a repository
    whose pull requests cannot merge, and this asserts it is still there and
    still unconditional. The ruleset is repository configuration and cannot be
    read from the tree; if it is ever changed, change REQUIRED_CONTEXT with it.
    """
    job = _jobs()[SUITE_JOB]
    posters = [
        step
        for step in job["steps"]
        if f'"context":"{REQUIRED_CONTEXT}"' in (step.get("run") or "")
    ]
    assert posters, (
        f"no step in {SUITE_JOB!r} posts a commit status with context "
        f"{REQUIRED_CONTEXT!r}; main's required check will never report"
    )
    assert all(step.get("if") == "always()" for step in posters), (
        f"the {REQUIRED_CONTEXT!r} status step must be `if: always()` -- a red "
        "run that posts nothing blocks the merge instead of failing it"
    )


def _run_compute_tiers(files: list[str]) -> str:
    """Run deploy/compute-tiers.sh with the given file list and return output."""
    result = subprocess.run(
        ["bash", str(COMPUTE_TIERS)],
        input="\n".join(files) + ("\n" if files else ""),
        capture_output=True,
        text=True,
        check=True,
        timeout=DEFAULT_TIMEOUT,
    )
    return result.stdout.strip()


def test_compute_tiers_full_suite_for_unknown_path():
    """An unrecognised path must select every tier, never a subset.

    A selector that narrows on an unfamiliar path is how a real regression
    ships undetected: the change lands in an unrecognised location, only
    lint+unit runs, and the integration gap is never caught (db-5sku)."""
    assert _run_compute_tiers(["mtg_collector/server.py"]) == "lint,unit,integration,ui"


def test_compute_tiers_cheap_for_workflow_only():
    """A diff touching only workflow files and this test file selects lint+unit."""
    files = [".github/workflows/ci.yml", "tests/test_ci_entrypoint.py"]
    assert _run_compute_tiers(files) == "lint,unit"


def test_compute_tiers_full_suite_for_mixed_diff():
    """Cheap + unrecognised → full suite. One unknown file is enough."""
    files = [".github/workflows/ci.yml", "mtg_collector/server.py"]
    assert _run_compute_tiers(files) == "lint,unit,integration,ui"


def test_compute_tiers_full_suite_for_empty_input():
    """No changed files → full suite. Empty input cannot be narrowed safely."""
    assert _run_compute_tiers([]) == "lint,unit,integration,ui"


def test_compute_tiers_cheap_for_markdown():
    """A diff touching only a top-level Markdown file selects lint+unit."""
    assert _run_compute_tiers(["README.md"]) == "lint,unit"


def test_compute_tiers_cheap_for_docs():
    """A diff touching only files under docs/ selects lint+unit."""
    assert _run_compute_tiers(["docs/some-guide.md"]) == "lint,unit"


def test_compute_tiers_cheap_for_gitignore():
    """A diff touching only .gitignore selects lint+unit."""
    assert _run_compute_tiers([".gitignore"]) == "lint,unit"


def test_compute_tiers_cheap_for_license():
    """A diff touching only LICENSE selects lint+unit."""
    assert _run_compute_tiers(["LICENSE"]) == "lint,unit"


def test_compute_tiers_full_suite_for_tests_md():
    """A Markdown file under tests/ must NOT read as cheap.

    A file at tests/fixtures/card-list.md or similar could be test input.
    A pattern that treated it as documentation would let a fixture change
    skip the suite that reads it."""
    assert _run_compute_tiers(["tests/fixtures/some-fixture.md"]) == "lint,unit,integration,ui"


def test_run_ci_step_passes_tiers_env():
    """The Run CI step passes DECKDUMP_CI_TIERS from the tiers step's output.

    Without this, ci.sh never learns which tiers to skip and always runs
    everything regardless of what compute-tiers selected."""
    steps = {
        s.get("name"): s
        for job in _jobs().values()
        for s in job.get("steps", [])
        if "name" in s
    }
    run_ci = steps.get("Run CI", {})
    env = run_ci.get("env", {})
    assert "DECKDUMP_CI_TIERS" in env, (
        "Run CI step must pass DECKDUMP_CI_TIERS so ci.sh respects tier selection"
    )


def _provision_spill():
    steps = _jobs()["provision"]["steps"]
    (step,) = [
        s for s in steps
        if str(s.get("uses", "")).startswith("DeckDumpster/ephemeral-ci/provision")
    ]
    return step["with"]["spill"]


def test_force_spill_dispatch_input_defaults_false():
    doc = yaml.safe_load(WORKFLOW.read_text())
    triggers = doc.get("on", doc.get(True))
    spec = triggers["workflow_dispatch"]["inputs"]["force_spill"]
    assert spec["type"] == "boolean"
    assert spec["default"] is False


def test_only_a_true_force_spill_yields_ec2_only():
    expr = _provision_spill()
    # Ryan's 2026-10-13 EC2-only override makes the fallback 'ec2-only' too; once it is
    # reverted the fallback is 'ec2'. Either way a true input must yield 'ec2-only'.
    assert expr.startswith("${{ inputs.force_spill && 'ec2-only' || '")
    assert expr.endswith("' }}")
    # An absent input (push, pull_request) is empty, hence falsy: 'ec2'.


def test_every_provision_call_follows_the_org_spill_market():
    """Every ephemeral-ci provision call passes the org SPILL_MARKET variable.

    A composite action cannot read `vars`, so the caller passes it; a call that
    omits it ignores the org-wide spot/on-demand switch. A call that pins a
    market on purpose must say why in a comment on the same line or the line above."""
    lines = WORKFLOW.read_text().splitlines()
    calls = [
        s["with"]
        for job in _jobs().values()
        for s in job.get("steps", [])
        if str(s.get("uses", "")).startswith("DeckDumpster/ephemeral-ci/provision")
    ]
    assert calls, "no provision call found"
    for with_ in calls:
        market = str(with_.get("spill-market", ""))
        if market == "${{ vars.SPILL_MARKET }}":
            continue
        pinned = [
            n for n, l in enumerate(lines)
            if l.strip().startswith("spill-market:")
        ]
        assert pinned and any(
            lines[n - 1].lstrip().startswith("#") or "#" in lines[n]
            for n in pinned
        ), "provision call must pass spill-market: ${{ vars.SPILL_MARKET }} or pin it with a comment"


# --- commit-status posts survive a transient GitHub failure (sp-y3sed2) -------

import http.server  # noqa: E402
import threading  # noqa: E402


def _step_run(job, name):
    for step in _jobs()[job]["steps"]:
        if step.get("name") == name:
            return step["run"]
    raise AssertionError(f"no step {name!r} in job {job!r}")


class _StatusStub:
    """Answers each POST with the next scripted code; records the bodies."""

    def __init__(self, codes):
        self.codes = list(codes)
        self.bodies = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                stub.bodies.append(self.rfile.read(n).decode())
                code = stub.codes[min(len(stub.bodies), len(stub.codes)) - 1]
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"message":"stub says %d"}' % code)

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


def _run_step(job, name, codes):
    text = _step_run(job, name)
    text = re.sub(r"\$\{\{\s*github\.repository\s*\}\}", "o/r", text)
    text = re.sub(r"\$\{\{\s*github\.sha\s*\}\}", "abc123", text)
    text = re.sub(r"\$\{\{\s*github\.run_id\s*\}\}", "7", text)
    text = re.sub(r"\$\{\{\s*github\.event_name\s*\}\}", "push", text)
    assert "${{" not in text, text
    with _StatusStub(codes) as stub:
        env = {
            "PATH": os.environ["PATH"],
            "GITHUB_API_URL": stub.url,
            "GITHUB_SERVER_URL": "https://example.test",
            "GH_TOKEN": "t",
            "SHA": "abc123",
            "STATE": "success",
            "RUN_URL": "https://example.test/run",
            "MESSAGE": "already tested",
        }
        r = subprocess.run(
            ["bash", "-e", "-c", text],
            env=env, capture_output=True, text=True, timeout=DEFAULT_TIMEOUT,
        )
    return r, stub.bodies


GATE_REPORT = ("gate", "Report result as commit status (test)")
SKIP_REPORT = ("decide", "Record the skip as the test status")


@pytest.mark.parametrize("job,name", [GATE_REPORT, SKIP_REPORT])
def test_a_status_post_answered_502_once_is_sent_again(job, name):
    r, bodies = _run_step(job, name, [502, 201])
    assert r.returncode == 0, r.stderr
    assert len(bodies) == 2 and bodies[0] == bodies[1]


@pytest.mark.parametrize("job,name", [GATE_REPORT, SKIP_REPORT])
def test_a_status_post_answered_403_fails_after_one_post_with_the_body(job, name):
    r, bodies = _run_step(job, name, [403])
    assert r.returncode != 0
    assert len(bodies) == 1
    assert "stub says 403" in r.stdout + r.stderr


# --- one run names every red tier (sp-6sku28) ----------------------------------


def _run_ci(tmp_path, failing: set):
    """deploy/ci.sh in a tree where every command it calls is a stand-in that
    succeeds, except those named in `failing`: `unit`, `integration`, `ui`,
    `lint`, `build`, `handles`, `tenant-zone`."""
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"

    def script(path: Path, body: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{body}\n")
        path.chmod(0o755)

    def step(name: str) -> str:
        return f"echo ran-{name}; exit {int(name in failing)}"

    script(repo / "deploy/ci.sh", "")
    shutil.copy(CI_SCRIPT, repo / "deploy/ci.sh")
    script(repo / "deploy/store-lib.sh",
           "mtgc_store_load_config() { :; }\nmtgc_store_activate() { :; }\n"
           "mtgc_store_adopt_instance() { :; }")
    for name in ("runner-deps", "diskcheck", "teardown", "store-teardown"):
        script(repo / f"deploy/{name}.sh", "exit 0")
    script(repo / "deploy/store-isolation-gate.sh", step("build"))
    script(repo / "deploy/handles.sh", step("handles"))
    script(repo / "tests/lake/tenant_zone.sh", step("tenant-zone"))
    script(bin_dir / "ruff", f'case "$*" in\n  "check "*) {step("lint")} ;;\nesac')
    script(bin_dir / "uv", 'case "$*" in\n'
           '  *ruff*) echo "ci.sh must not invoke ruff via uv" >&2; exit 1 ;;\n'
           f'  *"pytest tests/integration/"*) {step("integration")} ;;\n'
           f'  *"pytest tests/ui/"*) {step("ui")} ;;\n'
           f'  *"pytest tests/ "*) {step("unit")} ;;\n'
           'esac')
    script(bin_dir / "podman", '[ "$1" = port ] && echo 0.0.0.0:1; exit 0')
    script(bin_dir / "curl", "exit 0")
    summary = tmp_path / "summary.md"
    result = run(
        ["bash", "deploy/ci.sh"], cwd=repo, capture_output=True, text=True,
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
            "XDG_RUNTIME_DIR": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary),
            "MTGC_WAIT_TRIES": "1", "MTGC_WAIT_SLEEP": "0",
        },
    )
    named = summary.read_text().split("### CI FAILED\n")[-1] if failing else ""
    timings = [json.loads(line) for line in (repo / "ci-timings/tiers.jsonl").read_text().splitlines()]
    return result, named.splitlines(), {t["tier"]: t["outcome"] for t in timings}


def test_one_run_names_every_red_tier(tmp_path):
    result, named, timings = _run_ci(tmp_path, {"unit", "integration", "ui"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert named == ["- unit", "- integration", "- ui"]
    assert {t: timings[t] for t in ("lint", "unit", "integration", "ui")} == {
        "lint": "pass", "unit": "fail", "integration": "fail", "ui": "fail"}


def test_lint_and_the_gates_report_after_another_tier_has_failed(tmp_path):
    result, named, _ = _run_ci(tmp_path, {"lint", "handles", "tenant-zone"})
    assert result.returncode == 1
    assert named == ["- lint", "- handles", "- tenant-zone"]
    assert "ran-ui" in result.stdout


def test_an_instance_that_cannot_be_built_leaves_integration_and_ui_named_as_not_run(tmp_path):
    result, named, timings = _run_ci(tmp_path, {"build", "unit"})
    assert result.returncode == 1
    assert [n.split(" (did not run")[0] for n in named] == ["- unit", "- integration", "- ui"]
    assert [n for n in named if "did not run" in n] == named[1:]
    assert "integration" not in timings and "ui" not in timings
    assert timings["lint"] == "pass" and "ran-lint" in result.stdout


def test_a_passing_run_ends_green(tmp_path):
    result, _, timings = _run_ci(tmp_path, set())
    assert result.returncode == 0, result.stdout + result.stderr
    assert set(timings.values()) == {"pass"}


# --- runner-deps.sh checks and installs flake.nix's ruff (sp-oqp6vl) -----------

RUNNER_DEPS = REPO_ROOT / "deploy/runner-deps.sh"


def _locked_ruff_version() -> str:
    import tomllib

    packages = tomllib.loads((REPO_ROOT / "uv.lock").read_text())["package"]
    return next(p["version"] for p in packages if p["name"] == "ruff")


def _runner_deps_rig(tmp_path, ruff_store_name=None):
    """A minimal repo and PATH stubs for exercising deploy/runner-deps.sh's ruff check."""
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(RUNNER_DEPS, repo / "deploy/runner-deps.sh")
    shutil.copy(REPO_ROOT / "flake.nix", repo / "flake.nix")
    shutil.copy(REPO_ROOT / "uv.lock", repo / "uv.lock")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    nix_profile_bin = home / ".nix-profile/bin"
    nix_profile_bin.mkdir(parents=True)
    store = tmp_path / "nix-store"

    def write_exec(path: Path, body: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/usr/bin/env bash\n{body}\n")
        path.chmod(0o755)

    def link_store_bin(store_dir_name: str, prog: str):
        target = store / store_dir_name / "bin" / prog
        write_exec(target, "exit 0")
        (nix_profile_bin / prog).symlink_to(target)

    write_exec(bin_dir / "podman", 'echo "podman version 4.9.0"')
    write_exec(bin_dir / "uv", 'echo "uv 0.13.13"')
    write_exec(bin_dir / "dpkg", "exit 0")
    write_exec(bin_dir / "loginctl", 'echo "yes"')
    write_exec(bin_dir / "usermod", "exit 0")

    flake_text = (REPO_ROOT / "flake.nix").read_text()
    mcp_ver = re.search(r'pname = "mcp-conformance";\s+version = "([^"]+)"', flake_text).group(1)
    mat_ver = re.search(r'pname = "dumpster-kit-materializer";\s+version = "([^"]+)"', flake_text).group(1)
    link_store_bin(f"aaaa-mcp-conformance-{mcp_ver}", "mcp-conformance")
    link_store_bin(f"bbbb-dumpster-kit-materializer-{mat_ver}", "dumpster-kit-materializer")

    if ruff_store_name is not None:
        link_store_bin(ruff_store_name, "ruff")

    pin = _locked_ruff_version()
    nix_log = tmp_path / "nix.log"
    write_exec(
        bin_dir / "nix",
        f'printf "%s\\n" "$*" >> "{nix_log}"\n'
        'case "$*" in\n'
        f'  *"profile install {repo}#ruff"*)\n'
        f'    mkdir -p "{store}/cccc-ruff-{pin}/bin"\n'
        f'    printf "#!/usr/bin/env bash\\nexit 0\\n" > "{store}/cccc-ruff-{pin}/bin/ruff"\n'
        f'    chmod +x "{store}/cccc-ruff-{pin}/bin/ruff"\n'
        f'    ln -sf "{store}/cccc-ruff-{pin}/bin/ruff" "{nix_profile_bin}/ruff"\n'
        '    ;;\n'
        'esac\n',
    )

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
    }
    return repo, env, pin, nix_log


def test_runner_deps_check_names_ruff_missing_when_absent(tmp_path):
    repo, env, pin, _ = _runner_deps_rig(tmp_path, ruff_store_name=None)
    result = run(
        ["bash", str(repo / "deploy/runner-deps.sh"), "--check"],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert f"MISSING ruff {pin}" in result.stderr


def test_runner_deps_check_names_ruff_missing_when_at_another_version(tmp_path):
    repo, env, pin, _ = _runner_deps_rig(tmp_path, ruff_store_name="zzzz-ruff-0.0.1")
    result = run(
        ["bash", str(repo / "deploy/runner-deps.sh"), "--check"],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert f"MISSING ruff {pin}" in result.stderr


def test_runner_deps_check_accepts_the_flakes_ruff_version(tmp_path):
    pin = _locked_ruff_version()
    repo, env, _, _ = _runner_deps_rig(tmp_path, ruff_store_name=f"cccc-ruff-{pin}")
    result = run(
        ["bash", str(repo / "deploy/runner-deps.sh"), "--check"],
        env=env, capture_output=True, text=True,
    )
    assert f"runner-deps: ruff {pin}" in result.stdout
    assert "MISSING ruff" not in result.stderr


def test_runner_deps_installs_ruff_from_the_flake(tmp_path):
    repo, env, pin, nix_log = _runner_deps_rig(tmp_path, ruff_store_name="zzzz-ruff-0.0.1")
    result = run(
        ["bash", str(repo / "deploy/runner-deps.sh")],
        env=env, capture_output=True, text=True,
    )
    calls = nix_log.read_text().splitlines()
    assert any("profile remove ruff" in line for line in calls), calls
    assert any(f"profile install {repo}#ruff" in line for line in calls), calls
    assert f"runner-deps: ruff {pin}" in result.stdout
    assert "MISSING ruff" not in result.stderr
