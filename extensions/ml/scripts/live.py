"""Helpers for the live scripts (e2e_smoke, trap_tables, agent_eval): sign-in, MCP sessions and table writes.

Standard Keycloak sign-in by scripting its login form, as a person's browser would; tokens stay in memory.
"""

import base64
import hashlib
import html
import json
import re
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parent.parent


def read_env(path):
    values = {}
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                values[key.strip()] = value.strip()
    return values


def sign_in(issuer, client_id, redirect_uri, username, password):
    """Authorization code with PKCE by scripting Keycloak's login form; returns the access token."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with httpx.Client(timeout=30, follow_redirects=False) as browser:
        page = browser.get(f"{issuer}/protocol/openid-connect/auth", params={
            "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri, "scope": "openid profile",
            "state": secrets.token_urlsafe(16), "code_challenge": challenge, "code_challenge_method": "S256"})
        page.raise_for_status()
        form = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', page.text)
        assert form, "Keycloak login form not found"
        cookies = "; ".join(f"{c.name}={c.value}" for c in browser.cookies.jar)
        response = browser.post(html.unescape(form.group(1)), headers={"Cookie": cookies},
                                data={"username": username, "password": password})
        assert response.status_code == 302, f"Sign-in failed for {username}"
        code = parse_qs(urlsplit(response.headers["location"]).query)["code"][0]
        issued = browser.post(f"{issuer}/protocol/openid-connect/token", data={
            "grant_type": "authorization_code", "client_id": client_id, "code": code,
            "redirect_uri": redirect_uri, "code_verifier": verifier})
        issued.raise_for_status()
        return issued.json()["access_token"]


class Agent:
    """An MCP session as an AI agent holds it."""

    def __init__(self, url, token):
        self.url, self.token = url, token

    async def __aenter__(self):
        self.http = httpx.AsyncClient(headers={"Authorization": f"Bearer {self.token}"},
                                      timeout=httpx.Timeout(30, read=700))
        self.session = Client(streamable_http_client(self.url, http_client=self.http))
        await self.session.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.session.__aexit__(*exc)
        await self.http.aclose()

    async def call(self, tool, /, **arguments):
        result = await self.session.call_tool(tool, arguments)
        text = "".join(getattr(block, "text", "") for block in result.content)
        if result.is_error:
            raise RuntimeError(f"{tool}: {text}")
        return json.loads(text)

    async def refused(self, tool, code, /, **arguments):
        try:
            await self.call(tool, **arguments)
        except RuntimeError as exc:
            assert f"[{code}]" in str(exc), exc
            return
        raise AssertionError(f"{tool} should have been refused with {code}")


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"  ok  {message}")


def write_table(catalog_uri, token, database, namespace, name, table):
    from pyiceberg.catalog import load_catalog

    catalog = load_catalog(f"smoke-{database}", type="rest", uri=catalog_uri, warehouse=database, token=token,
                           **{"header.X-Iceberg-Access-Delegation": "vended-credentials"})
    catalog.create_namespace_if_not_exists((namespace,))
    created = catalog.create_table((namespace, name), schema=table.schema)
    created.append(table)
    return catalog




def settings(env=None):
    """Where the platform and the extension are, from .env.bridge, the platform's .env and the environment."""
    import os

    env = {**read_env(ROOT / ".env.bridge"), **os.environ, **(env or {})}
    platform = read_env(env.get("PLATFORM_ENV", ROOT.parent.parent / ".env"))
    return {"issuer": env["OIDC_ISSUER"], "origin": env.get("EXTENSION_ORIGIN", "http://localhost:3015"),
            "users": env.get("USER_ORIGIN", platform.get("USER_ORIGIN", "http://localhost:3002")),
            "catalog": env.get("CATALOG_URI", "http://localhost:8181/api/catalog"),
            "redirect": f"http://localhost:{env.get('MCP_CALLBACK_PORT', '3010')}/callback",
            "accounts": {role: (env.get(f"E2E_{role.upper()}_USER", f"demo-{role}"),
                                env.get(f"E2E_{role.upper()}_PASSWORD") or
                                platform.get(f"DEMO_{role.upper()}_PASSWORD"))
                         for role in ("admin", "writer", "reader")}}


def tokens(config, roles=("admin", "writer", "reader"), portal=True):
    found = {}
    for role in roles:
        user, password = config["accounts"][role]
        found[role] = sign_in(config["issuer"], "ext-ml-mcp", config["redirect"], user, password)
    if portal:
        user, password = config["accounts"]["admin"]
        found["portal"] = sign_in(config["issuer"], "iceberg-mcp", config["redirect"], user, password)
    return found
