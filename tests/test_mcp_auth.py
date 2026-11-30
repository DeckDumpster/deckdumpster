"""/mcp and /api accept a Pocket ID access token as an OAuth resource server (sp-3psmg7).

In-process: the real front door, a real loopback provider. Every refusal has its
control arm -- the same request with a good token succeeds -- so a test cannot
pass because nothing was there to admit.
"""

import logging
import os
import subprocess

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from mtg_collector import oidc
from mtg_collector.asgi_app import PUBLIC_ROUTES, create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli.page_routes import PAGE_ROUTES
from mtg_collector.db import registry
from mtg_collector.tenancy import MultiTenantResolver, current_tenant
from tests.fake_oidc import FakeProvider
from tests.subprocess_run import DEFAULT_TIMEOUT
from tests.test_access_identity import _verifier
from tests.test_isolation_gate import REPO_ROOT, STATIC, _declared_routes
from tests.test_oidc_signin import BOT, GROUP, Clock, env_for

RESOURCE = "https://magic.test/mcp"
METADATA_URL = "https://magic.test/.well-known/oauth-protected-resource/mcp"
METADATA_PATHS = ("/.well-known/oauth-protected-resource/mcp",
                  "/.well-known/oauth-protected-resource")
ALICE = "me@example.org"
BOBBY = "b@x.org"


@pytest.fixture
def provider():
    with FakeProvider() as p:
        yield p


def _app(tmp_path, provider, *, multi, **env):
    env = env_for(provider, **{"MTGC_MCP_RESOURCE": RESOURCE, **env})
    clock = Clock()
    provider.clock = clock
    handler = oidc.Oidc(oidc.load_config(env), clock=clock)
    resolver = MultiTenantResolver(_verifier(), oidc=handler) if multi else None
    app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                     resolver=resolver, multi=multi, oidc=handler)
    client = TestClient(app, base_url="https://magic.test", follow_redirects=False)
    return client, clock, resolver


@pytest.fixture
def world(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    reg = registry.open_registry()
    ids = {}
    for handle, email in (("alice", ALICE), ("bobby", BOBBY)):
        ids[handle] = registry.create_tenant(reg, handle)
        registry.add_identity(reg, handle, email)
    reg.close()
    bound = []
    real = MultiTenantResolver.resolve

    def spy(self, scope):
        tenant = real(self, scope)
        bound.append(tenant.value)
        return tenant

    monkeypatch.setattr(MultiTenantResolver, "resolve", spy)
    client, clock, _ = _app(tmp_path, provider, multi=True)
    return type("World", (), {"client": client, "clock": clock, "ids": ids,
                              "bound": bound, "provider": provider})


def token(provider, **claims):
    """A good access token for alice, as altered by ``claims``."""
    return provider.access_token(**{"aud": RESOURCE, "email": ALICE, "groups": [GROUP],
                                    "client_id": "claude", **claims})


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


def assert_admitted_as(w, t, tenant):
    """The token reaches /mcp (a GET there is the endpoint's own 405) and /api, bound to ``tenant``."""
    w.bound.clear()
    mcp = w.client.get("/mcp", headers=bearer(t))
    assert mcp.status_code == 405, mcp.text
    assert mcp.headers["cache-control"] == "no-store"
    api = w.client.get("/api/decks", headers=bearer(t))
    assert api.status_code == 200, api.text
    assert w.bound == [w.ids[tenant]] * 2


def assert_refused(w, t, status, error):
    w.bound.clear()
    for path in ("/mcp", "/api/decks"):
        r = w.client.get(path, headers=bearer(t))
        assert r.status_code == status, f"{path}: {r.status_code} {r.text}"
        assert r.headers["www-authenticate"] == (
            f'Bearer error="{error}", resource_metadata="{METADATA_URL}"'), path
        assert r.headers["cache-control"] == "no-store", path
        assert "location" not in r.headers, path
    assert w.bound == []


# --- metadata and the challenge ------------------------------------------------

@pytest.mark.parametrize("path", METADATA_PATHS)
def test_metadata_names_the_resource_and_pocket_id(world, path):
    r = world.client.get(path)
    assert r.status_code == 200
    assert r.json() == {"resource": RESOURCE,
                        "authorization_servers": [world.provider.issuer]}
    assert r.headers["cache-control"] == "no-store"
    assert path in PUBLIC_ROUTES


@pytest.mark.parametrize("path", ["/mcp", "/mcp/sse"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_tokenless_mcp_request_is_challenged_not_redirected(world, path, method):
    r = world.client.request(method, path, headers={"Sec-Fetch-Mode": "navigate"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == f'Bearer resource_metadata="{METADATA_URL}"'
    assert r.json() == {"error": "missing_token"}
    assert r.headers["cache-control"] == "no-store"


def test_a_session_cookie_does_not_open_mcp(world):
    from tests.test_oidc_signin import sign_in

    sign_in(world.client, world.provider, [GROUP])
    assert world.client.get("/api/decks").status_code == 200  # control: the session is good
    r = world.client.get("/mcp")
    assert r.status_code == 401 and "www-authenticate" in r.headers


def test_an_access_jwt_does_not_open_mcp(world):
    from mtg_collector import access
    from tests.test_access_identity import _token

    headers = {access.HEADER: _token(BOBBY)}
    assert world.client.get("/api/decks", headers=headers).status_code == 200  # control
    assert world.client.get("/mcp", headers=headers).status_code == 401


def test_a_non_bearer_scheme_is_malformed_on_mcp_and_ignored_on_api(world):
    basic = {"Authorization": "Basic YTpi"}
    r = world.client.get("/mcp", headers=basic)
    assert r.status_code == 401 and r.json() == {"error": "malformed"}
    assert world.client.get("/api/decks", headers=basic).status_code == 303


def test_only_the_resource_path_and_below_it_is_judged_by_the_bearer(world):
    assert world.client.get("/mcpx").status_code == 303


def test_api_without_an_authorization_header_answers_as_before(world):
    assert world.client.get("/api/decks").status_code == 303
    fetched = world.client.get("/api/decks", headers={"Sec-Fetch-Mode": "cors"})
    assert fetched.status_code == 401
    assert fetched.json() == {"error": "sign-in required"}


# --- token validation ------------------------------------------------------------

def _forged(p):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = jwt.decode(token(p), options={"verify_signature": False})
    return jwt.encode(claims, other, algorithm="RS256", headers={"kid": p.kid})


def _resigned(p, algorithm, key, **headers):
    claims = jwt.decode(token(p), options={"verify_signature": False})
    return jwt.encode(claims, key, algorithm=algorithm, headers=headers)


BAD_TOKENS = {
    "forged_signature": _forged,
    "wrong_issuer": lambda p: token(p, iss="https://evil.example"),
    "wrong_audience": lambda p: token(p, aud="https://magic.test/api"),
    "id_token_audience": lambda p: token(p, aud="deckdumpster"),
    "expired": lambda p: token(p, exp=int(p.clock()) - oidc.CLOCK_SKEW_S),
    "not_yet_valid": lambda p: token(p, nbf=int(p.clock()) + oidc.CLOCK_SKEW_S + 5),
    "no_expiry": lambda p: token(p, exp=None),
    "no_audience": lambda p: token(p, aud=None),
    "no_issuer": lambda p: token(p, iss=None),
    "no_subject": lambda p: token(p, sub=None),
    "rs384": lambda p: _resigned(p, "RS384", p.key, kid=p.kid),
    "hs256": lambda p: _resigned(p, "HS256", "k" * 64, kid=p.kid),
    "no_kid": lambda p: _resigned(p, "RS256", p.key),
    "not_a_jwt": lambda p: "opaque-token",
    "groups_not_a_list": lambda p: token(p, groups=f"not-{GROUP}"),
}


@pytest.mark.parametrize("name", BAD_TOKENS)
def test_a_bad_token_is_401_invalid_token_and_binds_no_tenant(world, name):
    assert_refused(world, BAD_TOKENS[name](world.provider), 401, "invalid_token")
    assert_admitted_as(world, token(world.provider), "alice")  # control arm


def test_expiry_and_not_before_allow_the_clock_skew(world):
    now = int(world.clock())
    assert_admitted_as(world, token(world.provider, exp=now - oidc.CLOCK_SKEW_S + 5,
                                    nbf=now + oidc.CLOCK_SKEW_S - 5), "alice")


def test_a_rotated_key_is_fetched_once_and_accepted(world):
    p = world.provider
    assert_admitted_as(world, token(p), "alice")
    before = p.jwks_fetches
    p.rotate()
    world.clock.now += oidc.JWKS_REFETCH_MIN_S
    fresh = token(p)
    assert_admitted_as(world, fresh, "alice")
    assert p.jwks_fetches == before + 1


# --- groups and the registry -------------------------------------------------------

def test_a_token_outside_the_group_is_insufficient_scope(world):
    assert_refused(world, token(world.provider, groups=["someone-else"]), 403,
                   "insufficient_scope")
    assert_admitted_as(world, token(world.provider), "alice")


def test_without_groups_the_registry_decides(world):
    assert_admitted_as(world, token(world.provider, groups=None), "alice")
    stranger = token(world.provider, groups=None, email="nobody@x.org")
    world.bound.clear()
    for path in ("/mcp", "/api/decks"):
        assert world.client.get(path, headers=bearer(stranger)).status_code == 403, path
    assert world.client.get("/mcp", headers=bearer(stranger)).headers["cache-control"] == "no-store"
    assert world.bound == []


def test_the_email_claim_is_matched_whatever_its_case(world):
    assert_admitted_as(world, token(world.provider, email=ALICE.upper()), "alice")


# --- userinfo ------------------------------------------------------------------

def test_a_token_with_no_email_is_resolved_through_userinfo_once(world):
    p = world.provider
    t = token(p, email=None, groups=None)
    p.userinfo[t] = {"sub": "u1", "email": "Me@Example.org"}
    assert_admitted_as(world, t, "alice")
    assert p.userinfo_fetches == 1


@pytest.mark.parametrize("answer", [
    {"sub": "someone-else", "email": ALICE},
    {"email": ALICE},
    {"sub": "u1"},
    None,  # userinfo itself refuses the token
])
def test_an_untrustworthy_userinfo_answer_is_refused(world, answer):
    p = world.provider
    t = token(p, email=None, jti="bad")
    if answer is not None:
        p.userinfo[t] = answer
    assert_refused(world, t, 403, "insufficient_scope")
    good = token(p, email=None, jti="good")  # control arm
    p.userinfo[good] = {"sub": "u1", "email": ALICE}
    assert_admitted_as(world, good, "alice")


def test_userinfo_groups_lacking_the_group_are_refused(world):
    p = world.provider
    t = token(p, email=None, groups=None)
    p.userinfo[t] = {"sub": "u1", "email": ALICE, "groups": ["someone-else"]}
    assert_refused(world, t, 403, "insufficient_scope")
    good = token(p, email=None, groups=None, jti="good")  # control arm
    p.userinfo[good] = {"sub": "u1", "email": ALICE, "groups": [GROUP]}
    assert_admitted_as(world, good, "alice")


def test_a_failing_userinfo_is_an_error_not_a_refusal_and_is_not_cached(world):
    p = world.provider
    t = token(p, email=None)
    p.userinfo[t] = {"sub": "u1", "email": ALICE}
    p.userinfo_status = 500
    with pytest.raises(requests.HTTPError):
        world.client.get("/api/decks", headers=bearer(t))
    assert world.bound == []
    p.userinfo_status = None
    assert_admitted_as(world, t, "alice")


def test_the_userinfo_cache_does_not_outlive_the_token(world):
    p = world.provider
    t = token(p, email=None)
    p.userinfo[t] = {"sub": "u1", "email": ALICE}
    assert_admitted_as(world, t, "alice")
    world.clock.now += 301 + oidc.CLOCK_SKEW_S
    assert_refused(world, t, 401, "invalid_token")


def test_the_userinfo_cache_is_bounded(world, monkeypatch):
    from mtg_collector import mcp_auth

    monkeypatch.setattr(mcp_auth, "USERINFO_CACHE_MAX", 2)
    p = world.provider
    tokens = [token(p, email=None, jti=str(i)) for i in range(3)]
    for t in tokens:
        p.userinfo[t] = {"sub": "u1", "email": ALICE}
        assert world.client.get("/api/decks", headers=bearer(t)).status_code == 200
    assert p.userinfo_fetches == 3
    world.client.get("/api/decks", headers=bearer(tokens[2]))
    assert p.userinfo_fetches == 3  # control: the newest is held
    world.client.get("/api/decks", headers=bearer(tokens[0]))
    assert p.userinfo_fetches == 4  # the oldest was evicted


# --- single-tenant mode --------------------------------------------------------

def test_single_tenant_mode_admits_nobody_without_a_stated_group(tmp_path, monkeypatch,
                                                                 provider):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    client, _, _ = _app(tmp_path, provider, multi=False)
    r = client.get("/mcp", headers=bearer(token(provider, groups=None)))
    assert r.status_code == 403
    assert r.json() == {"error": "no_group"}
    assert r.headers["www-authenticate"].startswith('Bearer error="insufficient_scope"')
    via_userinfo = token(provider, groups=None, email=None)
    provider.userinfo[via_userinfo] = {"sub": "u1", "email": ALICE}
    assert client.get("/mcp", headers=bearer(via_userinfo)).status_code == 403
    # control arms: a group stated by the token, or by userinfo
    ok = client.get("/mcp", headers=bearer(token(provider)))
    assert ok.status_code == 405 and ok.headers["cache-control"] == "no-store"
    stated = token(provider, groups=None, email=None, jti="2")
    provider.userinfo[stated] = {"sub": "u1", "email": ALICE, "groups": [GROUP]}
    assert client.get("/mcp", headers=bearer(stated)).status_code == 405


# --- the log -------------------------------------------------------------------

def test_the_log_names_the_reason_and_client_but_never_the_token_or_identity(world, caplog):
    good = token(world.provider, sub="subject-123")
    bad = token(world.provider, sub="subject-123", groups=["x"])
    with caplog.at_level(logging.INFO, logger="mtg_collector.mcp_auth"):
        world.client.get("/api/decks", headers=bearer(good))
        world.client.get("/api/decks", headers=bearer(bad))
    assert "mcp-auth: client=claude accepted" in caplog.text
    assert "mcp-auth: refused reason=not_in_group" in caplog.text
    for secret in (good, bad, ALICE, "subject-123"):
        assert secret not in caplog.text


def test_a_token_no_tenant_claims_is_logged_refused_never_accepted(world, caplog):
    stranger = token(world.provider, email="nobody@x.org")
    with caplog.at_level(logging.INFO, logger="mtg_collector.mcp_auth"):
        assert world.client.get("/api/decks", headers=bearer(stranger)).status_code == 403
    assert "mcp-auth: refused reason=no_tenant" in caplog.text
    assert "accepted" not in caplog.text and "nobody@x.org" not in caplog.text


# --- tenants -------------------------------------------------------------------

def test_a_bearer_is_bound_to_its_owners_tenant_exactly(world):
    p = world.provider
    alice = bearer(token(p))
    bobby = bearer(token(p, sub="u2", email=BOBBY))
    made = world.client.post("/api/decks", json={"name": "alices-deck"}, headers=alice)
    assert made.status_code == 201, made.text
    deck = made.json()["id"]
    assert "alices-deck" not in world.client.get("/api/decks", headers=bobby).text
    assert world.client.get(f"/api/decks/{deck}", headers=bobby).status_code == 404
    mine = world.client.get(f"/api/decks/{deck}", headers=alice)  # control arm
    assert mine.status_code == 200 and mine.json()["name"] == "alices-deck"


# --- what a bearer does not reach ------------------------------------------------

@pytest.mark.parametrize("path", ["/collection", "/sets"])
@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Mode": "cors"}])
def test_a_bearer_opens_no_page(world, path, headers):
    assert path in {r.path for r in PAGE_ROUTES}
    world.bound.clear()
    without = world.client.get(path, headers=headers)
    with_it = world.client.get(path, headers={**headers, **bearer(token(world.provider))})
    assert with_it.status_code == without.status_code == (401 if headers else 303)
    assert world.bound == []


def test_the_automation_token_reaches_api_and_stays_tenantless(world, monkeypatch):
    monkeypatch.setattr(cps.CrackPackHandler, "_api_sets",
                        lambda self: self._send_json({"t": current_tenant().value}))
    r = world.client.get("/api/sets", headers=bearer(BOT))
    # past the sign-in layer, and refused by the tenant layer, which binds it to nobody
    assert r.status_code == 401
    assert r.json() == {"error": "no Access token or sign-in session"}
    assert "www-authenticate" not in r.headers
    assert world.bound == []
    ok = world.client.get("/api/sets", headers=bearer(token(world.provider)))  # control
    assert ok.json() == {"t": world.ids["alice"]}


def test_the_automation_token_reaches_api_sets_in_single_tenant_mode(tmp_path, monkeypatch,
                                                                     provider):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    monkeypatch.setattr(cps.CrackPackHandler, "_api_sets",
                        lambda self: self._send_json({"ok": True}))
    client, _, _ = _app(tmp_path, provider, multi=False)
    assert client.get("/api/sets", headers=bearer(BOT)).status_code == 200


def test_a_machine_token_on_api_is_still_401(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    client, _, _ = _app(tmp_path, provider, multi=False,
                        MTGC_MACHINE_CLIENTS="magic-cdn-check")
    t = provider.access_token(aud="magic-cdn-check", client_id="magic-cdn-check")
    r = client.get("/api/decks", headers=bearer(t))
    assert r.status_code == 401
    assert r.json() == {"error": "a machine token reaches /health and nothing else"}
    assert client.get("/mcp", headers=bearer(token(provider))).status_code == 405  # control


# --- the ratchet, with the resource server on ------------------------------------

def test_no_declared_route_answers_2xx_without_a_credential(world):
    routes = _declared_routes()
    assert len(routes) > 90  # positive control: the extraction found the surface
    for method in ("GET", "POST", "PUT", "DELETE"):
        for route in [*routes, "/mcp"]:
            if route in PUBLIC_ROUTES:
                continue
            r = world.client.request(method, route)
            assert not 200 <= r.status_code < 300, f"{method} {route} -> {r.status_code}"


def test_a_valid_mcp_bearer_is_refused_on_every_page_route(world):
    assert len(_declared_routes()) > 90
    headers = bearer(token(world.provider))
    assert world.client.get("/api/decks", headers=headers).status_code == 200  # control
    world.bound.clear()
    for method in ("GET", "POST", "PUT", "DELETE"):
        for route in PAGE_ROUTES:
            r = world.client.request(method, route.path, headers=headers)
            assert r.status_code in (303, 401), f"{method} {route.path} -> {r.status_code}"
    assert world.bound == []


# --- configuration ---------------------------------------------------------------

@pytest.mark.parametrize("unset", [{}, {"MTGC_MCP_RESOURCE": "  "}])
def test_unset_or_blank_leaves_the_resource_server_off(tmp_path, monkeypatch, provider, unset):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    env = env_for(provider, **unset)
    assert oidc.load_config(env).mcp_resource is None
    app = create_app(None, STATIC, str(tmp_path / "c.sqlite"),
                     oidc=oidc.Oidc(oidc.load_config(env)))
    client = TestClient(app, base_url="https://magic.test", follow_redirects=False)
    for path in ("/mcp", *METADATA_PATHS):
        r = client.get(path, headers=bearer(token(provider)))
        assert r.status_code == 303 and r.headers["location"].startswith("/auth/login"), path
    assert client.post("/api/decks", headers=bearer(token(provider))).json() == {
        "error": "sign-in required"}


@pytest.mark.parametrize("path", METADATA_PATHS)
def test_multi_mode_with_it_off_still_demands_an_identity_for_the_metadata_paths(
        tmp_path, monkeypatch, provider, path):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    registry.open_registry().close()
    app = create_app(None, STATIC, str(tmp_path / "c.sqlite"),
                     resolver=MultiTenantResolver(_verifier()), multi=True)
    assert TestClient(app).get(path).status_code == 401


@pytest.mark.parametrize("bad", ["/mcp", "magic.test/mcp", "ftp://magic.test/mcp",
                                 "https://magic.test", "https://magic.test/",
                                 "https:///mcp"])
def test_a_malformed_resource_is_fatal_and_named(provider, bad):
    with pytest.raises(oidc.OidcConfigError, match="MTGC_MCP_RESOURCE"):
        oidc.load_config(env_for(provider, MTGC_MCP_RESOURCE=bad))


def test_oidc_env_script_names_this_hosts_mcp_resource(tmp_path):
    # Spawns bash: the unit under test is a shell script, so there is no in-process
    # entry point. aws is a stub on PATH and HOME is the tmp dir.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(
        "#!/bin/sh\n"
        "echo '{\"MTGC_OIDC_CLIENT_ID\":\"i\",\"MTGC_OIDC_CLIENT_SECRET\":\"s\","
        "\"MTGC_CDN_CHECK_CLIENT_ID\":\"c\",\"MTGC_CDN_CHECK_CLIENT_SECRET\":\"d\"}'\n")
    aws.chmod(0o755)
    subprocess.run(
        ["bash", str(REPO_ROOT / "deploy" / "oidc-env.sh"), "prod", "magic.example"],
        check=True, capture_output=True, timeout=DEFAULT_TIMEOUT,
        env={**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}"})
    written = (tmp_path / ".config" / "mtgc" / "prod" / "oidc.env").read_text()
    assert "MTGC_MCP_RESOURCE=https://magic.example/mcp\n" in written
