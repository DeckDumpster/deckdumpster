"""The OAuth resource-server side of ``/mcp`` and ``/api`` (Pocket ID is the authorization server).

Pocket ID registers the client, signs the user in, asks for consent, issues the access
token and revokes grants. This module only serves the RFC 9728 protected-resource
metadata that points a client there, and validates the bearer access token it comes back
with: RS256 from Pocket ID's JWKS (``Oidc``'s cache), ``iss``, ``aud`` = this site's
``/mcp`` resource (the one audience, on ``/api`` too), ``exp`` and ``nbf``. Behaviour
follows ``dumpster-kit-mcp-auth``.

The group gate: a stated ``groups`` must contain the required group. Pocket ID APIs cannot
restrict by group, their access tokens carry only ``sub``, and userinfo refuses a token
audienced to a resource, so it is never asked. A token with no ``email`` claim is named by
the ``(issuer, sub)`` the site learned when that person last signed in on the website; an
unlearned subject is refused and told to sign in there. Where the token states no groups,
multi-tenant mode lets the registry decide (the tenant layer refuses an unbound email) and
single-tenant mode, having no registry, refuses: a valid signature alone admits no one.
"""

from __future__ import annotations

import logging
import urllib.parse
from dataclasses import dataclass

import jwt
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

METADATA_PATH = "/.well-known/oauth-protected-resource"

# The agent skills' OAuth client (skill_client.py): Pocket ID registers no clients, so it
# reads this document from the URL the client presents as its id.
SKILL_CLIENT_PATH = "/oauth/skill-client.json"
SKILL_CALLBACK_PORT = 47823
SKILL_REDIRECT_URI = f"http://127.0.0.1:{SKILL_CALLBACK_PORT}/callback"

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
    # What the caller can do about it, when there is something.
    message: str | None = None


def _unauthorized(reason: str) -> Refusal:
    return Refusal(401, reason)


def _forbidden(reason: str) -> Refusal:
    return Refusal(403, reason)


def _is_group_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(g, str) for g in value)


class McpAuth:
    def __init__(self, oidc, *, registry_decides: bool = False, subject_email=None):
        self._oidc = oidc
        self._registry_decides = registry_decides
        # (issuer, sub) -> learned email or None; absent in single-tenant mode.
        self._subject_email = subject_email
        resource = urllib.parse.urlsplit(oidc.cfg.mcp_resource)
        self.resource_path = resource.path.rstrip("/")
        inserted = METADATA_PATH + self.resource_path
        self.metadata_url = f"{resource.scheme}://{resource.netloc}{inserted}"
        self.metadata_paths = (inserted, METADATA_PATH)
        self.skill_client_id = f"{resource.scheme}://{resource.netloc}{SKILL_CLIENT_PATH}"

    def on_resource(self, path: str) -> bool:
        return path == self.resource_path or path.startswith(self.resource_path + "/")

    def metadata(self, request: Request) -> Response:
        cfg = self._oidc.cfg
        return JSONResponse(
            {"resource": cfg.mcp_resource, "authorization_servers": [cfg.issuer]},
            headers={"Cache-Control": "no-store"})

    def skill_client(self) -> Response:
        return JSONResponse({
            "client_id": self.skill_client_id,
            "client_name": "DeckDumpster agent skills",
            "redirect_uris": [SKILL_REDIRECT_URI],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        })

    def check(self, authorization: str | None) -> BearerUser | Refusal:
        """Judge an Authorization header. Blocks: it may fetch keys or read the registry."""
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
            email = (self._subject_email(self._oidc.cfg.issuer, sub)
                     if self._subject_email is not None else None)
            if email is None:
                return self._unknown_subject()
        if groups is None and not self._registry_decides:
            return _forbidden("no_group")
        client = claims.get("client_id") or claims.get("azp") or "unknown"
        return BearerUser(sub=sub, email=email.lower(), groups=tuple(groups or ()),
                          client=str(client))

    def _unknown_subject(self) -> Refusal:
        site = urllib.parse.urlsplit(self._oidc.cfg.redirect_url)
        return Refusal(403, "unknown_subject",
                       message=f"sign in once at {site.scheme}://{site.netloc}/auth/login, "
                               "then reconnect")

    def refuse(self, refusal: Refusal) -> Response:
        self.refused(refusal.reason)
        body = {"error": refusal.reason}
        if refusal.message is not None:
            # No error= code: none fits, and insufficient_scope sends a client after scopes.
            body["message"] = refusal.message
            error = f'error_description="{refusal.message}", '
        elif refusal.status == 403:
            error = 'error="insufficient_scope", '
        elif refusal.presented:
            error = 'error="invalid_token", '
        else:
            error = ""
        return JSONResponse(
            body, status_code=refusal.status,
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
