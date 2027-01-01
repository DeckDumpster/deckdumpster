"""Photo and corner ingest over /mcp (sp-dst7hh), through auth, tenant binding and transport.

Recognition is replaced at the fake agent (``services/fake_agent.py``), OCR and the
image store by in-memory doubles. Background recognition runs on a real ``FairPool``,
and a test waits on the pool's own idle signal.
"""

import base64
import contextlib
import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli import ingest_corners
from mtg_collector.cli.crack_pack_server import recent_ingest_images
from mtg_collector.db.schema import init_db
from mtg_collector.services import fake_agent, ocr
from mtg_collector.services.claude import ClaudeVision
from mtg_collector.services.corner_reading import split_corners
from mtg_collector.tenancy import images
from mtg_collector.tenancy.apikey import NO_KEY_MESSAGE
from mtg_collector.tenancy.fairpool import FairPool
from tests import mcp_world
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "upload_photo", "get_photo", "list_photos", "confirm_photo_cards", "correct_photo_card",
    "skip_photo_card", "delete_photo", "reset_photo", "refinish_photo", "detect_corners",
    "commit_corners",
}

BRIMSTONE = Path(__file__).parent / "fixtures" / "sample-brimstone-mage.jpg"
#: The fixture catalogue's one printing of the card in BRIMSTONE.
BRIMSTONE_ROE = "1f65ebef-e159-4698-8852-650b7b6a08d3"
IDLE_SECONDS = 30


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def fragments(path):
    return [{"text": "Brimstone Mage", "confidence": 0.97,
             "bbox": {"x": 10.0, "y": 10.0, "w": 90.0, "h": 12.0}}]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The image store, in memory: {(tenant, kind, name): bytes}."""
    held: dict = {}

    def put(tenant_id, kind, name, data, *, create_only=False):
        if create_only and (tenant_id, kind, name) in held:
            raise images.ImageExists(name)
        held[(tenant_id, kind, name)] = (
            bytes(data) if isinstance(data, (bytes, bytearray)) else Path(data).read_bytes())
        return "etag"

    @contextlib.contextmanager
    def open_temp(tenant_id, kind, name):
        if (tenant_id, kind, name) not in held:
            raise images.ImageMissing(name)
        local = tmp_path / f"open-{name}"
        local.write_bytes(held[(tenant_id, kind, name)])
        yield local

    monkeypatch.setattr(images, "put", put)
    monkeypatch.setattr(images, "open_temp", open_temp)
    monkeypatch.setattr(images, "exists",
                        lambda tenant_id, kind, name: (tenant_id, kind, name) in held)
    monkeypatch.setattr(images, "link",
                        lambda tenant_id, kind, name: f"https://images.test/{kind}/{name}")
    monkeypatch.setattr(images, "delete",
                        lambda tenant_id, kind, name: held.pop((tenant_id, kind, name), None))
    return held


@pytest.fixture
def pool(monkeypatch):
    workers = FairPool(max_workers=2)
    monkeypatch.setattr(cps, "_ingest_executor", workers)
    yield workers
    workers.shutdown(wait=False)


@pytest.fixture
def photos(world, store, pool, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MTGC_FAKE_AGENT", "1")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(ocr, "run_ocr_with_boxes", fragments)
    world.store = store
    world.pool = pool
    return world


def idle(world):  # noqa: F811
    assert world.pool.wait_idle(IDLE_SECONDS), "recognition never finished"


def upload(world, name="brimstone.jpg", data=None, **arguments):  # noqa: F811
    result = world.ok("upload_photo", filename=name,
                      image=b64(BRIMSTONE.read_bytes() if data is None else data), **arguments)
    return result["id"]


def recognised(world, **arguments):  # noqa: F811
    image_id = upload(world, **arguments)
    idle(world)
    return image_id


def web_upload(world, name="brimstone.jpg"):  # noqa: F811
    body = world.api("POST", "/api/ingest2/upload",
                     files={"file": (name, BRIMSTONE.read_bytes(), "image/jpeg")})
    return body["uploaded"][0]["id"]


def web_process(world, image_id):  # noqa: F811
    """What the Upload page does: stream recognition, leaving the card to disambiguate."""
    r = world.client.post(f"/api/ingest2/process/{image_id}",
                         headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.is_success and "event: matches_ready" in r.text, r.text


def filed(world):  # noqa: F811
    """Every copy that came from a photo, as the collection holds it."""
    return mcp_world.query(
        world.db,
        """SELECT c.printing_id, c.finish, c.condition, c.status, c.source, il.card_index
           FROM ingest_lineage il JOIN collection c ON c.id = il.collection_id
           ORDER BY c.id""")


# --- upload, list, get -----------------------------------------------------------

def test_upload_photo_stores_the_image_in_the_callers_store_and_lists_it(photos):
    image_id = recognised(photos)

    listed = photos.ok("list_photos")["photos"]

    assert [p["id"] for p in listed] == [image_id]
    assert list(photos.store) == [(photos.ids["alice"], "ingest", "brimstone.jpg")]
    assert photos.ok("list_photos", who="bobby") == {"photos": []}
    assert "not found" in photos.refused("get_photo", who="bobby", id=image_id)


def test_upload_photo_returns_while_recognition_is_still_running(photos, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def held_ocr(path):
        started.set()
        assert release.wait(IDLE_SECONDS)
        return fragments(path)

    monkeypatch.setattr(ocr, "run_ocr_with_boxes", held_ocr)
    image_id = upload(photos)
    assert started.wait(IDLE_SECONDS)

    assert photos.ok("get_photo", id=image_id)["status"] == "PROCESSING"
    release.set()
    idle(photos)
    assert photos.ok("get_photo", id=image_id)["status"] == "DONE"


def test_get_photo_shows_each_card_with_candidates_and_confidence(photos):
    photo = photos.ok("get_photo", id=recognised(photos, set_hint="roe"))

    assert photo["status"] == "DONE" and photo["set_hint"] == "roe"
    [card] = photo["cards"]
    assert card["card_idx"] == 0
    assert card["name"] == "Brimstone Mage"
    assert card["confidence"] == 0.97
    assert card["state"] == "chosen" and card["printing_id"] == BRIMSTONE_ROE
    assert [c["printing_id"] for c in card["candidates"]] == [BRIMSTONE_ROE]


def stored_crop(world, image_id):  # noqa: F811
    [(crops,)] = mcp_world.query(
        world.db, "SELECT crops FROM ingest_images WHERE id = ?", (image_id,))
    return json.loads(crops)[0]


def test_get_photo_gives_the_photos_url_and_each_cards_crop(photos):
    image_id = recognised(photos)

    photo = photos.ok("get_photo", id=image_id)

    assert photo["image_url"] == "/api/ingest/image/brimstone.jpg"
    box = stored_crop(photos, image_id)
    assert set(box) == {"x", "y", "w", "h"}
    assert photo["cards"][0]["crop"] == box


def test_image_url_serves_the_photo_whatever_its_filename(photos, monkeypatch):
    name = "my card #1? 100%.jpg"
    monkeypatch.setattr(images, "exists", lambda *key: key in photos.store)
    monkeypatch.setattr(images, "link", lambda tenant_id, kind, held: f"/held/{kind}/{len(held)}")
    photo = photos.ok("get_photo", id=recognised(photos, name=name))

    served = photos.client.get(
        photo["image_url"], headers={"Authorization": f"Bearer {photos.tokens['alice']}"},
        follow_redirects=False)

    assert (served.status_code, served.headers["location"]) == (302, f"/held/ingest/{len(name)}")


def test_list_photos_and_the_recent_route_give_each_cards_crop_and_confidence(photos):
    image_id = recognised(photos)

    [listed] = photos.ok("list_photos")["photos"]
    [page] = photos.api("GET", "/api/ingest2/recent")

    for photo in (listed, page):
        [card] = photo["cards"]
        assert card["confidence"] == 0.97
        assert card["crop"] == stored_crop(photos, image_id)
        assert photo["image_url"] == "/api/ingest/image/brimstone.jpg"


def test_get_photo_lists_only_the_cards_that_can_be_decided(photos, monkeypatch):
    md5 = hashlib.md5(BRIMSTONE.read_bytes()).hexdigest()
    response = fake_agent.RESPONSES[md5]
    stray = {"name": "Stray", "printing_ids": [], "fragment_indices": []}
    monkeypatch.setitem(fake_agent.RESPONSES, md5,
                        {**response, "cards": [*response["cards"], stray]})

    photo = photos.ok("get_photo", id=recognised(photos))

    assert [c["name"] for c in photo["cards"]] == ["Brimstone Mage"]


def test_upload_photo_takes_an_image_larger_than_the_sdks_default_request_limit(photos):
    large = BRIMSTONE.read_bytes() + bytes(5 * 1024 * 1024)

    image_id = upload(photos, data=large)
    idle(photos)

    assert photos.store[(photos.ids["alice"], "ingest", "brimstone.jpg")] == large
    assert photos.ok("get_photo", id=image_id)["id"] == image_id


@pytest.mark.parametrize("arguments,message", [
    ({"filename": "a.gif", "image": b64(b"x")}, ".jpg"),
    ({"filename": "a.jpg", "image": "not base64!"}, "base64"),
    ({"filename": "../a.jpg", "image": b64(b"x")}, "plain"),
])
def test_upload_photo_refuses_what_it_cannot_store(photos, arguments, message):
    assert message in photos.refused("upload_photo", **arguments)
    assert photos.store == {}


def test_upload_photo_refuses_a_name_already_held(photos):
    recognised(photos)

    text = photos.refused("upload_photo", filename="brimstone.jpg", image=b64(b"other"))

    assert "brimstone.jpg" in text and "already" in text


@pytest.mark.parametrize("tool,arguments", [
    ("upload_photo", {"filename": "a.jpg", "image": b64(b"x")}),
    ("detect_corners", {"filename": "a.jpg", "image": b64(b"x")}),
])
def test_a_tool_that_needs_the_key_refuses_as_the_page_does(photos, monkeypatch, tool, arguments):
    monkeypatch.delenv("MTGC_FAKE_AGENT")

    assert photos.refused(tool, **arguments) == NO_KEY_MESSAGE
    assert photos.store == {}


def test_reset_photo_without_a_key_deletes_nothing(photos, monkeypatch):
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)
    before = filed(photos)
    monkeypatch.delenv("MTGC_FAKE_AGENT")

    assert photos.refused("reset_photo", id=image_id) == NO_KEY_MESSAGE
    assert filed(photos) == before


def web(world, path, **request):  # noqa: F811
    """A web request as alice, whatever it is answered with."""
    r = world.client.post(
        path, headers={"Authorization": f"Bearer {world.tokens['alice']}"}, **request)
    return r.status_code, r.json()


WEB_REFUSAL = (503, {"error": NO_KEY_MESSAGE})
JPG = ("other.jpg", b"x", "image/jpeg")
#: Every entry point that would queue recognition: how to call it, and its refusal.
INGEST_ENTRY_POINTS = {
    "web upload": (lambda world, image_id: web(
        world, "/api/ingest2/upload", files={"file": JPG}), WEB_REFUSAL),
    "web reset": (lambda world, image_id: web(
        world, "/api/ingest2/reset", json={"image_id": image_id}), WEB_REFUSAL),
    "web corners": (lambda world, image_id: web(
        world, "/api/corners/detect", files={"file": JPG}), WEB_REFUSAL),
    "upload_photo": (lambda world, image_id: world.refused(
        "upload_photo", filename="other.jpg", image=b64(b"x")), NO_KEY_MESSAGE),
    "reset_photo": (lambda world, image_id: world.refused(
        "reset_photo", id=image_id), NO_KEY_MESSAGE),
    "detect_corners": (lambda world, image_id: world.refused(
        "detect_corners", filename="other.jpg", image=b64(b"x")), NO_KEY_MESSAGE),
}


@pytest.mark.parametrize("entry_point", INGEST_ENTRY_POINTS)
def test_an_ingest_entry_point_refuses_a_keyless_tenant_and_changes_nothing(
        photos, monkeypatch, entry_point):
    call, refusal = INGEST_ENTRY_POINTS[entry_point]
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)
    monkeypatch.delenv("MTGC_FAKE_AGENT")

    def state():
        return (sorted(photos.store), filed(photos),
                mcp_world.query(photos.db, "SELECT id, status FROM ingest_images ORDER BY id"))

    before = state()

    assert (call(photos, image_id), state()) == (refusal, before)


def test_a_web_upload_is_recognised_in_the_uploaders_own_database(photos):
    image_id = web_upload(photos)
    idle(photos)

    assert mcp_world.query(photos.db, "SELECT status FROM ingest_images WHERE id = ?",
                           (image_id,)) == [("DONE",)]


def test_a_waiting_photo_the_tenant_cannot_have_recognised_says_recognition_is_off(
        photos, monkeypatch):
    with closing(sqlite3.connect(photos.db)) as conn, conn:
        waiting, running = (conn.execute(
            "INSERT INTO ingest_images (filename, stored_name, md5, status, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, '2026-12-14', '2026-12-14')",
            (name, name, name, status)).lastrowid
            for name, status in (("a.jpg", "READY_FOR_OCR"), ("b.jpg", "PROCESSING")))

    def shown():
        page = photos.api("GET", "/api/ingest2/recent")
        tool = photos.ok("list_photos")["photos"]
        one = photos.api("GET", f"/api/ingest2/recent?id={waiting}")
        seen = {p["id"]: p["border_status"] for p in page}
        assert seen == {p["id"]: p["border_status"] for p in tool}
        assert seen[waiting] == one[0]["border_status"]
        return seen

    monkeypatch.delenv("MTGC_FAKE_AGENT")
    # The host's own key is not the tenant's: it must not make this photo recognisable.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-key")
    assert shown() == {waiting: "recognition_off", running: "processing"}

    monkeypatch.setenv("MTGC_FAKE_AGENT", "1")
    assert shown() == {waiting: "processing", running: "processing"}


# --- review and confirm ----------------------------------------------------------

def test_confirm_photo_cards_files_the_card_as_the_pages_add_to_collection_does(photos):
    image_id = recognised(photos)
    assert filed(photos) == []

    result = photos.ok("confirm_photo_cards", id=image_id)

    assert result["photo"]["status"] == "INGESTED"
    [copy_id] = result["copy_ids"]
    assert result["photo"]["cards"][0]["copy_id"] == copy_id
    assert filed(photos) == [
        (BRIMSTONE_ROE, "nonfoil", "Near Mint", "owned", "ocr_ingest", 0)]
    assert photos.ok("confirm_photo_cards", id=image_id)["copy_ids"] == []
    assert len(filed(photos)) == 1


def test_confirm_photo_cards_records_the_callers_choice_and_finish(photos):
    image_id = web_upload(photos)
    idle(photos)

    photos.ok("confirm_photo_cards", id=image_id,
              cards=[{"card_idx": 0, "printing_id": BRIMSTONE_ROE, "finish": "foil"}])

    assert [row[1] for row in filed(photos)] == ["foil"]


def test_a_confirmed_printing_outside_the_candidates_joins_them(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    web_process(photos, image_id)
    other = photos.one["printing_id"]

    result = photos.ok("confirm_photo_cards", id=image_id,
                       cards=[{"card_idx": 0, "printing_id": other}])

    assert [c["printing_id"] for c in result["photo"]["cards"][0]["candidates"]] == [
        other, BRIMSTONE_ROE]
    assert [row[0] for row in filed(photos)] == [other]


def test_confirm_photo_cards_files_nothing_while_a_card_is_undecided(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    web_process(photos, image_id)

    result = photos.ok("confirm_photo_cards", id=image_id)

    assert result["copy_ids"] == []
    assert result["photo"]["status"] == "READY_FOR_DISAMBIGUATION"
    assert result["photo"]["cards"][0]["state"] == "pending"


@pytest.mark.parametrize("card,message", [
    ({"card_idx": 1, "printing_id": BRIMSTONE_ROE}, "card_idx"),
    ({"card_idx": 0, "printing_id": "no-such"}, "no-such"),
    ({"card_idx": 0, "printing_id": BRIMSTONE_ROE, "finish": "etched"}, "etched"),
])
def test_confirm_photo_cards_refuses_a_bad_choice_and_changes_nothing(photos, card, message):
    image_id = recognised(photos)
    before = photos.ok("get_photo", id=image_id)

    assert message in photos.refused("confirm_photo_cards", id=image_id, cards=[card])
    assert photos.ok("get_photo", id=image_id) == before
    assert filed(photos) == []


@pytest.mark.parametrize("kind,zone", [
    ("box", None), ("binder", None), ("deck", None), ("deck", "sideboard")])
def test_batch_ingest_puts_its_new_copies_where_named(photos, kind, zone):
    image_id = recognised(photos)
    holder = (photos.built_deck() if kind == "deck" else photos.api(
        "POST", "/api/boxes" if kind == "box" else "/api/binders",
        json={"name": "Shoebox"})["id"])

    photos.api("POST", "/api/ingest2/batch-ingest", json={
        "image_id": image_id, "assign_target": f"{kind}:{holder}",
        **({"assign_zone": zone} if zone else {})})

    [held] = mcp_world.query(
        photos.db,
        """SELECT c.box_id, c.binder_id, dc.deck_id, dc.zone FROM collection c
           JOIN ingest_lineage il ON il.collection_id = c.id
           LEFT JOIN deck_cards dc ON dc.collection_id = c.id""")
    assert held == {
        "box": (holder, None, None, None), "binder": (None, holder, None, None),
        "deck": (None, None, holder, zone or "mainboard")}[kind]


@pytest.mark.parametrize("fields,status", [
    ({"assign_target": "box:999"}, 404),
    ({"assign_target": "shelf:1"}, 400),
    ({"assign_zone": "sideboard"}, 400),
])
def test_batch_ingest_refuses_a_destination_and_files_nothing(photos, fields, status):
    image_id = recognised(photos)

    r = photos.client.post(
        "/api/ingest2/batch-ingest", json={"image_id": image_id, **fields},
        headers={"Authorization": f"Bearer {photos.tokens['alice']}"})

    assert r.status_code == status, r.text
    assert filed(photos) == []


def test_correct_photo_card_changes_the_printing_before_it_is_filed(photos):
    image_id = recognised(photos)
    other = photos.one["printing_id"]

    photo = photos.ok("correct_photo_card", id=image_id, card_idx=0, printing_id=other)

    assert photo["cards"][0]["printing_id"] == other
    assert photo["cards"][0]["candidates"][0]["printing_id"] == other
    photos.ok("confirm_photo_cards", id=image_id)
    assert [row[0] for row in filed(photos)] == [other]


def test_correct_photo_card_replaces_the_copy_of_a_filed_card(photos):
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)
    other = photos.one["printing_id"]

    assert "correct_photo_card" in photos.refused(
        "confirm_photo_cards", id=image_id, cards=[{"card_idx": 0, "printing_id": other}])
    photos.ok("correct_photo_card", id=image_id, card_idx=0, printing_id=other)

    assert [row[0] for row in filed(photos)] == [other]


def test_skip_photo_card_leaves_the_card_out_of_the_collection(photos):
    image_id = recognised(photos)

    photo = photos.ok("skip_photo_card", id=image_id, card_idx=0)

    assert photo["cards"][0]["state"] == "skipped"
    photos.ok("confirm_photo_cards", id=image_id)
    assert filed(photos) == []


def test_skip_photo_card_refuses_a_filed_card(photos):
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)

    assert "already in the collection" in photos.refused(
        "skip_photo_card", id=image_id, card_idx=0)


def test_list_photos_narrowed_to_disambiguation_is_the_pages_list(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    web_process(photos, image_id)

    cards = photos.ok("list_photos", disambiguation=True)["cards"]

    assert cards == photos.api("GET", "/api/ingest2/pending-disambiguation")
    assert [(c["image_id"], c["card_idx"]) for c in cards] == [(image_id, 0)]


def test_the_disambiguation_list_gives_each_cards_confidence_and_photo_url(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    web_process(photos, image_id)

    cards = photos.ok("list_photos", disambiguation=True)["cards"]

    assert cards[0]["confidence"] == 0.97
    assert cards[0]["image_url"] == "/api/ingest/image/brimstone.jpg"
    assert cards == photos.api("GET", "/api/ingest2/pending-disambiguation")


# --- delete, reset, refinish -----------------------------------------------------

def test_delete_photo_removes_the_row_and_the_image(photos):
    image_id = recognised(photos)

    assert photos.ok("delete_photo", id=image_id) == {"deleted": image_id}

    assert photos.ok("list_photos") == {"photos": []}
    assert photos.store == {}
    assert "not found" in photos.refused("delete_photo", id=image_id)


def test_reset_photo_removes_the_copies_and_recognises_the_image_again(photos):
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)

    photos.ok("reset_photo", id=image_id)
    idle(photos)

    assert filed(photos) == []
    assert photos.ok("get_photo", id=image_id)["status"] == "DONE"


def test_refinish_photo_leaves_the_collection_as_the_pages_refinish_does(photos, tmp_path):
    image_id = recognised(photos)
    photos.ok("confirm_photo_cards", id=image_id)
    confirmed = tmp_path / "confirmed.sqlite"
    backup(photos.db, confirmed)

    def state():
        return [mcp_world.query(photos.db, sql) for sql in (
            "SELECT * FROM collection ORDER BY id",
            "SELECT * FROM ingest_lineage ORDER BY id",
            "SELECT id, status, disambiguated, confirmed_finishes FROM ingest_images")]

    photos.api("POST", "/api/ingest2/refinish", json={"image_id": image_id})
    by_page = state()
    backup(confirmed, photos.db)
    assert filed(photos) != []

    photos.ok("refinish_photo", id=image_id)

    assert state() == by_page
    assert filed(photos) == []


def stored_rows(world):  # noqa: F811
    return mcp_world.query(
        world.db, "SELECT id, status, disambiguated, confirmed_finishes FROM ingest_images")


def test_refinish_photo_refuses_a_photo_with_an_undecided_card(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    web_process(photos, image_id)
    before = stored_rows(photos)

    assert "no filed card" in photos.refused("refinish_photo", id=image_id)
    assert stored_rows(photos) == before


def test_refinish_photo_refuses_a_photo_still_to_be_recognised(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    before = stored_rows(photos)

    assert "no filed card" in photos.refused("refinish_photo", id=image_id)
    assert stored_rows(photos) == before


def test_the_same_photo_sent_again_does_not_claim_the_first_ones_copy(photos):
    first = recognised(photos)
    photos.ok("confirm_photo_cards", id=first)

    again = recognised(photos, name="again.jpg")

    [card] = photos.ok("get_photo", id=again)["cards"]
    assert (card["state"], card["copy_id"]) == ("already_ingested", None)
    assert "no filed card" in photos.refused("refinish_photo", id=again)
    assert len(filed(photos)) == 1
    choice = {"card_idx": 0, "printing_id": BRIMSTONE_ROE}
    for tool, arguments in (("confirm_photo_cards", {"cards": [choice]}),
                            ("correct_photo_card", choice),
                            ("skip_photo_card", {"card_idx": 0})):
        assert "earlier upload" in photos.refused(tool, id=again, **arguments)
    assert photos.ok("confirm_photo_cards", id=again)["copy_ids"] == []
    assert len(filed(photos)) == 1


def backup(source, target):
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


@pytest.mark.parametrize("tool", ["reset_photo", "refinish_photo"])
def test_rework_refuses_while_a_deck_holds_the_copy(photos, tool):
    image_id = recognised(photos)
    [copy_id] = photos.ok("confirm_photo_cards", id=image_id)["copy_ids"]
    deck = photos.built_deck("Holder")
    photos.add_copies(deck, [copy_id])

    assert "Holder" in photos.refused(tool, id=image_id)
    assert len(filed(photos)) == 1


# --- corner ingest ---------------------------------------------------------------

def detect(world, name="corners.jpg"):  # noqa: F811
    return world.ok("detect_corners", filename=name, image=b64(BRIMSTONE.read_bytes()))


def test_detect_corners_returns_what_the_page_gets(photos):
    detected = detect(photos)

    web = photos.api("POST", "/api/corners/detect",
                     files={"file": ("corners.jpg", BRIMSTONE.read_bytes(), "image/jpeg")})

    assert detected["cards"] == web["cards"]
    assert [c["printing_id"] for c in detected["cards"]] == [BRIMSTONE_ROE]
    assert detected["skipped"] == [] and detected["errors"] == []
    assert detected["image_key"] != web["image_key"]


def web_detect(world):  # noqa: F811
    return world.api("POST", "/api/corners/detect",
                     files={"file": ("corners.jpg", BRIMSTONE.read_bytes(), "image/jpeg")})


def reading(monkeypatch, *corners):
    """Make the fake agent read these corners in BRIMSTONE."""
    md5 = hashlib.md5(BRIMSTONE.read_bytes()).hexdigest()
    monkeypatch.setitem(fake_agent.CORNER_RESPONSES, md5, list(corners))


def test_detect_corners_says_where_in_the_photo_each_card_was_read(photos, monkeypatch):
    first = {"x": 10, "y": 20, "w": 120, "h": 40}
    second = {"x": 200, "y": 20, "w": 118, "h": 42}
    brimstone = {"rarity": "U", "collector_number": "0137", "set": "ROE", "foil": False}
    reading(monkeypatch, {**brimstone, "box": first}, {**brimstone, "box": second})

    detected = detect(photos)

    assert [(c["corner_idx"], c["box"]) for c in detected["cards"]] == [(0, first), (1, second)]
    assert web_detect(photos)["cards"] == detected["cards"]


def test_detect_corners_gives_every_unresolved_reading_as_data(photos, monkeypatch):
    box = {"x": 1, "y": 2, "w": 3, "h": 4}
    reading(
        monkeypatch,
        {"rarity": "C", "set": "ROE", "foil": False, "box": box},
        {"rarity": "U", "collector_number": "0137", "set": "ZZZ", "foil": True},
        {"rarity": "U", "collector_number": "0137", "set": "ROE", "foil": False},
        {"rarity": "U", "collector_number": "9999", "set": "ROE", "foil": False},
        {"rarity": "T", "collector_number": "9998", "set": "ROE", "foil": False},
    )

    detected = detect(photos)

    fields = ("corner_idx", "box", "rarity", "collector_number", "set", "foil", "reason")
    assert detected["unresolved"] == [dict(zip(fields, row)) for row in (
        (0, box, "C", None, "ROE", False, "incomplete"),
        (1, None, "U", "0137", "ZZZ", True, "unknown_set"),
        (3, None, "U", "9999", "ROE", False, "card_not_found"),
        (4, None, "T", "9998", "ROE", False, "token_not_found"),
    )]
    assert [c["corner_idx"] for c in detected["cards"]] == [2]
    assert web_detect(photos)["unresolved"] == detected["unresolved"]
    assert detected["skipped"] == [{"rarity": "C", "set": "ROE", "foil": False}]
    assert detected["errors"] == [
        "Unknown set code: ZZZ (run `mtg cache all` to populate)",
        "Card not found: U 9999 ROE (run `mtg cache all` to populate)",
        "Token not found: T 9998 in troe (run `mtg cache all` to refresh token data)",
    ]


def test_the_corner_reader_gives_each_box_in_the_upright_photos_pixels(tmp_path):
    photo = tmp_path / "sideways.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: shown upright it is 103 wide and 200 tall
    Image.new("RGB", (200, 103)).save(photo, exif=exif)
    corner = {"rarity": "U", "collector_number": "0137", "set": "ROE", "foil": False}
    reply = json.dumps([
        {**corner, "box": {"x": 0.1, "y": 0.5, "w": 0.25, "h": 0.1}},
        corner,
        {**corner, "box": {"x": 40, "y": 100, "w": 25, "h": 20}},  # not fractions
        {**corner, "box": {"x": 0.5, "y": 0.5, "w": 0.5, "h": 0.5}},  # touches two edges
    ])
    sent = {}

    def create(**request):
        sent.update(request["messages"][0]["content"][0]["source"])
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=reply)])

    reader = ClaudeVision(api_key="unused")
    reader.client = SimpleNamespace(messages=SimpleNamespace(create=create))

    detections, skipped = reader.read_card_corners(str(photo))

    assert [d["box"] for d in detections] == [
        {"x": 10, "y": 100, "w": 26, "h": 20}, None, None,
        {"x": 52, "y": 100, "w": 51, "h": 100}]
    model_saw = tmp_path / "sent.jpg"
    model_saw.write_bytes(base64.b64decode(sent["data"]))
    assert Image.open(model_saw).size == (103, 200)


def test_the_ingest_corners_command_names_each_incomplete_reading(monkeypatch, capsys):
    class Reader:
        def read_card_corners(self, path):
            return split_corners([{"rarity": "C", "set": "ROE", "foil": False}])

    monkeypatch.setattr(ingest_corners, "ClaudeVision", Reader)

    with pytest.raises(SystemExit):
        ingest_corners.run(SimpleNamespace(images=[str(BRIMSTONE)]))

    assert f"{BRIMSTONE}: {{'rarity': 'C', 'set': 'ROE'}}" in capsys.readouterr().out


def test_commit_corners_commits_the_detected_cards_as_one_batch(photos):
    detected = detect(photos)
    cards = detected["cards"] + [{**detected["cards"][0], "foil": True}]

    result = photos.ok("commit_corners", image_key=detected["image_key"], cards=cards)

    assert len(result["added"]) == 2
    [batch] = photos.api("GET", "/api/batches")
    assert (batch["id"], batch["batch_type"], batch["card_count"]) == (
        result["batch_id"], "corner", 2)
    assert batch["batch_uuid"] == result["batch_uuid"]
    assert [(row[1], row[4]) for row in filed(photos)] == [
        ("nonfoil", "corner_ingest"), ("foil", "corner_ingest")]
    assert mcp_world.query(photos.db, "SELECT COUNT(*) FROM collection WHERE batch_id = ?",
                           (result["batch_id"],)) == [(2,)]
    source_md5 = hashlib.md5(BRIMSTONE.read_bytes()).hexdigest()
    assert {r[0] for r in mcp_world.query(photos.db, "SELECT image_md5 FROM ingest_lineage")} \
        == {source_md5}
    [(name,)] = mcp_world.query(
        photos.db, "SELECT DISTINCT source_image FROM collection WHERE batch_id = ?",
        (result["batch_id"],))
    assert photos.ok("get_batch", id=result["batch_id"])["photos"] == [
        {"filename": name, "image_url": f"/api/source-image/{name}"}]
    assert photos.api("GET", f"/api/batches/{result['batch_id']}/cards")["photos"] == [name]
    served = photos.client.get(f"/api/source-image/{name}",
                               headers={"Authorization": f"Bearer {photos.tokens['alice']}"})
    assert served.status_code == 302


def test_commit_corners_joins_a_named_batch_and_assigns_the_deck(photos):
    detected = detect(photos)
    deck = photos.built_deck("Target")
    arguments = {"image_key": detected["image_key"], "cards": detected["cards"],
                 "batch_uuid": "b-1", "deck_id": deck, "deck_zone": "sideboard"}

    first = photos.ok("commit_corners", **arguments)
    second = photos.ok("commit_corners", image_key=detected["image_key"],
                       cards=detected["cards"], batch_uuid="b-1")

    assert first["batch_id"] == second["batch_id"]
    assert mcp_world.query(photos.db, "SELECT zone FROM deck_cards WHERE deck_id = ?",
                           (deck,)) == [("sideboard",)]


@pytest.mark.parametrize("change,message", [
    ({"cards": [{"printing_id": "no-such"}]}, "no-such"),
    ({"image_key": "never-detected.jpg"}, "never-detected.jpg"),
    ({"deck_id": 999}, "deck not found"),
])
def test_commit_corners_refuses_and_adds_nothing(photos, change, message):
    detected = detect(photos)
    arguments = {"image_key": detected["image_key"], "cards": detected["cards"], **change}

    assert message in photos.refused("commit_corners", **arguments)
    assert filed(photos) == []
    assert photos.api("GET", "/api/batches") == []


#: Destination argument -> (the tool that makes one, the tool that lists it).
CONTAINERS = {
    "binder_id": ("create_binder", "get_binder", "binder"),
    "box_id": ("create_box", "get_box", "box"),
    "cube_id": ("create_cube", "get_cube", "cube"),
}


def make_container(world, key, name="Target"):  # noqa: F811
    create, _, kind = CONTAINERS[key]
    return world.ok(create, name=name)[kind]["id"]


def held(world, key, container_id):  # noqa: F811
    result = world.ok(CONTAINERS[key][1], id=container_id)
    # A cube's copies are part of the cube; a binder's and box's sit beside it.
    return {c["copy_id"] for c in result.get("copies", result.get("cube", {}).get("copies"))}


def web_commit(world, **body):  # noqa: F811
    return world.client.post("/api/corners/commit", json=body,
                             headers={"Authorization": f"Bearer {world.tokens['alice']}"})


@pytest.mark.parametrize("key", CONTAINERS)
def test_corner_commit_files_the_copies_in_the_named_container(photos, key):
    detected = detect(photos)
    cards = detected["cards"] * 2
    container = make_container(photos, key)

    tool = photos.ok("commit_corners", image_key=detected["image_key"], cards=cards,
                     **{key: container})
    by_tool = {a["entry_id"] for a in tool["added"]}
    assert len(by_tool) == 2 and held(photos, key, container) == by_tool

    web = web_commit(photos, image_key=detected["image_key"], cards=cards, **{key: container})
    assert web.status_code == 200, web.text
    by_web = {a["entry_id"] for a in web.json()["added"]}
    assert len(by_web) == 2 and held(photos, key, container) == by_tool | by_web


@pytest.mark.parametrize("destination", [
    {"binder_id": 999},
    {"box_id": 999},
    {"cube_id": 999},
    {"binder_id": "binder", "box_id": "box"},
    {"deck_id": "deck", "cube_id": "cube"},
])
def test_corner_commit_to_a_bad_destination_adds_nothing(photos, destination):
    detected = detect(photos)
    made = {"binder": lambda: make_container(photos, "binder_id"),
            "box": lambda: make_container(photos, "box_id"),
            "cube": lambda: make_container(photos, "cube_id"),
            "deck": lambda: photos.built_deck("Deck")}
    destination = {k: made[v]() if isinstance(v, str) else v for k, v in destination.items()}
    arguments = {"image_key": detected["image_key"], "cards": detected["cards"],
                 "batch_uuid": "b-1", **destination}

    photos.refused("commit_corners", **arguments)
    assert web_commit(photos, **arguments).is_client_error
    assert filed(photos) == []
    assert photos.api("GET", "/api/batches") == []


@pytest.mark.parametrize("bad", [{"printing_id": "no-such"}, {}])
def test_corner_commit_names_the_card_it_cannot_resolve(photos, bad):
    detected = detect(photos)
    arguments = {"image_key": detected["image_key"], "cards": [*detected["cards"], bad],
                 "batch_uuid": "b-1"}

    web = web_commit(photos, **arguments)
    refusal = photos.refused("commit_corners", **arguments)

    assert web.status_code == 400, web.text
    assert (web.json()["card_index"], web.json()["printing_id"]) == (1, bad.get("printing_id"))
    assert "card_index 1" in refusal and repr(bad.get("printing_id")) in refusal
    assert filed(photos) == []
    assert photos.api("GET", "/api/batches") == []


# --- who picked, what was skipped, and what filing takes (sp-jzjqig) -------------

def both_reads(world, image_id):  # noqa: F811
    """A photo as get_photo and the recent route give it."""
    [page] = world.api("GET", f"/api/ingest2/recent?id={image_id}")
    return world.ok("get_photo", id=image_id), page


def post(world, path, **body):  # noqa: F811
    return world.api("POST", f"/api/ingest2/{path}", json=body)


def confirm(world, image_id):  # noqa: F811
    post(world, "confirm", image_id=image_id, card_idx=0, printing_id=BRIMSTONE_ROE)


def status_of(world, image_id):  # noqa: F811
    [(status,)] = mcp_world.query(
        world.db, "SELECT status FROM ingest_images WHERE id = ?", (image_id,))
    return status


def photo_of(photos, monkeypatch, name, cards):
    """Upload a photo of its own bytes, whose reading reports `cards`."""
    data = BRIMSTONE.read_bytes() + name.encode()
    response = fake_agent.RESPONSES[hashlib.md5(BRIMSTONE.read_bytes()).hexdigest()]
    monkeypatch.setitem(fake_agent.RESPONSES, hashlib.md5(data).hexdigest(),
                        {**response, "cards": response["cards"] if cards is None else cards})
    return recognised(photos, name=name, data=data)


def failed_photo(photos, monkeypatch, name="failed.jpg"):
    def broken(path):
        raise RuntimeError("the reader broke")

    with monkeypatch.context() as patch:
        patch.setattr(ocr, "run_ocr_with_boxes", broken)
        image_id = recognised(photos, name=name, data=BRIMSTONE.read_bytes() + name.encode())
    assert status_of(photos, image_id) == "ERROR"
    return image_id


def test_reads_say_recognition_picked_until_a_person_confirms(photos):
    image_id = recognised(photos)

    for photo in both_reads(photos, image_id):
        assert photo["cards"][0]["picked_by"] == "recognition"
    confirm(photos, image_id)

    for photo in both_reads(photos, image_id):
        assert photo["cards"][0]["picked_by"] == "person"


def test_filing_every_photo_takes_only_what_a_person_confirmed(photos, monkeypatch):
    confirmed, skipped, unreviewed = (
        photo_of(photos, monkeypatch, f"{n}.jpg", None) for n in ("a", "b", "c"))
    confirm(photos, confirmed)
    post(photos, "skip", image_id=skipped, card_idx=0)

    post(photos, "batch-ingest")

    assert len(filed(photos)) == 1
    listed = {p["id"]: p for p in photos.api("GET", "/api/ingest2/recent")}
    assert set(listed) == {skipped, unreviewed}
    assert listed[skipped]["cards"][0]["state"] == "skipped"
    assert listed[unreviewed]["cards"][0]["picked_by"] == "recognition"
    assert [status_of(photos, i) for i in (confirmed, skipped, unreviewed)] == [
        "INGESTED", "DONE", "DONE"]


def test_filing_every_photo_leaves_an_image_filed_before_as_it_was(photos):
    first = recognised(photos)
    photos.ok("confirm_photo_cards", id=first)
    again = recognised(photos, name="again.jpg")

    post(photos, "batch-ingest")

    assert photos.api("GET", "/api/ingest2/recent") == []
    assert photos.api("GET", f"/api/ingest2/recent?id={again}") == []
    [card] = photos.ok("get_photo", id=again)["cards"]
    assert card["state"] == "already_ingested"
    assert len(filed(photos)) == 1
    assert status_of(photos, again) == "DONE"


def test_a_correction_makes_the_pick_the_persons_and_it_files(photos, monkeypatch):
    image_id = photo_of(photos, monkeypatch, "a.jpg", None)

    post(photos, "correct", image_id=image_id, card_idx=0, printing_id=BRIMSTONE_ROE)

    for photo in both_reads(photos, image_id):
        assert photo["cards"][0]["picked_by"] == "person"
    post(photos, "batch-ingest")
    assert len(filed(photos)) == 1


def test_a_refinished_card_waits_for_a_person_again(photos):
    image_id = recognised(photos)
    confirm(photos, image_id)
    post(photos, "batch-ingest")
    post(photos, "refinish", image_id=image_id)

    post(photos, "batch-ingest")

    assert filed(photos) == []
    for photo in both_reads(photos, image_id):
        assert photo["cards"][0]["picked_by"] == "recognition"


def test_removing_a_card_leaves_the_others_who_picked_them(photos):
    image_id = recognised(photos)
    mcp_world.execute(
        photos.db,
        "UPDATE ingest_images SET disambiguated = ?, picked_by_person = ? WHERE id = ?",
        (json.dumps([BRIMSTONE_ROE, BRIMSTONE_ROE]), json.dumps([False, True]), image_id))

    post(photos, "remove-card", image_id=image_id, card_idx=0)
    post(photos, "batch-ingest")

    assert len(filed(photos)) == 1


def test_filing_marks_a_resent_image_filed_once_its_first_copy_is_deleted(photos):
    first = recognised(photos)
    [copy_id] = photos.ok("confirm_photo_cards", id=first)["copy_ids"]
    again = recognised(photos, name="again.jpg")
    photos.ok("delete_copy", copy_id=copy_id)

    post(photos, "batch-ingest")

    assert filed(photos) == []
    assert status_of(photos, again) == "INGESTED"


def test_a_reading_that_reports_no_card_is_told_apart_from_an_unmatched_card(
        photos, monkeypatch):
    empty = photo_of(photos, monkeypatch, "empty.jpg", [])
    unmatched = photo_of(photos, monkeypatch, "unmatched.jpg",
                         [{"name": "Zzyzx Unknowable", "printing_ids": [],
                           "fragment_indices": [0]}])

    assert [p["no_card_found"] for p in both_reads(photos, empty)] == [True, True]
    assert [p["no_card_found"] for p in both_reads(photos, unmatched)] == [False, False]


def undecided_photo(photos, monkeypatch, kind):
    if kind == "failed":
        return failed_photo(photos, monkeypatch)
    return photo_of(photos, monkeypatch, "empty.jpg", [])


@pytest.mark.parametrize("kind", ["no card found", "failed"])
def test_a_person_confirming_overrides_no_card_found_and_a_failed_reading(
        photos, monkeypatch, kind):
    image_id = undecided_photo(photos, monkeypatch, kind)

    confirm(photos, image_id)

    tool, page = both_reads(photos, image_id)
    for photo in (tool, page):
        assert photo["no_card_found"] is False
        [card] = photo["cards"]
        assert (card["picked_by"], card["printing_id"]) == ("person", BRIMSTONE_ROE)
    assert (tool["error"], page["error_message"], page["border_status"]) == (None, None, "done")
    post(photos, "batch-ingest")
    assert len(filed(photos)) == 1


@pytest.mark.parametrize("kind", ["no card found", "failed"])
def test_a_skip_is_stored_and_survives_filing(photos, monkeypatch, kind):
    image_id = undecided_photo(photos, monkeypatch, kind)

    post(photos, "skip", image_id=image_id, card_idx=0)

    def shown():
        tool, page = both_reads(photos, image_id)
        for photo in (tool, page):
            assert photo["no_card_found"] is False
            assert [c["state"] for c in photo["cards"]] == ["skipped"]
        assert (tool["error"], page["error_message"]) == (None, None)

    shown()
    post(photos, "batch-ingest")
    shown()
    assert status_of(photos, image_id) == "DONE"
    assert filed(photos) == []


def test_a_person_confirms_and_files_a_photo_with_recognition_off(photos, monkeypatch):
    monkeypatch.setattr(cps, "_ingest_executor", None)
    image_id = web_upload(photos)
    monkeypatch.delenv("MTGC_FAKE_AGENT")

    confirm(photos, image_id)

    for photo in both_reads(photos, image_id):
        assert [c["picked_by"] for c in photo["cards"]] == ["person"]
    assert both_reads(photos, image_id)[1]["border_status"] == "done"
    post(photos, "batch-ingest")
    assert len(filed(photos)) == 1
    assert status_of(photos, image_id) == "INGESTED"


def test_reading_a_photo_again_drops_the_persons_decision(photos):
    image_id = recognised(photos)
    confirm(photos, image_id)

    photos.ok("reset_photo", id=image_id)
    idle(photos)

    assert photos.ok("get_photo", id=image_id)["cards"][0]["picked_by"] == "recognition"


def test_the_recent_route_lists_every_candidate_agreeing_first_with_the_notes(photos):
    image_id = recognised(photos)
    conn = sqlite3.connect(photos.db)
    conn.execute(
        "UPDATE ingest_images SET scryfall_matches = ?, claude_result = ? WHERE id = ?",
        (json.dumps([[{"printing_id": "other", "set_code": "xxx"},
                      {"printing_id": "read", "set_code": "fdn"}]]),
         json.dumps([{"name": "Brimstone", "set_code": "FDN", "notes": "a clear photo"}]), image_id))
    conn.commit()
    conn.close()

    [card] = photos.api("GET", f"/api/ingest2/recent?id={image_id}")[0]["cards"]

    assert [c["printing_id"] for c in card["candidates"]] == ["read", "other"]
    assert card["notes"] == "a clear photo"


def test_a_v65_database_gains_who_picked_and_reads_its_stored_pick_as_recognitions(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.sqlite")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.executescript(
        "ALTER TABLE ingest_images DROP COLUMN picked_by_person;"
        "INSERT INTO ingest_images (filename, stored_name, md5, status, disambiguated,"
        " created_at, updated_at) VALUES ('a.jpg', 'a.jpg', 'm', 'DONE', '[\"p-1\"]', 'x', 'x');"
        "DELETE FROM schema_version;"
        "INSERT INTO schema_version (version, applied_at) VALUES (65, 'x');")

    init_db(conn)

    (photo,) = recent_ingest_images(conn, None)
    assert [c["picked_by"] for c in photo["cards"]] == ["recognition"]
    conn.close()
