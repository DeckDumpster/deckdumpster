"""Upload and reset recognise a tenant's photo in that tenant's database (sp-msmqi3).

The app runs in process against the real image store; Claude and OCR are stubbed.
"""

import pytest

from tests import mcp_world, s3_minio
from tests.agent_tenant_world import (  # noqa: F401  (fixtures)
    RECOGNISED,
    add_image,
    image_status,
    seed_ocr,
    world,
)
from tests.mcp_world import provider, template  # noqa: F401  (fixtures)

PHOTO = b"\xff\xd8not-really-a-jpeg"


@pytest.fixture(autouse=True)
def store(s3_server, monkeypatch):
    for k, v in s3_minio.aws_env(s3_server.endpoint, s3_server.bucket).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)


def _assert_recognised_as_alice(world, image_id):
    world.drain()
    assert image_status(world.dbs["alice"], image_id) in RECOGNISED
    assert world.claude.tool_results == ["ALICE-ONLY"]
    assert mcp_world.query(world.legacy, "SELECT count(*) FROM ingest_images") == [(0,)]


def test_an_upload_is_recognised_in_the_uploaders_database(world):
    seed_ocr(world.dbs["alice"], PHOTO)

    reply = world.request("alice", "POST", "/api/ingest2/upload",
                          files={"files": ("upload.jpg", PHOTO, "image/jpeg")})

    _assert_recognised_as_alice(world, reply.json()["uploaded"][0]["id"])


def test_a_reset_image_is_recognised_again_in_its_owners_database(world):
    from mtg_collector.tenancy import images

    images.put(world.ids["alice"], "ingest", "reset.jpg", PHOTO)
    image_id = add_image(world.dbs["alice"], "reset.jpg", status="DONE")

    world.request("alice", "POST", "/api/ingest2/reset", json={"image_id": image_id})

    _assert_recognised_as_alice(world, image_id)
