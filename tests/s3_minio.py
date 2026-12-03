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

ROOT_USER = "mtgc-test-access"
ROOT_PASSWORD = "mtgc-test-secret-key"
REGION = "us-east-1"

_IMAGE_FILE = Path(__file__).resolve().parent.parent / "deploy" / "minio.image"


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
# made where the host cannot reach MinIO. Endpoint and keys come from the env.
IN_IMAGE_MAKE_BUCKET = (
    "import os, time, boto3\n"
    "s3 = boto3.client('s3')\n"
    "for _ in range(240):\n"
    "    try:\n"
    "        s3.create_bucket(Bucket=os.environ['BUCKET']); break\n"
    "    except Exception:\n"
    "        time.sleep(0.25)\n"
    "else:\n"
    "    raise SystemExit('MinIO never accepted a bucket')\n"
    "s3.put_bucket_versioning(Bucket=os.environ['BUCKET'],"
    " VersioningConfiguration={'Status': 'Enabled'})\n"
)
