"""The S3 plumbing: the pytest MinIO, and the test instance's own (sp-ykougm)."""

import subprocess

import pytest

from tests.container_store import discover_container, podman_argv
from tests.subprocess_run import DEFAULT_TIMEOUT


def test_s3_server_is_versioned_and_round_trips(s3_server):
    s3, bucket = s3_server.client, s3_server.bucket
    s3.put_object(Bucket=bucket, Key="k", Body=b"one")
    s3.put_object(Bucket=bucket, Key="k", Body=b"two")
    assert s3.get_object(Bucket=bucket, Key="k")["Body"].read() == b"two"
    versions = s3.list_object_versions(Bucket=bucket, Prefix="k")["Versions"]
    assert len(versions) == 2


def test_instance_container_reaches_its_own_bucket(request, instance_name):
    container = discover_container(instance_name)
    if container is None:
        pytest.skip("no instance container")

    def exec_(*args):
        return subprocess.run(
            [*podman_argv(instance_name), "exec", container, *args],
            capture_output=True, text=True, timeout=DEFAULT_TIMEOUT,
        )

    env = exec_("env").stdout
    if "AWS_ENDPOINT_URL=" not in env and not request.config.getoption("--instance"):
        pytest.skip("default instance was not brought up with --test")
    # A named --instance must have its MinIO: a skip here would read as a pass.
    assert "AWS_ENDPOINT_URL=" in env
    assert "MTGC_LAKE_S3_BUCKET=" in env
    put = exec_(
        "python", "-c",
        "import os, boto3; boto3.client('s3').put_object("
        "Bucket=os.environ['MTGC_LAKE_S3_BUCKET'], Key='probe', Body=b'x')",
    )
    assert put.returncode == 0, put.stderr
