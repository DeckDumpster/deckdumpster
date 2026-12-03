"""An upload lands in the instance's bucket, never on its volume (sp-3n6ee7).

Looks in the bucket from inside the container: the instance's MinIO sits on its
own podman network and is not published to the host.
"""

import json
import subprocess
import urllib.request
import uuid

from tests.container_store import discover_container, podman_argv
from tests.subprocess_run import DEFAULT_TIMEOUT

_LIST = (
    "import boto3, json, os, sys;"
    "p = boto3.client('s3').get_paginator('list_objects_v2');"
    "print(json.dumps([o['Key'] for pg in p.paginate(Bucket=os.environ['MTGC_LAKE_S3_BUCKET'], Prefix=sys.argv[1])"
    " for o in pg.get('Contents', [])]))"
)


def _in_container(instance_name, *argv):
    out = subprocess.run(
        [*podman_argv(instance_name), "exec", discover_container(instance_name), *argv],
        capture_output=True, text=True, timeout=DEFAULT_TIMEOUT,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout


def _keys(instance_name, prefix):
    return json.loads(_in_container(instance_name, "python3", "-c", _LIST, prefix))


def test_upload_creates_the_object_in_the_bucket_and_no_file_on_the_volume(api, instance_name):
    name = f"imgstore_{uuid.uuid4().hex[:8]}.jpg"
    boundary = "----imgstore"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
        f"Content-Type: image/jpeg\r\n\r\n"
    ).encode() + b"\xff\xd8not-really-a-jpeg" + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{api.base_url}/api/ingest2/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    resp = urllib.request.urlopen(req, context=api._ctx, timeout=30)
    status = resp.status
    assert status == 200
    assert f"tenant-files/single/ingest/{name}" in _keys(instance_name, "tenant-files/single/ingest/")
    on_volume = _in_container(
        instance_name, "sh", "-c",
        f"find /data -name '{name}'",
    )
    assert on_volume.strip() == ""
