"""An in-process OIDC provider (discovery, JWKS, token, userinfo) for sign-in tests.

Real HTTP on a loopback port, so the module's own discovery, JWKS and token-exchange
code is what runs. ``grant(...)`` registers the claims a code will exchange for;
``access_token(...)`` mints an API access token, ``userinfo[token]`` is what
``/userinfo`` answers for it, and ``rotate()`` publishes a new signing key.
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
        self.userinfo: dict[str, dict] = {}
        self.jwks_fetches = 0
        self.userinfo_fetches = 0
        self.userinfo_status = None  # set to make /userinfo fail with this status
        self.clock = time.time
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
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
                                "userinfo_endpoint": owner.issuer + "/userinfo"})
                elif self.path == "/userinfo":
                    owner.userinfo_fetches += 1
                    token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                    if owner.userinfo_status is not None:
                        self.send_error(owner.userinfo_status)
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
                code = form["code"][0]
                if code not in owner.codes:
                    self.send_error(400)
                    return
                claims = owner.codes.pop(code)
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
