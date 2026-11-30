"""The OAuth resource-server side of ``/mcp`` and ``/api`` (Pocket ID is the authorization server).

Pocket ID registers the client, signs the user in, asks for consent, issues the access
token and revokes grants. This module only serves the RFC 9728 protected-resource
metadata that points a client there, and validates the bearer access token it comes back
with: RS256 from Pocket ID's JWKS (``Oidc``'s cache), ``iss``, ``aud`` = this site's
``/mcp`` resource (the one audience, on ``/api`` too), ``exp`` and ``nbf``. Behaviour
follows ``dumpster-kit-mcp-auth``.

The group gate: a stated ``groups`` must contain the required group. Pocket ID APIs cannot
restrict by group and their access tokens carry only ``sub``, so with no ``email`` claim
userinfo is asked with the same token. Where nothing states groups, multi-tenant mode lets
the registry decide (the tenant layer refuses an unbound email) and single-tenant mode,
having no registry, refuses: a valid signature alone admits no one.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import urllib.parse
from dataclasses import dataclass

import jwt
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

METADATA_PATH = "/.well-known/oauth-protected-resource"
USERINFO_CACHE_MAX = 256
USERINFO_TIMEOUT_S = 5

# Nothing configures logging, so only WARNING and above reaches stderr: the audit lines
# are logged there. They never carry a token, an email or a subject.
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BearerUser:
    """Who presented a valid access token."""

    sub: str
    email: str
    groups: tuple[str, ...]
    client: str


@dataclass(frozen=True)
class Refusal:
    status: int
    reason: str
    # A token was presented, so the challenge says what was wrong with it.
    presented: bool = True


def _unauthorized(reason: str) -> Refusal:
    return Refusal(401, reason)


def _forbidden(reason: str) -> Refusal:
    return Refusal(403, reason)


def _is_group_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(g, str) for g in value)


class McpAuth:
    def __init__(self, oidc, *, registry_decides: bool = False):
        self._oidc = oidc
        self._registry_decides = registry_decides
        resource = urllib.parse.urlsplit(oidc.cfg.mcp_resource)
        self.resource_path = resource.path.rstrip("/")
        inserted = METADATA_PATH + self.resource_path
        self.metadata_url = f"{resource.scheme}://{resource.netloc}{inserted}"
        self.metadata_paths = (inserted, METADATA_PATH)
        # token digest -> userinfo answer, oldest first. An expired token never gets
        # as far as the lookup, so an entry is never used past its token's exp.
        self._userinfo: dict[bytes, dict] = {}
        self._userinfo_lock = threading.Lock()

    def on_resource(self, path: str) -> bool:
        return path == self.resource_path or path.startswith(self.resource_path + "/")

    def metadata(self, request: Request) -> Response:
        cfg = self._oidc.cfg
        return JSONResponse(
            {"resource": cfg.mcp_resource, "authorization_servers": [cfg.issuer]},
            headers={"Cache-Control": "no-store"})

    def check(self, authorization: str | None) -> BearerUser | Refusal:
        """Judge an Authorization header. Blocks: it may ask the provider."""
        from mtg_collector.oidc import ALGORITHMS, CLOCK_SKEW_S

        if authorization is None:
            return Refusal(401, "missing_token", presented=False)
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return Refusal(401, "malformed", presented=False)
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return _unauthorized("malformed")
        if header.get("alg") not in ALGORITHMS:
            return _unauthorized("bad_algorithm")
        kid = header.get("kid")
        key = self._oidc._key_for(kid) if isinstance(kid, str) and kid else None
        if key is None:
            return _unauthorized("unknown_key")
        try:
            claims = jwt.decode(
                token, key, algorithms=ALGORITHMS, audience=self._oidc.cfg.mcp_resource,
                issuer=self._oidc.cfg.issuer,
                # Time is checked below, against the injected clock.
                options={"require": ["exp", "aud", "iss", "sub"], "verify_exp": False,
                         "verify_nbf": False, "verify_iat": False})
        except jwt.InvalidAudienceError:
            return _unauthorized("bad_audience")
        except jwt.InvalidIssuerError:
            return _unauthorized("bad_issuer")
        except jwt.InvalidSignatureError:
            return _unauthorized("bad_signature")
        except jwt.PyJWTError:
            return _unauthorized("malformed")
        exp, nbf, sub = claims["exp"], claims.get("nbf"), claims["sub"]
        if not isinstance(exp, (int, float)) or not isinstance(nbf, (int, float, type(None))):
            return _unauthorized("malformed")
        now = self._oidc._clock()
        if exp + CLOCK_SKEW_S <= now:
            return _unauthorized("expired")
        if nbf is not None and nbf > now + CLOCK_SKEW_S:
            return _unauthorized("not_yet_valid")
        if not isinstance(sub, str) or not sub:
            return _unauthorized("no_subject")

        required = self._oidc.cfg.required_group
        groups = claims.get("groups")
        if groups is not None:
            if not _is_group_list(groups):
                return _unauthorized("malformed")
            if required not in groups:
                return _forbidden("not_in_group")
        email = claims.get("email")
        if not isinstance(email, str) or not email:
            info = self._userinfo_for(token)
            if info is None or info.get("sub") != sub:
                return _forbidden("no_identity")
            email = info.get("email")
            if not isinstance(email, str) or not email:
                return _forbidden("no_identity")
            # As the kit reads it, an empty userinfo list states nothing.
            stated = info.get("groups") or []
            if stated:
                if not _is_group_list(stated) or required not in stated:
                    return _forbidden("not_in_group")
                if groups is None:
                    groups = stated
        if groups is None and not self._registry_decides:
            return _forbidden("no_group")
        client = claims.get("client_id") or claims.get("azp") or "unknown"
        return BearerUser(sub=sub, email=email.lower(), groups=tuple(groups or ()),
                          client=str(client))

    def _userinfo_for(self, token: str) -> dict | None:
        """Pocket ID's answer about this token, None when it will not give one."""
        url = self._oidc._userinfo_endpoint
        if url is None:
            return None
        digest = hashlib.sha256(token.encode()).digest()
        with self._userinfo_lock:
            if digest in self._userinfo:
                return self._userinfo[digest]
        resp = self._oidc._http.get(url, timeout=USERINFO_TIMEOUT_S, allow_redirects=False,
                                    headers={"Authorization": f"Bearer {token}"})
        if 400 <= resp.status_code < 500:
            return None
        resp.raise_for_status()
        info = resp.json()
        with self._userinfo_lock:
            self._userinfo[digest] = info
            while len(self._userinfo) > USERINFO_CACHE_MAX:
                del self._userinfo[next(iter(self._userinfo))]
        return info

    def refuse(self, refusal: Refusal) -> Response:
        self.refused(refusal.reason)
        if refusal.status == 403:
            error = 'error="insufficient_scope", '
        elif refusal.presented:
            error = 'error="invalid_token", '
        else:
            error = ""
        return JSONResponse(
            {"error": refusal.reason}, status_code=refusal.status,
            headers={"WWW-Authenticate": f'Bearer {error}resource_metadata="{self.metadata_url}"',
                     "Cache-Control": "no-store"})

    @staticmethod
    def refused(reason: str) -> None:
        log.warning("mcp-auth: refused reason=%s", reason)

    @staticmethod
    def accepted(user: BearerUser) -> None:
        # The client id is the token's own claim: repr keeps it to one line.
        client = user.client if user.client.isprintable() else repr(user.client)
        log.warning("mcp-auth: client=%s accepted", client)
