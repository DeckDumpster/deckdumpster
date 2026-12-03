"""The pinned MinIO the S3-backed tests run against (sp-ykougm).

One image, named in ``deploy/minio.image`` and read by ``setup.sh --test``,
``tests/lake/tenant_zone.sh`` and here. A real S3-compatible server, not a stub:
versioning, listing and overwrite are the behaviours the image storage rests on.
"""

import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

_DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
_IMAGE_FILE = _DEPLOY / "minio.image"
_KEYS = dict(
    line.split("=", 1)
    for line in (_DEPLOY / "minio-test.env").read_text().splitlines()
    if line and not line.startswith("#")
)
ROOT_USER = _KEYS["MINIO_TEST_ACCESS_KEY"]
ROOT_PASSWORD = _KEYS["MINIO_TEST_SECRET_KEY"]
REGION = _KEYS["MINIO_TEST_REGION"]


def minio_image() -> str:
    return _IMAGE_FILE.read_text().strip()


def aws_env(endpoint: str, bucket: str) -> dict:
    """The env a process needs to reach the bucket: what a test lake.env carries."""
    return {
        "MTGC_LAKE_S3_BUCKET": bucket,
        "AWS_ENDPOINT_URL": endpoint,
        "AWS_ACCESS_KEY_ID": ROOT_USER,
        "AWS_SECRET_ACCESS_KEY": ROOT_PASSWORD,
        "AWS_REGION": REGION,
    }


def run_minio(podman: list, name: str, *network_args: str) -> None:
    subprocess.run(
        [*podman, "run", "-d", "--name", name, *network_args,
         "-e", f"MINIO_ROOT_USER={ROOT_USER}", "-e", f"MINIO_ROOT_PASSWORD={ROOT_PASSWORD}",
         minio_image(), "server", "/data"],
        check=True, capture_output=True, text=True, timeout=600,
    )


def wait_healthy(url: str, tries: int = 240) -> None:
    """Wait on MinIO's own liveness endpoint, never on a sleep of fixed length."""
    for _ in range(tries):
        try:
            if urllib.request.urlopen(f"{url}/minio/health/live", timeout=2).status == 200:
                return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"MinIO never became healthy at {url}")


def make_versioned_bucket(client, bucket: str) -> None:
    client.create_bucket(Bucket=bucket)
    client.put_bucket_versioning(
        Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
    )


# Run inside an image that has boto3 (the instance's own), so a bucket can be
# made where the host cannot reach MinIO; the same script setup.sh --test runs.
IN_IMAGE_MAKE_BUCKET = (_DEPLOY / "make_versioned_bucket.py").read_text()
