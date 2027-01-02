"""Which tenant a request belongs to, and the only way to ask.

A ``TenantId`` can be minted by this module and nowhere else: the constructor
demands a token only the resolvers here hold, so a handler cannot conjure a
tenant out of a string it read from a header. The id travels in a contextvar set
by the front door's middleware, and ``current_tenant()`` *raises* outside a
request -- there is no database outside a resolved request.

Single-tenant mode, the default, is the same path with a resolver that always
returns the one configured tenant.
"""

from __future__ import annotations

import contextlib
import contextvars

_MINT = object()


class NoTenantError(RuntimeError):
    """A tenant-scoped resource was asked for outside a resolved request."""


class TenantId:
    __slots__ = ("_value", "_email")

    def __init__(self, value: str, *, email: str | None = None, _mint: object = None):
        if _mint is not _MINT:
            raise TypeError("TenantId is minted by a tenant resolver, never constructed")
        if not value:
            raise ValueError("a tenant id cannot be empty")
        object.__setattr__(self, "_value", value)
        object.__setattr__(self, "_email", email)

    def __setattr__(self, name, value):
        raise AttributeError("TenantId is immutable")

    @property
    def value(self) -> str:
        return self._value

    @property
    def email(self) -> str | None:
        """The address this request signed in with; None where it has none."""
        return self._email

    def __eq__(self, other):
        return isinstance(other, TenantId) and other._value == self._value

    def __hash__(self):
        return hash(self._value)

    def __repr__(self):
        return f"TenantId({self._value!r})"


SINGLE_TENANT = "single"

_current: contextvars.ContextVar[TenantId | None] = contextvars.ContextVar(
    "mtgc_tenant", default=None
)


class SingleTenantResolver:
    """Resolves every request to the one configured tenant."""

    def __init__(self, value: str = SINGLE_TENANT):
        self._tenant = TenantId(value, _mint=_MINT)

    def resolve(self, scope) -> TenantId:
        return self._tenant

    def resolve_owner(self, sub: str) -> TenantId:
        return self._tenant


class Forbidden(Exception):
    """A verified identity that no tenant claims: a 403 that names the fix."""


class MultiTenantResolver:
    """Verified identity -> registry -> TenantId. Never creates a tenant.

    The id it mints is the tenant's opaque database_id, the only thing a path is
    ever built from.
    """

    def __init__(self, verifier, registry_path=None, oidc=None):
        self._verifier = verifier
        self._registry_path = registry_path
        self._oidc = oidc

    def learn_subject(self, issuer: str, sub: str, email: str) -> None:
        """Remember who a website sign-in's subject is, for its later access tokens."""
        from mtg_collector.db import registry

        conn = registry.open_registry(self._registry_path, create=False)
        try:
            registry.learn_subject(conn, issuer, sub, email)
        finally:
            conn.close()

    def subject_email(self, issuer: str, sub: str) -> str | None:
        from mtg_collector.db import registry

        conn = registry.open_registry(self._registry_path, create=False)
        try:
            return registry.resolve_subject(conn, issuer, sub)
        finally:
            conn.close()

    def _machine_database_id(self, client: str) -> str | None:
        from mtg_collector.db import registry

        conn = registry.open_registry(self._registry_path, create=False)
        try:
            return registry.resolve_machine_client(conn, client)
        finally:
            conn.close()

    def machine_bound(self, client: str) -> bool:
        """True when the registry binds this machine client to a tenant."""
        return self._machine_database_id(client) is not None

    def resolve_owner(self, sub: str) -> TenantId:
        """Resolve a cube owner's OIDC subject to their active TenantId."""
        from mtg_collector.db import registry

        if self._oidc is None:
            raise Forbidden("unknown account")
        conn = registry.open_registry(self._registry_path, create=False)
        try:
            database_id = registry.resolve_subject_tenant(conn, self._oidc.cfg.issuer, sub)
        finally:
            conn.close()
        if database_id is None:
            raise Forbidden("unknown account")
        return TenantId(database_id, _mint=_MINT)

    @staticmethod
    def _access_token(scope):
        from mtg_collector import access

        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope["headers"]}
        return access.token_from(headers, headers.get("cookie"))

    def carries_valid_access(self, scope) -> bool:
        """True when the request's Access JWT verifies: lets it past the sign-in layer."""
        from mtg_collector import access

        token = self._access_token(scope)
        if token is None:
            return False
        try:
            self._verifier.verify(token)
        except access.AccessDenied:
            return False
        return True

    def _account(self, scope) -> tuple[str, str] | None:
        """The (sub, email) of an admitted access token or a signed-in session, else None."""
        # Written by OidcMiddleware alone, once the access token has passed.
        bearer = scope.get("mtgc.bearer_user")
        if bearer is not None:
            return bearer.sub, bearer.email
        if self._oidc is None:
            return None
        from starlette.requests import Request

        user = self._oidc.session(Request(scope))
        if user is None or self._oidc.cfg.required_group not in user["groups"]:
            return None
        return user["sub"], user["email"]

    def resolve(self, scope) -> TenantId:
        from mtg_collector import access
        from mtg_collector.db import registry

        # Written by OidcMiddleware alone, for a GET by a machine client the registry binds.
        machine = scope.get("mtgc.machine_client")
        if machine is not None:
            database_id = self._machine_database_id(machine)
            if database_id is None:
                raise Forbidden(f"machine client {machine} is not bound to a tenant")
            return TenantId(database_id, _mint=_MINT)
        account = self._account(scope)
        if account is None:
            token = self._access_token(scope)
            if token is None:
                raise access.AccessDenied("no Access token or sign-in session")
            email = self._verifier.verify(token).email
        else:
            email = account[1]
        conn = registry.open_registry(self._registry_path, create=False)
        try:
            if account is None:
                # An Access token names no account, only an email, and an email may change
                # hands: once an account claimed the invitation, only that account opens it.
                database_id = registry.resolve_invitation(conn, email)
            else:
                database_id = registry.resolve_account(
                    conn, self._oidc.cfg.issuer, account[0], email)
            taken = database_id is None and registry.resolve_identity(conn, email) is not None
        finally:
            conn.close()
        if taken:
            raise Forbidden(
                f"{email} was invited to a tenant that another account already opened: sign in at "
                f"/auth/login with that account, or ask the operator to run "
                f"`mtg tenant identity remove {email}` and add it again"
            )
        if database_id is None:
            raise Forbidden(
                f"{email or 'this account'} is not bound to a tenant: ask the operator to run "
                f"`mtg tenant create {email or '<email>'}` for a new one, or "
                f"`mtg tenant identity add <email or id> {email or '<email>'}` to share one"
            )
        return TenantId(database_id, email=email, _mint=_MINT)


def current_tenant() -> TenantId:
    tenant = _current.get()
    if tenant is None:
        raise NoTenantError("no tenant is bound: this runs only inside a resolved request")
    return tenant


@contextlib.contextmanager
def bind(tenant: TenantId):
    token = _current.set(tenant)
    try:
        yield tenant
    finally:
        _current.reset(token)
