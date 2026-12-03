# Create $BUCKET on the S3 endpoint the environment names (boto3's AWS_ENDPOINT_URL
# and keys), waiting for the server to accept it, and turn versioning on. Run
# inside an image that has boto3: `python -c "$(cat deploy/make_versioned_bucket.py)"`
# from setup.sh --test, and by tests/two_tenant_stack.py (sp-ykougm).
import os
import time

import boto3

s3 = boto3.client("s3")
for _ in range(240):
    try:
        s3.create_bucket(Bucket=os.environ["BUCKET"])
        break
    except Exception:
        time.sleep(0.25)
else:
    raise SystemExit("MinIO never accepted a bucket")
s3.put_bucket_versioning(
    Bucket=os.environ["BUCKET"], VersioningConfiguration={"Status": "Enabled"}
)
