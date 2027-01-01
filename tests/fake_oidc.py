"""An in-process OIDC provider (discovery, JWKS, token, userinfo) for sign-in tests.

Real HTTP on a loopback port, so the module's own discovery, JWKS and token-exchange
code is what runs. ``grant(...)`` registers the claims a code will exchange for;
``access_token(...)`` mints an API access token and ``rotate()`` publishes a new
signing key. ``/userinfo`` behaves as Pocket ID's: a token audienced to anything but
the client itself, such as an API resource, is refused with 403 ``access_denied``;
for the rest, ``userinfo[token]`` is the answer. ``/authorize`` signs a browser in as
``person``, when a test names one.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

KID = "fake-key-1"
CLIENT_ID = "deckdumpster"


class FakeProvider:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = KID
        self.codes: dict[str, dict] = {}
        self.person: dict | None = None
        self.userinfo: dict[str, dict] = {}
        self.refresh: dict[str, dict] = {}
        self.refreshes = 0
        self.jwks_fetches = 0
        self.userinfo_fetches = 0
        self.clock = time.time
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, body, status=200):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    self._json({"issuer": owner.issuer,
                                "authorization_endpoint": owner.issuer + "/authorize",
                                "token_endpoint": owner.issuer + "/token",
                                "jwks_uri": owner.issuer + "/jwks",
                                "userinfo_endpoint": owner.issuer + "/userinfo",
                                "client_id_metadata_document_supported": True,
                                "code_challenge_methods_supported": ["S256"]})
                elif self.path.startswith("/authorize?") and owner.person is not None:
                    asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
                    owner.grant("browser", nonce=asked["nonce"], **owner.person)
                    back = urllib.parse.urlencode({"code": "browser", "state": asked["state"]})
                    self.send_response(303)
                    self.send_header("Location", f"{asked['redirect_uri']}?{back}")
                    self.end_headers()
                elif self.path == "/userinfo":
                    owner.userinfo_fetches += 1
                    token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                    aud = jwt.decode(token, options={"verify_signature": False}).get("aud")
                    if aud != CLIENT_ID:
                        self._json({"error": "access_denied",
                                    "error_description": "The access token is not audienced "
                                    "to this server and cannot be used to access user "
                                    "information."}, status=403)
                    elif token in owner.userinfo:
                        self._json(owner.userinfo[token])
                    else:
                        self.send_error(401)
                elif self.path == "/jwks":
                    owner.jwks_fetches += 1
                    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.server_key()))
                    jwk.update(kid=owner.kid, alg="RS256", use="sig")
                    self._json({"keys": [jwk]})
                else:
                    self.send_error(404)

            def server_key(self):
                return owner.key.public_key()

            def do_POST(self):
                size = int(self.headers["Content-Length"])
                form = urllib.parse.parse_qs(self.rfile.read(size).decode())
                if form.get("grant_type") == ["refresh_token"]:
                    claims = owner.refresh.pop(form["refresh_token"][0], None)
                    if claims is None:
                        self._json({"error": "invalid_grant"}, status=400)
                    else:
                        self._json(owner.token_grant(form["resource"][0], claims))
                    return
                code = form["code"][0]
                if code not in owner.codes:
                    self.send_error(400)
                    return
                claims = owner.codes.pop(code)
                if "resource" in form:
                    self._json(owner.token_grant(form["resource"][0], claims))
                    return
                now = int(owner.clock())
                body = {"iss": owner.issuer, "aud": form["client_id"][0],
                        "iat": now, "exp": now + 300, **claims}
                token = jwt.encode(body, owner.key, algorithm="RS256", headers={"kid": owner.kid})
                self._json({"id_token": token, "access_token": "unused"})

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def grant(self, code: str, **claims) -> None:
        self.codes[code] = claims

    def access_token(self, **claims) -> str:
        """An RS256 access token under the current key. A claim given as None is left out."""
        now = int(self.clock())
        body = {"iss": self.issuer, "sub": "u1", "iat": now, "exp": now + 300, **claims}
        return jwt.encode({k: v for k, v in body.items() if v is not None}, self.key,
                          algorithm="RS256", headers={"kid": self.kid})

    def token_grant(self, resource: str, claims: dict) -> dict:
        """A token response for an API resource, with a single-use refresh token."""
        self.refreshes += 1
        refresh = f"refresh-{self.refreshes}"
        self.refresh[refresh] = claims
        return {"access_token": self.access_token(aud=resource, **claims),
                "token_type": "Bearer", "expires_in": 300, "refresh_token": refresh}

    def rotate(self) -> None:
        """Replace the signing key and publish it under a new kid."""
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = f"{self.kid}-next"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._httpd.shutdown()
        self._httpd.server_close()
