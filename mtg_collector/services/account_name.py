"""The name a person chose, as the routes and the tools read and write it.

Names are kept in the accounts registry. `tenant_id` None is single-tenant mode,
which has no registry and so no names.
"""

from __future__ import annotations

from contextlib import closing

from mtg_collector.db import registry


def read_name(tenant_id: str | None) -> dict:
    if tenant_id is None:
        return {"accounts": False, "name": None}
    with closing(registry.open_registry(create=False)) as conn:
        return {"accounts": True, "name": registry.get_name(conn, tenant_id)}


def write_name(tenant_id: str, name: str) -> dict:
    """Raises registry.NameNotAllowed or registry.NameTaken."""
    with closing(registry.open_registry(create=False)) as conn:
        return {"accounts": True, "name": registry.set_name(conn, tenant_id, name)}
