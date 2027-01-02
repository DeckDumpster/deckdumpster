"""A redeploy brings a filled oidc.env up to the keys the code needs (sp-oqatp3)."""

import importlib.util
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

DEPLOY_DIR = Path(__file__).resolve().parent.parent / "deploy"

_spec = importlib.util.spec_from_file_location("oidc_env_keys", DEPLOY_DIR / "oidc_env_keys.py")
keys = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(keys)

# Every key oidc-env.sh writes except MTGC_MCP_RESOURCE: a file written before it existed.
VALUES = {
    "MTGC_OIDC_ISSUER": "https://issuer.example",
    "MTGC_OIDC_CLIENT_ID": "fixture-client-id",
    "MTGC_OIDC_CLIENT_SECRET": "fixture-client-secret",
    "MTGC_OIDC_REDIRECT_URL": "https://magic.example/auth/callback",
    "MTGC_OIDC_REQUIRED_GROUP": "fixture-group",
    "MTGC_OIDC_COOKIE_KEY": "fixture-cookie-key",
    "MTGC_AUTOMATION_TOKEN": "fixture-token",
    "MTGC_MACHINE_CLIENTS": "fixture-machine-client",
    "MTGC_HEALTH_REQUIRE_AUTH": "1",
}


def fixture_text(*without):
    lines = ["# Written by deploy/oidc-env.sh. Bare values only."]
    lines += [f"{k}={v}" for k, v in VALUES.items() if k not in without]
    return "\n".join(lines) + "\n"


def write_env(tmp_path, text):
    path = tmp_path / "oidc.env"
    path.write_text(text)
    path.chmod(0o644)
    return path


def snapshot(path):
    return path.read_bytes(), path.stat().st_mtime_ns


@pytest.mark.parametrize("trailing_newline", [True, False])
def test_a_missing_derivable_key_is_appended_and_every_line_is_kept(
    tmp_path, capsys, trailing_newline
):
    before = fixture_text() if trailing_newline else fixture_text().rstrip("\n")
    path = write_env(tmp_path, before)

    keys.converge(path, "prod")

    assert path.read_text() == fixture_text() + "MTGC_MCP_RESOURCE=https://magic.example/mcp\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["oidc.env"]
    out = capsys.readouterr()
    assert out.out == "oidc.env: added MTGC_MCP_RESOURCE\n"
    for value in [*VALUES.values(), "https://magic.example/mcp"]:
        assert value not in out.out + out.err

    after = snapshot(path)
    keys.converge(path, "prod")
    assert snapshot(path) == after
    assert "added" not in capsys.readouterr().out


def test_every_derivable_key_comes_from_the_host_or_a_constant(tmp_path):
    derivable = (
        "MTGC_OIDC_ISSUER",
        "MTGC_OIDC_REQUIRED_GROUP",
        "MTGC_HEALTH_REQUIRE_AUTH",
    )
    path = write_env(tmp_path, fixture_text(*derivable))

    keys.converge(path, "prod")

    added = path.read_text()[len(fixture_text(*derivable)) :].splitlines()
    assert sorted(added) == [
        "MTGC_HEALTH_REQUIRE_AUTH=0",
        "MTGC_MCP_RESOURCE=https://magic.example/mcp",
        "MTGC_OIDC_ISSUER=https://id.gantt.pub",
        "MTGC_OIDC_REQUIRED_GROUP=magic-users",
    ]


def test_a_missing_secret_refuses_without_writing_and_names_the_command(tmp_path):
    path = write_env(tmp_path, fixture_text("MTGC_OIDC_CLIENT_SECRET", "MTGC_MACHINE_CLIENTS"))
    before = snapshot(path)

    with pytest.raises(keys.Refusal) as refusal:
        keys.converge(path, "prod")

    assert snapshot(path) == before
    message = str(refusal.value)
    assert "MTGC_OIDC_CLIENT_SECRET" in message
    assert "MTGC_MACHINE_CLIENTS" in message
    assert "bash deploy/oidc-env.sh prod magic.example" in message
    assert str(path) in message
    # The path and host are meant to be there; a tmp path can contain a short value like "1".
    scrubbed = message.replace(str(path), "").replace("magic.example", "")
    for value in VALUES.values():
        assert value not in scrubbed


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_secret_counts_as_missing(tmp_path, blank):
    """The server strips these and reads a blank one as unset."""
    text = fixture_text("MTGC_OIDC_CLIENT_SECRET") + f"MTGC_OIDC_CLIENT_SECRET={blank}\n"
    path = write_env(tmp_path, text)
    before = snapshot(path)

    with pytest.raises(keys.Refusal, match="MTGC_OIDC_CLIENT_SECRET"):
        keys.converge(path, "prod")

    assert snapshot(path) == before


@pytest.mark.parametrize("url", [None, "http://magic.example/other"])
def test_without_a_usable_redirect_url_the_command_shows_a_host_placeholder(tmp_path, url):
    text = fixture_text("MTGC_OIDC_REDIRECT_URL")
    if url:
        text += f"MTGC_OIDC_REDIRECT_URL={url}\n"
    path = write_env(tmp_path, text)
    before = snapshot(path)

    with pytest.raises(keys.Refusal) as refusal:
        keys.converge(path, "prod")

    assert snapshot(path) == before
    assert "MTGC_OIDC_REDIRECT_URL" in str(refusal.value)
    assert "bash deploy/oidc-env.sh prod <host>" in str(refusal.value)
    if url:
        assert url not in str(refusal.value)


def test_the_scaffold_is_left_untouched(tmp_path):
    units_lib = (DEPLOY_DIR / "units-lib.sh").read_text()
    body = units_lib.split("mtgc_scaffold_oidc_env() {", 1)[1]
    scaffold = body.split("<<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0] + "\n"
    assert "#MTGC_OIDC_ISSUER=" in scaffold
    path = write_env(tmp_path, scaffold)
    before = snapshot(path)

    keys.converge(path, "prod")

    assert snapshot(path) == before


def test_a_missing_file_stays_missing(tmp_path):
    keys.converge(tmp_path / "oidc.env", "prod")

    assert list(tmp_path.iterdir()) == []


def test_the_table_has_exactly_the_keys_oidc_env_sh_writes():
    script = (DEPLOY_DIR / "oidc-env.sh").read_text()
    heredoc = script.split('cat > "$tmp" <<ENV\n', 1)[1].split("\nENV\n", 1)[0]
    written = dict(re.findall(r"^([A-Za-z_]\w*)=(.*)$", heredoc, re.MULTILINE))

    assert set(written) == set(keys.KEYS)
    # A derived value is spelled in both places; they must not drift apart.
    for key, derive in keys.KEYS.items():
        if callable(derive):
            # `health` is the script's kept-or-default-0 variable.
            expected = written[key].replace("${host}", "magic.example").replace("${health}", "0")
            assert derive("magic.example") == expected, key
    assert "health=${health:-0}\n" in script


@pytest.mark.parametrize("line", ["", "MTGC_TABLE_KEY=\n", "MTGC_TABLE_KEY=   \n"])
def test_a_missing_or_blank_optional_table_key_still_succeeds(tmp_path, line):
    text = fixture_text() + "MTGC_MCP_RESOURCE=https://magic.example/mcp\n" + line
    path = write_env(tmp_path, text)
    before = snapshot(path)

    keys.converge(path, "prod")

    assert snapshot(path) == before


def test_oidc_env_sh_writes_table_key_without_printing_it_and_handles_missing_secret(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    secret_val = "table-super-secret-value-9876543210"
    aws = bin_dir / "aws"
    aws.write_text(
        "#!/bin/sh\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    */oidc) echo '{\"MTGC_OIDC_CLIENT_ID\":\"i\",\"MTGC_OIDC_CLIENT_SECRET\":\"s\"}'; exit 0 ;;\n"
        "    */cdn-check) echo '{\"MTGC_CDN_CHECK_CLIENT_ID\":\"c\",\"MTGC_CDN_CHECK_CLIENT_SECRET\":\"d\"}'; exit 0 ;;\n"
        "    */table)\n"
        "      if [ \"$HAS_TABLE\" = 1 ]; then\n"
        f"        echo '{{\"MTGC_TABLE_KEY\":\"{secret_val}\"}}'\n"
        "        exit 0\n"
        "      else\n"
        "        echo 'An error occurred (ResourceNotFoundException) when calling GetSecretValue' >&2\n"
        "        exit 254\n"
        "      fi\n"
        "      ;;\n"
        "  esac\n"
        "done\n"
        "exit 1\n"
    )
    aws.chmod(0o755)
    base_env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    # With the table key in Secrets Manager: written to oidc.env (0600) and never printed.
    res = subprocess.run(
        ["bash", str(DEPLOY_DIR / "oidc-env.sh"), "prod", "magic.example"],
        check=True, capture_output=True, text=True, timeout=30,
        env={**base_env, "HAS_TABLE": "1"})
    out = res.stdout + res.stderr
    assert secret_val not in out
    assert secret_val[:8] not in out
    env_file = tmp_path / ".config" / "mtgc" / "prod" / "oidc.env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert f"MTGC_TABLE_KEY={secret_val}\n" in env_file.read_text()

    # Without the table secret in Secrets Manager: succeeds with blank MTGC_TABLE_KEY.
    res2 = subprocess.run(
        ["bash", str(DEPLOY_DIR / "oidc-env.sh"), "prod", "magic.example"],
        check=True, capture_output=True, text=True, timeout=30,
        env={**base_env, "HAS_TABLE": "0"})
    assert secret_val not in res2.stdout + res2.stderr
    assert "MTGC_TABLE_KEY=\n" in env_file.read_text()


def test_cli_resolves_the_instance_file_under_home(tmp_path, monkeypatch, capsys):
    directory = tmp_path / ".config/mtgc/prod"
    directory.mkdir(parents=True)
    path = write_env(directory, fixture_text("MTGC_OIDC_CLIENT_SECRET"))
    monkeypatch.setenv("HOME", str(tmp_path))

    assert keys.main(["converge", "prod"]) == 1
    assert "MTGC_OIDC_CLIENT_SECRET" in capsys.readouterr().err

    path.write_text(fixture_text())
    assert keys.main(["converge", "prod"]) == 0
    assert "added MTGC_MCP_RESOURCE" in capsys.readouterr().out
