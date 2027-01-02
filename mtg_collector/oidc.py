"""Native OIDC sign-in against Pocket ID (the Python counterpart of dumpster-kit-oidc).

The app signs users in itself -- authorization-code flow with PKCE, ``state`` and
``nonce`` -- instead of sitting behind Cloudflare Access's login page. The contract is
the kit's: ``/auth/login``, ``/auth/callback``, ``/auth/logout``; scopes
``openid email profile groups``; the ID token is verified RS256 against the provider's
JWKS (``iss``, ``aud``, ``exp``, ``iat``, ``nonce``); the ``groups`` claim must contain
``REQUIRED_GROUP`` or the user gets a 403 and no session; the session is a signed
``HttpOnly; Secure; SameSite=Lax`` cookie and the group rule is applied again on every
request. A session lasts 30 days from last use (renewed on use, at most once a day) and
ends 90 days after sign-in whatever its use. ``/auth/login`` reached on any origin but the
one in ``MTGC_OIDC_REDIRECT_URL`` first redirects there, so the flow cookie is set where
the callback will read it.

Configuration is the environment, all of it required (one half-set is a startup error):

    MTGC_OIDC_ISSUER          https://id.gantt.pub
    MTGC_OIDC_CLIENT_ID / MTGC_OIDC_CLIENT_SECRET
    MTGC_OIDC_REDIRECT_URL    absolute URL of /auth/callback on this site
    MTGC_OIDC_REQUIRED_GROUP  magic-users
    MTGC_OIDC_COOKIE_KEY      >= 32 bytes, hex or base64
    MTGC_OIDC_SESSION_TTL_SECS  optional, default 30 days
    MTGC_MCP_RESOURCE           optional: this site's /mcp URL. Set, the site is an OAuth
                                resource server (``mcp_auth``); unset or blank, it is not.

Automation (the deploy job's cdn-check, probes) does not sign in: it presents
``Authorization: Bearer $MTGC_AUTOMATION_TOKEN``. ``PUBLIC_PATHS`` are ops probes served
with no credential at all, except /health once ``MTGC_HEALTH_REQUIRE_AUTH=1`` (default 0):
then it needs a session, the automation token, or a Pocket ID
client_credentials bearer JWT whose client id is in ``MTGC_MACHINE_CLIENTS`` (comma
separated). A machine bearer reaches /health and nothing else, unless the tenant registry
binds its client to a tenant (``mtg tenant machine add``): then it may also GET ``/api/*`` as
that tenant, and every other method is refused.

A request that can change something (not GET, HEAD or OPTIONS) and is let in by the session
cookie or a Cloudflare Access token must come from this site's own origin, the scheme and
host of ``MTGC_OIDC_REDIRECT_URL``, or is a 403.

With ``MTGC_MCP_RESOURCE`` set, a Pocket ID access token for that resource is a bearer
on ``/mcp`` (which then takes nothing else of a person's) and on ``/api/*``. Pages stay
cookie-only.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import urllib.parse
from dataclasses import dataclass

import jwt
import requests
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from mtg_collector.cli.page_routes import DRAFT_PATH, INVITE_PATH
from mtg_collector.mcp_auth import SKILL_CLIENT_PATH, McpAuth, Refusal
from mtg_collector.table_access import TABLE_PATH, TABLE_WRITE_PATH, table_write_refusal

ENV_PREFIX = "MTGC_OIDC_"
ENV_AUTOMATION_TOKEN = "MTGC_AUTOMATION_TOKEN"
ENV_MACHINE_CLIENTS = "MTGC_MACHINE_CLIENTS"
ENV_HEALTH_REQUIRE_AUTH = "MTGC_HEALTH_REQUIRE_AUTH"
ENV_MCP_RESOURCE = "MTGC_MCP_RESOURCE"
_REQUIRED = ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URL", "REQUIRED_GROUP",
             "COOKIE_KEY")

SESSION_COOKIE = "dk_session"
FLOW_COOKIE = "dk_oidc_flow"
FLOW_TTL_S = 600
DEFAULT_SESSION_TTL_S = 30 * 86400
MAX_SESSION_AGE_S = 90 * 86400
RENEW_AFTER_S = 86400
SCOPES = "openid email profile groups"
CLOCK_SKEW_S = 60
JWKS_REFETCH_MIN_S = 60
ALGORITHMS = ["RS256"]

# Ops probes (serving-check, backup-check, cdn-check's /health): no credential.
# There is no loopback exemption: a rootless podman publish rewrites the peer address, so a
# host-local probe is indistinguishable from the tunnel (sp-3yi3j0). Host probes carry the
# machine token (deploy/machine-token.sh).
PUBLIC_PATHS = ("/health", "/api/backup-status")
HEALTH_PATH = "/health"

# Marks a 401 as "sign in again", which static/session-guard.js turns into the login redirect.
LOGIN_REQUIRED_HEADER = "X-Login-Required"

log = logging.getLogger(__name__)


class OidcConfigError(RuntimeError):
    """The OIDC configuration is partial, malformed, or incompatible with the mode."""


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    client_id: str
    client_secret: str
    redirect_url: str
    required_group: str
    cookie_key: bytes
    session_ttl_s: int
    automation_token: str | None
    machine_clients: frozenset[str]
    health_require_auth: bool
    mcp_resource: str | None


def _decode_key(raw: str) -> bytes | None:
    if len(raw) % 2 == 0:
        try:
            return bytes.fromhex(raw)
        except ValueError:
            pass
    for decode in (base64.b64decode, lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))):
        try:
            return decode(raw)
        except (binascii.Error, ValueError):
            continue
    return None


def load_config(environ=None) -> OidcConfig | None:
    """The configured sign-in, None when unconfigured, fatal when partial."""
    env = environ if environ is not None else os.environ
    values = {k: env.get(ENV_PREFIX + k, "").strip() for k in _REQUIRED}
    if not any(values.values()):
        return None
    missing = [ENV_PREFIX + k for k in _REQUIRED if not values[k]]
    if missing:
        raise OidcConfigError(f"missing environment: {', '.join(missing)}")
    key = _decode_key(values["COOKIE_KEY"])
    if key is None or len(key) < 32:
        raise OidcConfigError(f"{ENV_PREFIX}COOKIE_KEY must be hex or base64 of at least 32 bytes")
    ttl_raw = env.get(ENV_PREFIX + "SESSION_TTL_SECS", "").strip()
    try:
        ttl = int(ttl_raw) if ttl_raw else DEFAULT_SESSION_TTL_S
    except ValueError:
        raise OidcConfigError(f"{ENV_PREFIX}SESSION_TTL_SECS must be whole seconds") from None
    token = env.get(ENV_AUTOMATION_TOKEN, "").strip() or None
    if token is not None and len(token) < 32:
        raise OidcConfigError(f"{ENV_AUTOMATION_TOKEN} must be at least 32 characters")
    clients = frozenset(c.strip() for c in env.get(ENV_MACHINE_CLIENTS, "").split(",") if c.strip())
    flag = env.get(ENV_HEALTH_REQUIRE_AUTH, "0").strip() or "0"
    if flag not in ("0", "1"):
        raise OidcConfigError(f"{ENV_HEALTH_REQUIRE_AUTH} must be 0 or 1")
    resource = env.get(ENV_MCP_RESOURCE, "").strip() or None
    if resource is not None:
        parts = urllib.parse.urlsplit(resource)
        if parts.scheme not in ("http", "https") or not parts.netloc or not parts.path.strip("/"):
            raise OidcConfigError(
                f"{ENV_MCP_RESOURCE} must be this site's absolute http(s) /mcp URL")
    return OidcConfig(
        issuer=values["ISSUER"].rstrip("/"),
        client_id=values["CLIENT_ID"],
        client_secret=values["CLIENT_SECRET"],
        redirect_url=values["REDIRECT_URL"],
        required_group=values["REQUIRED_GROUP"],
        cookie_key=key,
        session_ttl_s=ttl,
        automation_token=token,
        machine_clients=clients,
        health_require_auth=flag == "1",
        mcp_resource=resource,
    )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _random(n: int) -> str:
    return _b64(secrets.token_bytes(n))


class Signer:
    """HMAC-signed cookie values, domain-separated by cookie name."""

    def __init__(self, key: bytes):
        self._key = key

    def _mac(self, name: str, body: str) -> str:
        return _b64(hmac.new(self._key, f"{name}.{body}".encode(), hashlib.sha256).digest())

    def seal(self, name: str, payload: dict) -> str:
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        return f"{body}.{self._mac(name, body)}"

    def open(self, name: str, value: str) -> dict | None:
        body, _, mac = value.partition(".")
        if not body or not hmac.compare_digest(mac, self._mac(name, body)):
            return None
        try:
            return json.loads(_unb64(body))
        except ValueError:
            return None


def safe_return_to(value: str) -> str:
    """Only a path on this site: a leading /, no //, no backslash, no control characters."""
    ok = (value.startswith("/") and not value.startswith("//") and "\\" not in value
          and not any(ord(c) < 32 or ord(c) == 127 for c in value))
    return value if ok else "/"


def _cookie_header(name: str, value: str, path: str, max_age: int) -> str:
    return f"{name}={value}; Path={path}; HttpOnly; Secure; SameSite=Lax; Max-Age={max_age}"


FORBIDDEN_HTML = (
    "<!doctype html><title>Access denied</title><h1>Access denied</h1>"
    "<p>You are signed in, but your account is not a member of the group this site "
    'requires. Ask the owner to add you, then <a href="/auth/logout">sign out</a> '
    "and back in.</p>"
)


def _refusal(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


class Oidc:
    def __init__(self, config: OidcConfig, *, http=None, clock=time.time):
        self.cfg = config
        self._http = http or requests.Session()
        self._clock = clock
        self._signer = Signer(config.cookie_key)
        self._keys: dict[str, object] = {}
        self._keys_fetched_at: float | None = None
        url = f"{config.issuer}/.well-known/openid-configuration"
        disc = self._get_json(url)
        if disc["issuer"].rstrip("/") != config.issuer:
            raise OidcConfigError(
                f"discovery issuer {disc['issuer']} does not match configured {config.issuer}")
        self._authorization_endpoint = disc["authorization_endpoint"]
        self._token_endpoint = disc["token_endpoint"]
        self._jwks_uri = disc["jwks_uri"]
        self._refresh_keys()

    # -- provider -----------------------------------------------------------------
    def _get_json(self, url: str) -> dict:
        resp = self._http.get(url, timeout=10, allow_redirects=False)
        resp.raise_for_status()
        return resp.json()

    def _refresh_keys(self) -> None:
        keys = {}
        for jwk in self._get_json(self._jwks_uri).get("keys", []):
            if jwk.get("kty") == "RSA" and jwk.get("kid"):
                keys[jwk["kid"]] = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        self._keys = keys
        self._keys_fetched_at = self._clock()

    def _key_for(self, kid: str):
        if kid not in self._keys and self._clock() - self._keys_fetched_at >= JWKS_REFETCH_MIN_S:
            self._refresh_keys()
        return self._keys.get(kid)

    def _verify_id_token(self, token: str, nonce: str) -> dict:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise PermissionError("invalid id_token") from None
        if header.get("alg") not in ALGORITHMS or not header.get("kid"):
            raise PermissionError("invalid id_token")
        key = self._key_for(header["kid"])
        if key is None:
            raise PermissionError("id_token signed by unknown key")
        try:
            claims = jwt.decode(
                token, key, algorithms=ALGORITHMS, audience=self.cfg.client_id,
                issuer=self.cfg.issuer, options={"require": ["exp", "iat", "iss", "aud"],
                                                 "verify_exp": False, "verify_iat": False})
        except jwt.PyJWTError:
            raise PermissionError("id_token rejected") from None
        now = self._clock()
        if (claims["exp"] + CLOCK_SKEW_S <= now or claims["iat"] > now + CLOCK_SKEW_S):
            raise PermissionError("id_token outside its validity")
        if claims.get("nonce") != nonce:
            raise PermissionError("nonce mismatch")
        if not claims.get("sub"):
            raise PermissionError("id_token has no subject")
        return claims

    def own_origin(self, request: Request) -> bool:
        """True when the browser says this site's own page sent the request.

        ``Origin`` decides; ``Sec-Fetch-Site`` is read only where there is none. The
        request's ``Host`` is never consulted.
        """
        origin = request.headers.get("origin")
        if origin is None:
            return request.headers.get("sec-fetch-site") == "same-origin"
        site = urllib.parse.urlsplit(self.cfg.redirect_url)
        return origin == f"{site.scheme}://{site.netloc}".lower()

    # -- session ------------------------------------------------------------------
    def session(self, request: Request) -> dict | None:
        raw = request.cookies.get(SESSION_COOKIE)
        user = self._signer.open(SESSION_COOKIE, raw) if raw else None
        now = self._clock()
        if user is None or user.get("exp", 0) <= now:
            return None
        if "signed_in" in user and now >= user["signed_in"] + MAX_SESSION_AGE_S:
            return None
        return user

    def renewal(self, user: dict) -> str | None:
        """A set-cookie value re-sealing ``user`` for a fresh TTL, None if not due.

        A cookie sealed before ``signed_in`` existed counts as signed in now.
        """
        now = int(self._clock())
        ttl = self.cfg.session_ttl_s
        if user["exp"] - now >= ttl - RENEW_AFTER_S:
            return None
        signed_in = user.get("signed_in", now)
        exp = min(now + ttl, signed_in + MAX_SESSION_AGE_S)
        renewed = {**user, "signed_in": signed_in, "exp": exp}
        return _cookie_header(SESSION_COOKIE, self._signer.seal(SESSION_COOKIE, renewed),
                              "/", exp - now)

    def automation_ok(self, request: Request) -> bool:
        expected = self.cfg.automation_token
        auth = request.headers.get("authorization", "")
        scheme, _, presented = auth.partition(" ")
        return (expected is not None and scheme.lower() == "bearer"
                and hmac.compare_digest(presented.strip().encode(), expected.encode()))

    def machine_client(self, request: Request) -> str | None:
        """The allow-listed client id of a valid client_credentials bearer JWT, else None."""
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or token.count(".") != 2 or not self.cfg.machine_clients:
            return None
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALGORITHMS or not header.get("kid"):
                return None
            key = self._key_for(header["kid"])
            if key is None:
                return None
            claims = jwt.decode(
                token, key, algorithms=ALGORITHMS, issuer=self.cfg.issuer,
                options={"require": ["exp", "iss"], "verify_aud": False,
                         "verify_exp": False})
        except jwt.PyJWTError:
            return None
        if claims["exp"] + CLOCK_SKEW_S <= self._clock():
            return None
        client = claims.get("client_id") or claims.get("azp") or claims.get("sub")
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else list(aud or [])
        if client not in self.cfg.machine_clients or client not in audiences:
            return None
        return client

    # -- routes -------------------------------------------------------------------
    def login(self, request: Request) -> Response:
        canonical = urllib.parse.urlsplit(self.cfg.redirect_url)
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host = request.headers.get("host", "")
        if (proto, host) != (canonical.scheme, canonical.netloc):
            target = f"{canonical.scheme}://{canonical.netloc}/auth/login"
            if "return_to" in request.query_params:
                target += "?" + urllib.parse.urlencode(
                    {"return_to": request.query_params["return_to"]})
            return RedirectResponse(target, status_code=303)
        verifier = _random(48)
        flow = {
            "state": _random(24), "nonce": _random(24), "verifier": verifier,
            "return_to": safe_return_to(request.query_params.get("return_to", "/")),
            "exp": int(self._clock()) + FLOW_TTL_S,
        }
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        query = urllib.parse.urlencode({
            "response_type": "code", "client_id": self.cfg.client_id,
            "redirect_uri": self.cfg.redirect_url, "scope": SCOPES,
            "state": flow["state"], "nonce": flow["nonce"],
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        sep = "&" if "?" in self._authorization_endpoint else "?"
        resp = RedirectResponse(f"{self._authorization_endpoint}{sep}{query}", status_code=303)
        resp.headers.append("set-cookie", _cookie_header(
            FLOW_COOKIE, self._signer.seal(FLOW_COOKIE, flow), "/auth", FLOW_TTL_S))
        return resp

    def callback(self, request: Request, learn_subject=None, refused_invite=None) -> Response:
        raw = request.cookies.get(FLOW_COOKIE)
        flow = self._signer.open(FLOW_COOKIE, raw) if raw else None
        q = request.query_params
        if raw is None:
            return self._refused(request, "no_flow_cookie", 400,
                                 "sign-in expired or not started; try again")
        if flow is None:
            return self._refused(request, "flow_cookie_invalid", 400,
                                 "sign-in expired or not started; try again")
        if flow.get("exp", 0) <= self._clock():
            return self._refused(request, "flow_expired", 400,
                                 "sign-in expired or not started; try again")
        if q.get("state") != flow["state"]:
            return self._refused(request, "state_mismatch", 400, "state mismatch")
        if "error" in q:
            return self._refused(request, "provider_error", 401,
                                 "the provider refused the sign-in")
        code = q.get("code")
        if not code:
            return self._refused(request, "no_code", 400, "no authorization code")
        try:
            resp = self._http.post(self._token_endpoint, timeout=10, allow_redirects=False, data={
                "grant_type": "authorization_code", "code": code,
                "redirect_uri": self.cfg.redirect_url, "client_id": self.cfg.client_id,
                "client_secret": self.cfg.client_secret, "code_verifier": flow["verifier"],
            })
        except requests.RequestException:
            return self._refused(request, "token_endpoint_unreachable", 502, "provider unreachable")
        if not resp.ok:
            return self._refused(request, "token_exchange_refused", 401, "the provider refused the code")
        try:
            claims = self._verify_id_token(resp.json()["id_token"], flow["nonce"])
        except (KeyError, ValueError):
            return self._refused(request, "malformed_token_response", 502, "malformed token response")
        except PermissionError as exc:
            return self._refused(request, "id_token_rejected", 401, str(exc))

        clear_flow = _cookie_header(FLOW_COOKIE, "", "/auth", 0)
        groups = claims.get("groups") or []
        if self.cfg.required_group not in groups:
            # Someone who came from an invite link reads that link's words.
            invite = INVITE_PATH.fullmatch(flow["return_to"])
            denied = (refused_invite(invite[1]) if invite and refused_invite
                      else HTMLResponse(FORBIDDEN_HTML, status_code=403))
            denied.headers.append("set-cookie", clear_flow)
            return denied
        user = {
            "sub": claims["sub"], "email": (claims.get("email") or "").lower(),
            "name": claims.get("name") or claims.get("preferred_username") or "",
            "groups": groups, "signed_in": int(self._clock()),
            "exp": int(self._clock()) + self.cfg.session_ttl_s,
        }
        if learn_subject is not None and user["email"]:
            learn_subject(self.cfg.issuer, claims["sub"], user["email"])
        out = RedirectResponse(safe_return_to(flow["return_to"]), status_code=303)
        out.headers.append("set-cookie", _cookie_header(
            SESSION_COOKIE, self._signer.seal(SESSION_COOKIE, user), "/",
            self.cfg.session_ttl_s))
        out.headers.append("set-cookie", clear_flow)
        return out

    @staticmethod
    def _refused(request: Request, reason: str, status: int, message: str) -> Response:
        # Names only: never a cookie value, code or state.
        h = request.headers
        log.warning(
            "oidc: callback refused reason=%s host=%s proto=%s cookies=%s ua=%s",
            reason, h.get("host", "-"), h.get("x-forwarded-proto", request.url.scheme),
            ",".join(sorted(request.cookies)) or "-", h.get("user-agent", "-"))
        return _refusal(status, message)

    def logout(self, request: Request) -> Response:
        out = RedirectResponse("/", status_code=303)
        out.headers.append("set-cookie", _cookie_header(SESSION_COOKIE, "", "/", 0))
        return out


class OidcMiddleware:
    """Outermost ASGI layer: every human path needs a session in the required group.

    A changing request let in by a cookie or an Access token must also come from this
    site (``Oidc.own_origin``). That is checked here, in front of every route.

    Browser navigations are sent to /auth/login (never from what the virtual table
    reads, ``TABLE_PATH``); in-page requests (fetch/XHR) get a 401 the page turns into
    that redirect. A user
    signed in outside the group gets the 403 page. Public probes and automation
    (bearer token) pass. With a resource server configured, ``/mcp`` is judged by the
    access token alone, and so is an ``/api/*`` request that presents a bearer; this
    layer is the only writer of ``scope["mtgc.bearer_user"]`` and ``scope["mtgc.machine_client"]``.
    """

    def __init__(self, app, oidc: Oidc, also_accepts=None, multi: bool = False,
                 learn_subject=None, subject_email=None, machine_bound=None,
                 refused_invite=None):
        self.app = app
        self.multi = multi
        # Multi-tenant mode: token -> the invite page, for a sign-in outside the group.
        self.refused_invite = refused_invite
        # Multi-tenant mode: client id -> True when the registry binds it to a tenant.
        self.machine_bound = machine_bound
        self.oidc = oidc
        self.mcp = (McpAuth(oidc, registry_decides=multi, subject_email=subject_email)
                    if oidc.cfg.mcp_resource is not None else None)
        # Multi-tenant mode: the tenant layer records each website sign-in's subject.
        self.learn_subject = learn_subject
        # Multi-tenant mode: a request carrying a valid Access JWT passes to the
        # tenant layer, which verifies it again and resolves the tenant.
        self.also_accepts = also_accepts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        path = scope["path"]
        routes = {"/auth/login": self.oidc.login,
                  "/auth/callback": functools.partial(self.oidc.callback,
                                                      learn_subject=self.learn_subject,
                                                      refused_invite=self.refused_invite),
                  "/auth/logout": self.oidc.logout}
        if path in routes:
            response = await asyncio.to_thread(routes[path], request)
            await response(scope, receive, send)
            return
        if self.mcp is not None and path == SKILL_CLIENT_PATH:
            await self.mcp.skill_client()(scope, receive, send)
            return
        if self.mcp is not None and path in self.mcp.metadata_paths:
            await self.mcp.metadata(request)(scope, receive, send)
            return
        if TABLE_WRITE_PATH.fullmatch(path):
            refusal = table_write_refusal(scope)
            if refusal is not None:
                status, msg = refusal
                headers = {"cache-control": "private, no-store"} if self.multi else None
                await JSONResponse({"error": msg}, status_code=status, headers=headers)(
                    scope, receive, send)
                return
            scope["mtgc.table_writer"] = True
            await self.app(scope, receive, send)
            return
        # An invite link opens without a sign-in; the tenant layer works out who it is.
        if self.multi and scope["method"] == "GET" and INVITE_PATH.fullmatch(path):
            user = self.oidc.session(request)
            if user is not None and self.oidc.cfg.required_group not in user["groups"]:
                scope["mtgc.no_account"] = True
            await self.app(scope, receive, send)
            return
        gated = path == HEALTH_PATH and self.oidc.cfg.health_require_auth
        if (path in PUBLIC_PATHS and not gated) or self.oidc.automation_ok(request):
            await self.app(scope, receive, send)
            return
        machine = await asyncio.to_thread(self.oidc.machine_client, request)
        if machine is not None:
            if path == HEALTH_PATH:
                await self.app(scope, receive, send)
            elif (path.startswith("/api/") and self.machine_bound is not None
                  and await asyncio.to_thread(self.machine_bound, machine)):
                if scope["method"] != "GET":
                    await JSONResponse(
                        {"error": "a machine client bound to a tenant may only read (GET)"},
                        status_code=405, headers={"allow": "GET"})(scope, receive, send)
                else:
                    scope["mtgc.machine_client"] = machine
                    await self.app(scope, receive, send)
            else:
                await JSONResponse(
                    {"error": "a machine token reaches /health and nothing else"},
                    status_code=401)(scope, receive, send)
            return
        if self.mcp is not None:
            authorization = request.headers.get("authorization")
            if self.mcp.on_resource(path):
                await self._bearer(authorization, scope, receive, self._no_store(send))
                return
            scheme = (authorization or "").partition(" ")[0].lower()
            if path.startswith("/api/") and scheme == "bearer":
                await self._bearer(authorization, scope, receive, send)
                return
        carried = (self.also_accepts is not None
                   and await asyncio.to_thread(self.also_accepts, scope))
        user = None if carried else self.oidc.session(request)
        signed_in = user is not None and self.oidc.cfg.required_group in user["groups"]
        if ((carried or signed_in) and scope["method"] not in ("GET", "HEAD", "OPTIONS")
                and not self.oidc.own_origin(request)):
            await _refusal(403, "a change must come from this site's own pages")(
                scope, receive, send)
            return
        if carried:
            await self.app(scope, receive, send)
            return
        if signed_in:
            renewed = self.oidc.renewal(user)
            if renewed is None:
                await self.app(scope, receive, send)
                return

            async def send_renewed(message):
                if message["type"] == "http.response.start":
                    message = {**message, "headers": [
                        *message.get("headers", []), (b"set-cookie", renewed.encode())]}
                await send(message)

            await self.app(scope, receive, send_renewed)
            return
        # So does a finished draft: its page holds nobody's data, and puts the draft
        # aside before anyone is sent to sign in.
        if scope["method"] == "GET" and DRAFT_PATH.fullmatch(path):
            scope["mtgc.visitor"] = True
            if user is not None:
                scope["mtgc.no_account"] = True
            await self.app(scope, receive, send)
            return
        if user is not None:
            response: Response = HTMLResponse(FORBIDDEN_HTML, status_code=403)
        elif not gated and not TABLE_PATH.fullmatch(path) and self._navigates(scope):
            target = scope["raw_path"].decode("latin-1")
            if scope["query_string"]:
                target += "?" + scope["query_string"].decode("latin-1")
            response = RedirectResponse(
                "/auth/login?" + urllib.parse.urlencode({"return_to": target}), status_code=303)
        else:
            response = JSONResponse({"error": "sign-in required"}, status_code=401,
                                    headers={LOGIN_REQUIRED_HEADER: "1"})
        await response(scope, receive, send)

    async def _bearer(self, authorization, scope, receive, send):
        """Admit by access token or refuse: never a redirect, never the session."""
        verdict = await asyncio.to_thread(self.mcp.check, authorization)
        if isinstance(verdict, Refusal):
            await self.mcp.refuse(verdict)(scope, receive, send)
            return
        scope["mtgc.bearer_user"] = verdict
        await self.app(scope, receive, send)

    @staticmethod
    def _no_store(send):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    *((k, v) for k, v in message.get("headers", [])
                      if k.lower() != b"cache-control"),
                    (b"cache-control", b"no-store")]}
            await send(message)
        return wrapped

    @staticmethod
    def _navigates(scope) -> bool:
        """A browser navigation can follow a redirect to the login page; a fetch cannot.

        ``Sec-Fetch-Mode`` is sent by every current browser. Without it (curl, probes)
        a GET is taken as a navigation, as before.
        """
        mode = dict(scope["headers"]).get(b"sec-fetch-mode")
        if mode is not None:
            return mode == b"navigate"
        return scope["method"] == "GET"
