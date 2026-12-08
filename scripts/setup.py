"""Generate configuration for a new local Keycloak installation."""

import argparse
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


# One public client per MCP server, named after the server as agents register it: iceberg-<server>-mcp.
USER_MCP_CLIENT_ID = "iceberg-user-mcp"
ADMIN_MCP_CLIENT_ID = "iceberg-admin-mcp"
CLI_CLIENT_ID = "iceberg-cli"
# The portals' browser clients, and the client role that makes a platform administrator.
ADMIN_CLIENT_ID = "iceberg-admin"
USERS_CLIENT_ID = "iceberg-users"
PLATFORM_ADMIN_ROLE = "platform-admin"
DEFAULT_ROLES = "default-roles-iceberg"
# Extension tokens carry this audience, never Polaris's: the bridge accepts them, Polaris does not.
BRIDGE_AUDIENCE = "iceberg-bridge"
BRIDGE_URL = "http://bridge:3005"
PLATFORM_NETWORK = "iceberg-platform_default"
INTERNAL_ISSUER = "http://keycloak:8080/realms/iceberg"
EXTENSION_ID = re.compile(r"^[a-z][a-z0-9]{1,23}$")
# An extension's MCP client is iceberg-<id>-mcp, so these ids belong to the portals.
RESERVED_IDS = ("user", "admin")


def extension_client_id(extension):
    """The confidential client an extension signs in with and calls the Bridge as."""
    return f"ext-{extension}"


def extension_mcp_client_id(extension):
    """The public client agents use for an extension's MCP server."""
    return f"iceberg-{extension}-mcp"

# Sign-in is reachable from the internet once quick-share runs: lock an account for a minute after
# 10 failed passwords, doubling up to 15 minutes. People choose their own passwords; no policy applies.
REALM_SECURITY = {
    "bruteForceProtected": True, "permanentLockout": False, "failureFactor": 10,
    "waitIncrementSeconds": 60, "maxFailureWaitSeconds": 900, "maxDeltaTimeSeconds": 43200,
    "quickLoginCheckMilliSeconds": 1000, "minimumQuickLoginWaitSeconds": 60,
}


def realm_sessions(env):
    """How long a sign-in with a refresh token keeps working: extensions, MCP agents and tools on your computer.

    Like Snowflake's OAUTH_REFRESH_TOKEN_VALIDITY: access tokens stay short (15 minutes) and the refresh
    token ends a fixed number of days after sign-in (OFFLINE_SESSION_DAYS, 1-90, default 90), or after
    30 days without use. Signing out, disabling the user or removing the link in Keycloak ends it at once.
    """
    days = int(env.get("OFFLINE_SESSION_DAYS") or 90)
    if not 1 <= days <= 90:
        raise ValueError("OFFLINE_SESSION_DAYS must be between 1 and 90")
    return {
        "offlineSessionIdleTimeout": min(days, 30) * 86400,
        "offlineSessionMaxLifespanEnabled": True,
        "offlineSessionMaxLifespan": days * 86400,
    }


def mapper(name, kind, config):
    return {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "config": config}


def principal_mappers():
    """The platform user a token belongs to, from the Keycloak account link."""
    return [mapper(attribute, "oidc-usermodel-attribute-mapper", {
        "user.attribute": attribute, "claim.name": "polaris." + claim,
        "jsonType.label": kind, "access.token.claim": "true", "id.token.claim": "false",
    }) for attribute, claim, kind in [("polaris_id", "principal_id", "long"),
                                      ("polaris_name", "principal_name", "String")]]


def bridge_mappers():
    """Access-token claims for extension clients: the bridge audience and the user link, not Polaris's audience."""
    return [mapper("bridge-audience", "oidc-audience-mapper", {
        "included.custom.audience": BRIDGE_AUDIENCE, "access.token.claim": "true", "id.token.claim": "false",
    }), *principal_mappers()]


def polaris_mappers():
    """Access-token claims that let Polaris accept a Keycloak user token."""
    mappers = [mapper("polaris-audience", "oidc-audience-mapper", {
        "included.custom.audience": "polaris", "access.token.claim": "true", "id.token.claim": "false",
    }), *principal_mappers()]
    mappers.append(mapper("polaris-roles", "oidc-hardcoded-claim-mapper", {
        "claim.name": "polaris.roles", "claim.value": '["PRINCIPAL_ROLE:ALL"]',
        "jsonType.label": "JSON", "access.token.claim": "true", "id.token.claim": "false",
    }))
    return mappers


def remote_redirect_uris(value):
    """The exact https callbacks of hosted MCP clients, such as https://claude.ai/api/mcp/auth_callback.

    Comma-separated in MCP_REDIRECT_URIS. Wildcards are refused: a hosted client's callback is
    fixed, and a pattern would let any page on that host receive a sign-in code.
    """
    uris = [uri.strip() for uri in (value or "").split(",") if uri.strip()]
    for uri in uris:
        parts = urlsplit(uri)
        if parts.scheme != "https" or not parts.hostname or "*" in uri or parts.query or parts.fragment:
            raise ValueError(f"MCP_REDIRECT_URIS: {uri!r} is not an exact https callback URL")
    return uris


def mcp_client(client_id, name, redirect_uris=""):
    """Public client of one MCP server for agents such as Codex, GitHub Copilot and Claude Code: PKCE, loopback redirects.

    Agents choose their own callback: Claude Code and others a random port, VS Code
    127.0.0.1:33418 or a random port, each on its own path. Keycloak retries an unmatched
    http loopback redirect without its port, so the two wildcard entries accept any local
    port and path (RFC 8252 section 7.3) and never a remote host. Hosted clients such as
    Claude on the web and mobile return to their own server; `redirect_uris` (MCP_REDIRECT_URIS)
    adds those exact callbacks. The bootstrap service reuses this definition to upgrade existing realms.
    """
    return {
        "clientId": client_id, "name": name, "enabled": True, "protocol": "openid-connect",
        "publicClient": True, "standardFlowEnabled": True, "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False, "serviceAccountsEnabled": False,
        "redirectUris": ["http://localhost/*", "http://127.0.0.1/*", *remote_redirect_uris(redirect_uris)],
        "webOrigins": [],
        "attributes": {"pkce.code.challenge.method": "S256"},
        "defaultClientScopes": ["basic", "profile", "roles"],
        # MCP clients request offline_access for a refresh token that outlives the browser SSO session.
        "optionalClientScopes": ["offline_access"], "protocolMappers": polaris_mappers(),
    }


def core_mcp_clients(redirect_uris=""):
    """The MCP clients of the user portal and the administration portal; each portal accepts only its own."""
    return [mcp_client(USER_MCP_CLIENT_ID, "MCP: user portal", redirect_uris),
            mcp_client(ADMIN_MCP_CLIENT_ID, "MCP: administration portal", redirect_uris)]


def cli_client():
    """Public client for tools on the user's own machine: device login, no redirect.

    DuckDB and DBeaver hold a static bearer token, so this client alone issues
    tokens for one hour instead of the realm's 15 minutes. The bootstrap service
    reuses this definition to upgrade existing realms.
    """
    return {
        "clientId": CLI_CLIENT_ID, "name": "Tools on your computer", "enabled": True,
        "protocol": "openid-connect", "publicClient": True, "standardFlowEnabled": False,
        "implicitFlowEnabled": False, "directAccessGrantsEnabled": False, "serviceAccountsEnabled": False,
        "redirectUris": [], "webOrigins": [],
        "attributes": {"oauth2.device.authorization.grant.enabled": "true", "access.token.lifespan": "3600"},
        "defaultClientScopes": ["basic", "profile", "roles"],
        # A refresh token that outlives the browser SSO session, like MCP clients.
        "optionalClientScopes": ["offline_access"], "protocolMappers": polaris_mappers(),
    }


def extension_client(extension, origin, secret):
    """Confidential client of an extension: user sign-in to its UI and its own service account.

    The bootstrap service creates it from PLATFORM_EXTENSIONS; the realm import never contains it.
    """
    return {
        "clientId": extension_client_id(extension), "name": f"Extension: {extension}", "enabled": True,
        "protocol": "openid-connect", "publicClient": False, "secret": secret,
        "standardFlowEnabled": True, "implicitFlowEnabled": False, "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
        "redirectUris": [origin + "/auth/callback"], "webOrigins": [origin],
        "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": origin + "/"},
        # The extension's own sign-in asks for offline_access, so work continues past the browser SSO session.
        "defaultClientScopes": ["basic", "profile", "roles"], "optionalClientScopes": ["offline_access"],
        "protocolMappers": bridge_mappers(),
    }


def extension_mcp_client(extension, redirect_uris=""):
    """Public PKCE client through which AI agents use an extension's MCP server, like `mcp_client`."""
    return {
        **mcp_client(extension_mcp_client_id(extension), f"Extension MCP: {extension}", redirect_uris),
        "protocolMappers": bridge_mappers(),
    }


def parse_pairs(value):
    pairs = {}
    for item in filter(None, (part.strip() for part in (value or "").split(","))):
        key, _, rest = item.partition("=")
        pairs[key.strip()] = rest.strip()
    return pairs


def format_pairs(pairs):
    return ",".join(f"{key}={value}" for key, value in pairs.items())


def realm(env):
    clients = []
    for name, origin, secret in [(ADMIN_CLIENT_ID, env["PORTAL_ORIGIN"], "PORTAL"),
                                 (USERS_CLIENT_ID, env["USER_ORIGIN"], "USERS")]:
        clients.append({
            "clientId": name, "enabled": True, "protocol": "openid-connect", "publicClient": False,
            "secret": "${OIDC_" + secret + "_SECRET}", "standardFlowEnabled": True,
            "directAccessGrantsEnabled": False, "serviceAccountsEnabled": False,
            "redirectUris": [origin + "/auth/callback"],
            "webOrigins": [origin],
            "attributes": {"pkce.code.challenge.method": "S256",
                           "post.logout.redirect.uris": origin + "/"},
            "defaultClientScopes": ["basic", "profile", "roles"], "protocolMappers": polaris_mappers(),
        })
    clients.extend(core_mcp_clients(env.get("MCP_REDIRECT_URIS", "")))
    clients.append(cli_client())
    users = [{
        "username": env["PLATFORM_ADMIN_USERNAME"], "enabled": True,
        "firstName": "Platform", "lastName": "Administrator",
        "email": "platform-admin@example.test", "emailVerified": True,
        "requiredActions": ["UPDATE_PASSWORD"],
        "credentials": [{"type": "password", "value": "${PLATFORM_ADMIN_PASSWORD}", "temporary": True}],
        # Imported users do not receive the realm default roles, which include offline_access.
        "realmRoles": [DEFAULT_ROLES],
        "clientRoles": {ADMIN_CLIENT_ID: [PLATFORM_ADMIN_ROLE]},
    }]
    return {
        "realm": "iceberg", "enabled": True, "registrationAllowed": False,
        "resetPasswordAllowed": False, "rememberMe": False, "accessTokenLifespan": 900,
        "ssoSessionIdleTimeout": 1800, "ssoSessionMaxLifespan": 28800,
        **REALM_SECURITY, **realm_sessions(env),
        "roles": {"client": {ADMIN_CLIENT_ID: [{"name": PLATFORM_ADMIN_ROLE}]}},
        "clients": clients, "users": users,
    }


def read_env(path):
    # Read literal assignments generated by this tool; do not expand secret values.
    values = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("\"'")
    return values


def set_env(config, updates, heading="# Extensions (scripts.setup --extension)"):
    """Replace or append keys in an .env file without touching any other line."""
    lines = config.read_text().splitlines()
    seen = set()
    for index, line in enumerate(lines):
        key = line.partition("=")[0].strip()
        if key in updates and not key.startswith("#"):
            lines[index] = f"{key}={updates[key]}"
            seen.add(key)
    missing = [key for key in updates if key not in seen]
    if missing:
        lines += ["", heading] + [f"{k}={updates[k]}" for k in missing]
    config.write_text("\n".join(lines) + "\n")
    config.chmod(0o600)


def enable_profile(root, profile):
    """Add a Compose profile, such as pgadmin, to COMPOSE_PROFILES in .env."""
    config = root / ".env"
    profiles = [name for name in (read_env(config).get("COMPOSE_PROFILES") or "").split(",") if name.strip()]
    if profile not in profiles:
        set_env(config, {"COMPOSE_PROFILES": ",".join(profiles + [profile])}, "# Compose profiles")


def listing_ids(values):
    return [id for id in (values.get("PLATFORM_LISTING_EXTENSIONS") or "").split(",") if id.strip()]


def register_extension(root, extension, origin, handshake, listing=False):
    """Register an extension and write the handshake file it starts with (contracts/bridge/v1/handshake.md).

    `listing` lets it read listed data shares to publish them in a data catalog (capability `listings`).
    """
    if not EXTENSION_ID.match(extension) or extension in RESERVED_IDS:
        raise SystemExit("An extension id is 2–24 lowercase letters or digits, starting with a letter, and not user or admin.")
    if not re.match(r"^https?://[^/@?#]+/?$", origin):
        raise SystemExit("The extension origin is a scheme and host, such as http://localhost:3007.")
    config = root / ".env"
    values = read_env(config)
    registered = parse_pairs(values.get("PLATFORM_EXTENSIONS"))
    secrets_ = parse_pairs(values.get("PLATFORM_EXTENSION_SECRETS"))
    registered[extension] = origin.rstrip("/")
    secrets_.setdefault(extension, secrets.token_hex(24))
    listing_ = [id for id in listing_ids(values) if id != extension] + ([extension] if listing else [])
    set_env(config, {"PLATFORM_EXTENSIONS": format_pairs(registered),
                     "PLATFORM_EXTENSION_SECRETS": format_pairs(secrets_),
                     "PLATFORM_LISTING_EXTENSIONS": ",".join(listing_)})
    target = Path(handshake)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(f"{key}={value}\n" for key, value in {
        "BRIDGE_CONTRACT": "1",
        "BRIDGE_URL": BRIDGE_URL,
        "BRIDGE_EXTENSION_ID": extension,
        "BRIDGE_CLIENT_ID": extension_client_id(extension),
        "BRIDGE_CLIENT_SECRET": secrets_[extension],
        "BRIDGE_MCP_CLIENT_ID": extension_mcp_client_id(extension),
        "OIDC_ISSUER": values["OIDC_ISSUER"],
        "OIDC_INTERNAL_ISSUER": INTERNAL_ISSUER,
        "EXTENSION_ORIGIN": registered[extension],
        "PLATFORM_NETWORK": PLATFORM_NETWORK,
    }.items())
    if target.exists():
        target.unlink()
    with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
        file.write(content)
    print(f"Extension {extension} registered. Recreate the platform services to apply it:")
    print("  docker compose up -d --wait && docker compose -f compose.users.yaml up -d --wait users")
    print(f"The extension reads its bridge credentials from {target}.")


def remove_extension(root, extension):
    config = root / ".env"
    values = read_env(config)
    registered = parse_pairs(values.get("PLATFORM_EXTENSIONS"))
    secrets_ = parse_pairs(values.get("PLATFORM_EXTENSION_SECRETS"))
    registered.pop(extension, None)
    secrets_.pop(extension, None)
    set_env(config, {"PLATFORM_EXTENSIONS": format_pairs(registered),
                     "PLATFORM_EXTENSION_SECRETS": format_pairs(secrets_),
                     "PLATFORM_LISTING_EXTENSIONS": ",".join(id for id in listing_ids(values) if id != extension)})
    print(f"Extension {extension} removed. Recreating the platform services disables its Keycloak clients.")


def setup(root=ROOT, demo=False):
    config = root / ".env"
    template = (root / ".env.example").read_text()
    content = re.sub(r"replace-with-generated-(password|secret)", lambda _: secrets.token_hex(24), template)
    if not config.exists():
        with os.fdopen(os.open(config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            file.write(content)
    values = read_env(config)
    additions = {}

    def default(key, value):
        if key not in values:
            additions[key] = values[key] = value

    for key in ("KEYCLOAK_ADMIN_PASSWORD", "OIDC_PORTAL_SECRET", "OIDC_USERS_SECRET",
                "OIDC_MANAGEMENT_SECRET", "PLATFORM_ADMIN_PASSWORD", "SQL_WORKER_TOKEN"):
        default(key, secrets.token_hex(24))
    for key, value in {
        "PLATFORM_ADMIN_USERNAME": "platform-admin", "KEYCLOAK_PORT": "8080",
        "PORTAL_ORIGIN": f"http://localhost:{values.get('PORT', '3000')}",
        "USER_ORIGIN": f"http://localhost:{values.get('USER_PORT', '3002')}",
        "KEYCLOAK_ORIGIN": f"http://localhost:{values.get('KEYCLOAK_PORT', '8080')}",
    }.items():
        default(key, value)
    default("OIDC_ISSUER", values["KEYCLOAK_ORIGIN"] + "/realms/iceberg")
    default("OIDC_INTERNAL_ISSUER", values["OIDC_ISSUER"])
    default("KEYCLOAK_IMPORT_FILE", "./.local/keycloak/iceberg-realm.json")
    if demo:
        for account in ("admin", "writer", "reader", "outsider"):
            default(f"DEMO_{account.upper()}_PASSWORD", secrets.token_hex(24))
    if additions:
        with config.open("a") as file:
            file.write("\n# Keycloak identity and access management\n")
            file.writelines(f"{key}={value}\n" for key, value in additions.items())
    config.chmod(0o600)
    target = root / values["KEYCLOAK_IMPORT_FILE"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(realm(values), indent=2) + "\n")
    print("Keycloak configuration ready in .env.")
    print("Start compose.yaml (platform), then compose.users.yaml (workspaces).")


def write_realm(path, env=os.environ):
    """Write only the realm import from the environment, as on Kubernetes, where secrets live in Secrets.

    The import holds ${...} placeholders that Keycloak resolves from its own environment.
    """
    values = {"PLATFORM_ADMIN_USERNAME": "platform-admin",
              **{key: env[key] for key in ("PORTAL_ORIGIN", "USER_ORIGIN", "PLATFORM_ADMIN_USERNAME",
                                           "MCP_REDIRECT_URIS") if env.get(key)}}
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(realm(values), indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Generate credentials for optional test fixtures")
    parser.add_argument("--pgadmin", action="store_true",
                        help="Also start pgAdmin, to look inside the Polaris metadata database")
    parser.add_argument("--extension", help="Register an extension, such as conversationalbi")
    parser.add_argument("--origin", help="The extension's browser origin, such as http://localhost:3007")
    parser.add_argument("--handshake", help="Where to write the extension's bridge credentials (mode 0600)")
    parser.add_argument("--listing", action="store_true",
                        help="With --extension: it publishes listed data shares to a data catalog")
    parser.add_argument("--remove-extension", metavar="ID", help="Unregister an extension")
    parser.add_argument("--realm-json", metavar="PATH",
                        help="Only write the Keycloak realm import from PORTAL_ORIGIN and USER_ORIGIN; no .env")
    args = parser.parse_args()
    if args.realm_json:
        write_realm(args.realm_json)
        return
    setup(demo=args.demo)
    if args.pgadmin:
        enable_profile(ROOT, "pgadmin")
    if args.extension:
        if not args.origin or not args.handshake:
            parser.error("--extension requires --origin and --handshake")
        register_extension(ROOT, args.extension, args.origin, args.handshake, args.listing)
    if args.remove_extension:
        remove_extension(ROOT, args.remove_extension)


if __name__ == "__main__":
    main()
elif __name__ == "<run_path>":
    setup()
