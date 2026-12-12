"""Which database file a tenant's work reads, and the request's connection to it.

Native routers and the legacy handler both call `tenant_connection`; neither
may call `open_connection` on a path of its own. In multi-tenant mode the
tenant's id names its file; a router that opened the server's single
`db_path` served every tenant the legacy owner's collection (sp-81wvug).
`tests/test_tenant_connection_factory.py` fails any module under
`mtg_collector/routes` or the ASGI app that opens a connection itself.
"""

from mtg_collector.access import multitenant_enabled
from mtg_collector.db.connection import get_db_path, open_connection
from mtg_collector.tenancy import paths as tenant_paths
from mtg_collector.tenancy.context import NoTenantError, current_tenant


def require_tenant(tenant_id: str | None) -> None:
    """Refuse, in multi-tenant mode, work that does not say whose it is."""
    if multitenant_enabled() and tenant_id is None:
        raise NoTenantError(
            "no tenant id: in multi-tenant mode this runs only against a tenant's own "
            "database, never the server's MTGC_DB")


def database_of(tenant_id: str | None) -> str:
    """The file `tenant_id` names, for work that carries the id and no request.

    None is single-tenant mode, served from the configured database.
    """
    require_tenant(tenant_id)
    if multitenant_enabled():
        return str(tenant_paths.tenant_db_file(tenant_id))
    return get_db_path()


def tenant_db_path(default_db_path) -> str:
    """The database file the current request's tenant is served from."""
    # current_tenant() raises outside a resolved request: no answer without one.
    tenant = current_tenant()
    if multitenant_enabled():
        return str(tenant_paths.tenant_db_file(tenant.value))
    return default_db_path


def tenant_connection(default_db_path, shared_path, *, wal=True):
    return open_connection(tenant_db_path(default_db_path), shared_path, wal=wal)
