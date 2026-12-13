"""How the agent skills' scripts reach ``/mcp``: as the user, with the user's own sign-in.

    uv run python -m mtg_collector.skill_client login --url https://<your-site>/mcp

signs in once in a browser and keeps the tokens in ``~/.config/deckdumpster/mcp.json``
(mode 0600); the scripts call tools with them and refresh them as they expire. No address
is built in: the site is the one signed in to.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.auth.oauth2 import AuthorizationCodeResult
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)

from mtg_collector.mcp_auth import (
    SKILL_CALLBACK_PORT,
    SKILL_CLIENT_PATH,
    SKILL_REDIRECT_URI,
)

_LOGIN_HINT = (
    "uv run python -m mtg_collector.skill_client login --url https://<your-site>/mcp")
#: How long a person has to finish signing in before the login gives up.
SIGN_IN_DEADLINE_S = 300
#: A call to the site that takes longer than this has failed.
CALL_DEADLINE_S = 5


class LoginRequired(Exception):
    """There is no usable sign-in, and a script cannot open one."""


def config_path() -> Path:
    return Path.home() / ".config" / "deckdumpster" / "mcp.json"


class _Store(TokenStorage):
    """The sign-in on disk: the server's URL, the tokens and what refreshing them needs."""

    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}

    def save(self, **changes) -> None:
        self.data.update(changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Created private, not made private afterwards: it holds a refresh token.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f)

    async def get_tokens(self) -> OAuthToken | None:
        tokens = self.data.get("tokens")
        return None if tokens is None else OAuthToken.model_validate(tokens)

    async def set_tokens(self, tokens: OAuthToken) -> None:
        expires = None if tokens.expires_in is None else time.time() + tokens.expires_in
        self.save(tokens=tokens.model_dump(mode="json"), expires_at=expires)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        info = self.data.get("client_info")
        return None if info is None else OAuthClientInformationFull.model_validate(info)

    async def set_client_info(self, info: OAuthClientInformationFull) -> None:
        self.save(client_info=info.model_dump(mode="json"))


def _auth(store: _Store, redirect_handler, callback_handler) -> OAuthClientProvider:
    url = store.data["url"]
    parts = urllib.parse.urlsplit(url)
    provider = OAuthClientProvider(
        url,
        OAuthClientMetadata(
            client_name="DeckDumpster agent skills",
            redirect_uris=[SKILL_REDIRECT_URI],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",
        ),
        store,
        redirect_handler,
        callback_handler,
        client_metadata_url=f"{parts.scheme}://{parts.netloc}{SKILL_CLIENT_PATH}",
    )
    # The provider discovers these only on a 401, and needs them to refresh: without
    # them a script in a new process would refresh at the wrong server.
    context = provider.context
    if store.data.get("authorization_server"):
        context.oauth_metadata = OAuthMetadata.model_validate(store.data["authorization_server"])
        context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(
            store.data["resource"])
        context.auth_server_url = str(context.oauth_metadata.issuer)
        context.token_expiry_time = store.data.get("expires_at")
    return provider


def _http_client(auth: httpx2.Auth) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(auth=auth, timeout=httpx2.Timeout(CALL_DEADLINE_S))


async def _session_calls(provider, url: str, tool: str, argument_sets: list[dict]) -> list:
    async with (
        _http_client(provider) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        return [await session.call_tool(tool, arguments) for arguments in argument_sets]


def _run(function, *args):
    """``anyio.run``, with the reason a sign-in is needed said plainly."""
    try:
        return anyio.run(function, *args)
    except* LoginRequired as group:
        error = group
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        raise SystemExit(str(error)) from None


def call_each(tool: str, argument_sets: list[dict]) -> list[dict]:
    """Call ``tool`` once per argument set over one session; each call's result.

    A refusal ends the script with the server's words.
    """
    store = _Store(config_path())
    if "tokens" not in store.data:
        raise SystemExit(f"Not signed in. Run: {_LOGIN_HINT}")

    async def refuse(*_args):
        raise LoginRequired(f"The sign-in has expired. Run: {_LOGIN_HINT}")

    results = _run(_session_calls, _auth(store, refuse, refuse), store.data["url"],
                   tool, argument_sets)
    for result in results:
        if result.is_error:
            raise SystemExit(f"Refused: {result.content[0].text}")
    return [result.structured_content for result in results]


def call(tool: str, **arguments) -> dict:
    """Call one tool as the signed-in user and return its result."""
    return call_each(tool, [arguments])[0]


def search(q: str):
    """Every ``search_cards`` row for ``q``, page by page."""
    cursor = {}
    while True:
        page = call("search_cards", q=q, **cursor)
        yield from page["results"]
        if page["next_cursor"] is None:
            return
        cursor = {"cursor": page["next_cursor"]}


def _browser_callback():
    """Listen on the loopback redirect for the authorization server's answer."""
    answer = {}

    class Handler(BaseHTTPRequestHandler):
        timeout = CALL_DEADLINE_S  # a connection that sends nothing is dropped

        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if "code" in query or "error" in query:
                answer.update({key: values[0] for key, values in query.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this window.\n")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", SKILL_CALLBACK_PORT), Handler)
    server.timeout = 0.1  # handle_request returns, so the deadline can cancel the wait

    async def redirect(authorization_url: str) -> None:
        print(f"Open this address to sign in:\n\n  {authorization_url}\n", flush=True)
        webbrowser.open(authorization_url)

    async def callback() -> AuthorizationCodeResult:
        try:
            with anyio.fail_after(SIGN_IN_DEADLINE_S):
                while not answer:
                    await anyio.to_thread.run_sync(server.handle_request)
        except TimeoutError:
            raise LoginRequired(f"Nobody signed in. Run: {_LOGIN_HINT}") from None
        if "error" in answer:
            raise LoginRequired(f"Sign-in refused: {answer['error']}")
        return AuthorizationCodeResult(
            code=answer["code"], state=answer.get("state"), iss=answer.get("iss"))

    return server, redirect, callback


def login(url: str, redirect_handler=None, callback_handler=None) -> None:
    """Sign in to the MCP server at ``url`` afresh and keep the sign-in.

    The handlers stand in for the browser; without them the user's own is used.
    """
    store = _Store(config_path())
    store.data = {"url": url}
    server = None
    if redirect_handler is None:
        server, redirect_handler, callback_handler = _browser_callback()
    provider = _auth(store, redirect_handler, callback_handler)
    try:
        _run(_session_calls, provider, url, "collection_summary", [{}])
    finally:
        if server is not None:
            server.server_close()
    context = provider.context
    store.save(
        authorization_server=context.oauth_metadata.model_dump(mode="json"),
        resource=context.protected_resource_metadata.model_dump(mode="json"),
    )


def main(argv: list[str]) -> None:
    if len(argv) != 4 or argv[1:3] != ["login", "--url"]:
        raise SystemExit(f"Usage: {_LOGIN_HINT}")
    login(argv[3])
    print(f"Signed in. The sign-in is kept in {config_path()}.")


if __name__ == "__main__":
    main(sys.argv)
