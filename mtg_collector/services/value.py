"""The value of the collection or of one container, with the copies it covers.

A container's total is the `total_value` its repository serves the pages; the
collection's is the same rule (`db/value.py`) over every copy.
"""

from mtg_collector.db.models import (
    BinderRepository,
    BoxRepository,
    CubeRepository,
    DeckGroupRepository,
    DeckRepository,
)
from mtg_collector.db.value import count_sql, value_sql

CONTAINERS = {
    "deck": DeckRepository,
    "cube": CubeRepository,
    "binder": BinderRepository,
    "box": BoxRepository,
    "deck_group": DeckGroupRepository,
}


def collection_value(conn) -> dict:
    total, copies = conn.execute(f"SELECT {value_sql(conn)}, {count_sql()}").fetchone()
    return {"total_value": total, "copy_count": copies}


def container_value(conn, kind: str, container_id: int) -> dict | None:
    """`kind` is a key of CONTAINERS; None when there is no such container."""
    repo = CONTAINERS[kind](conn)
    container = repo.get(container_id)
    if container is None:
        return None
    # A deck names its group, so a group's copies are found by name.
    key = container["name"] if kind == "deck_group" else container_id
    ids = repo.copy_ids_sql(":key")
    copies = conn.execute(f"SELECT {count_sql(ids)}", {"key": key}).fetchone()[0]
    return {"total_value": container["total_value"], "copy_count": copies}
