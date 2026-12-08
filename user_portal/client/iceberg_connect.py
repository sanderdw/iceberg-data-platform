# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "httpx>=0.28",
#     "pyiceberg[pyarrow]>=0.12",
#     "duckdb>=2.0",
#     "pytz",  # DuckDB needs it to return timestamptz values to Python
# ]
# ///
"""Connect your own tools to the Iceberg platform as yourself.

    uv run iceberg_connect.py login              # sign in once in your browser
    uv run iceberg_connect.py shell DATABASE     # open the DuckDB CLI with the database attached
    uv run iceberg_connect.py duckdb DATABASE    # SQL for the DuckDB CLI or DBeaver
    uv run iceberg_connect.py token              # a fresh access token
    uv run iceberg_connect.py logout             # revoke and forget the sign-in
    uv run iceberg_connect.py init [FOLDER]      # a workspace for coding agents: AGENTS.md, skills, MCP servers
    uv run iceberg_connect.py update [FOLDER]    # bring that workspace in line with the platform again

From Python, next to this file:

    from iceberg_connect import catalog, duckdb_connection
    catalog("db-...").list_namespaces()

Your Keycloak account and your Polaris grants decide what you can read and write.
The refresh token is stored in ~/.config/iceberg-platform with owner-only permissions.
"""

import argparse
import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

import httpx

# Defaults match a local installation; the user portal fills in these values when you download this file.
ISSUER = "http://localhost:8080/realms/iceberg"
CATALOG_URI = "http://localhost:8181/api/catalog"
PORTAL = "http://localhost:3002"
CLIENT_ID = "iceberg-cli"

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
LOGIN_AGAIN = "Sign in again with: uv run iceberg_connect.py login"
DOWNLOAD_AGAIN = f"If the platform moved, download iceberg_connect.py again from {PORTAL}"


class LoginRequired(RuntimeError):
    pass


def credentials_path(issuer=ISSUER):
    # One file per platform, so several installations do not overwrite each other.
    name = hashlib.sha256(issuer.encode()).hexdigest()[:16] + ".json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "iceberg-platform" / name


def _write_private(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A unique owner-only file per write, so concurrent refreshes never share a temporary file.
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w") as file:
            json.dump(data, file)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _expiry(token):
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]
    except (IndexError, KeyError, ValueError):
        return 0


class Session:
    """A signed-in user: the stored refresh token and the current access token."""

    def __init__(self, issuer=ISSUER, client_id=CLIENT_ID, path=None, http=None):
        self.issuer, self.client_id = issuer.rstrip("/"), client_id
        self.path = path or credentials_path(self.issuer)
        self.http = http or httpx.Client(timeout=30)
        self._access_token = None

    def _endpoint(self, name):
        return f"{self.issuer}/protocol/openid-connect/{name}"

    def _store(self, issued):
        self._access_token = issued["access_token"]
        if "refresh_token" in issued:
            _write_private(self.path, {"issuer": self.issuer, "refresh_token": issued["refresh_token"]})

    def login(self, out=sys.stdout, sleep=time.sleep, open_browser=webbrowser.open):
        """Device authorization grant: approve in any browser, no callback port needed."""
        response = self.http.post(self._endpoint("auth/device"), data={
            "client_id": self.client_id, "scope": "openid offline_access"})
        response.raise_for_status()
        device = response.json()
        url = device.get("verification_uri_complete") or device["verification_uri"]
        print(f"Open {url} and confirm the code {device['user_code']}.", file=out, flush=True)
        with contextlib.suppress(Exception):  # A missing browser is fine; the URL is printed.
            open_browser(url)
        interval = device.get("interval", 5)
        deadline = time.monotonic() + device.get("expires_in", 600)
        while time.monotonic() < deadline:
            sleep(interval)
            response = self.http.post(self._endpoint("token"), data={
                "grant_type": DEVICE_GRANT, "client_id": self.client_id, "device_code": device["device_code"]})
            if response.status_code == 200:
                self._store(response.json())
                print("Signed in.", file=out)
                return
            error = response.json().get("error")
            if error == "slow_down":
                interval += 5
            elif error != "authorization_pending":
                raise LoginRequired("Sign-in was denied or expired. " + LOGIN_AGAIN)
        raise LoginRequired("Sign-in expired. " + LOGIN_AGAIN)

    def access_token(self):
        """The current access token, refreshed a minute before it expires."""
        if self._access_token and _expiry(self._access_token) > time.time() + 60:
            return self._access_token
        try:
            stored = json.loads(self.path.read_text())
        except (OSError, ValueError):
            raise LoginRequired("You are not signed in. " + LOGIN_AGAIN) from None
        response = self.http.post(self._endpoint("token"), data={
            "grant_type": "refresh_token", "client_id": self.client_id, "refresh_token": stored["refresh_token"]})
        if response.status_code in (400, 401):
            raise LoginRequired("Your sign-in has expired or was revoked. " + LOGIN_AGAIN)
        response.raise_for_status()
        self._store(response.json())
        return self._access_token

    def logout(self):
        try:
            stored = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        response = self.http.post(self._endpoint("revoke"), data={
            "client_id": self.client_id, "token": stored["refresh_token"], "token_type_hint": "refresh_token"})
        response.raise_for_status()  # Keep the token when Keycloak did not revoke it, so logout can be retried.
        self.path.unlink(missing_ok=True)
        self._access_token = None


_default = None


def session():
    global _default
    if _default is None:
        _default = Session()
    return _default


def sql_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def duckdb_sql(warehouse, token, alias="lakehouse", write=False, catalog_uri=CATALOG_URI):
    """Statements that attach one database, one per line so DBeaver can take each as a bootstrap query."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
        raise ValueError("The alias must be a plain SQL identifier.")
    return "\n".join([
        "INSTALL httpfs;", "LOAD httpfs;", "INSTALL iceberg;", "LOAD iceberg;",
        # The catalog stamps table metadata with its own clock. When that clock runs ahead of this
        # computer, DuckDB's metadata-log lookup fails the next write or reads an older table state.
        "SET iceberg_use_metadata_log = false;",
        # Semantic models state their dates in UTC; CAST(timestamptz AS DATE) follows the session's zone.
        "SET TimeZone = 'UTC';",
        f"CREATE OR REPLACE SECRET {alias}_token (TYPE iceberg, TOKEN {sql_literal(token)});",
        f"DETACH DATABASE IF EXISTS {alias};",
        (f"ATTACH {sql_literal(warehouse)} AS {alias} (TYPE iceberg, ENDPOINT {sql_literal(catalog_uri)}, "
         f"SECRET {alias}_token, ACCESS_DELEGATION_MODE 'vended_credentials', "
         f"SUPPORT_NESTED_NAMESPACES true{'' if write else ', READ_ONLY'});"),
    ]) + "\n"


def check_catalog(warehouse, token, http=None):
    """Fail with a clear message before DuckDB does with a bare connection error."""
    response = (http or session().http).get(
        f"{CATALOG_URI}/v1/config", params={"warehouse": warehouse}, headers={"Authorization": f"Bearer {token}"})
    if response.status_code in (403, 404):
        raise ValueError(f"No database {warehouse} that you can access. Copy its name from the Catalog page.")
    response.raise_for_status()


def duckdb_shell(warehouse, alias="lakehouse", write=False, popen=subprocess.Popen):
    """Run the DuckDB CLI with the database attached, on any operating system.

    The SQL holds the access token, so it goes through an owner-only file, never the command line.
    """
    cli = shutil.which("duckdb")
    if not cli:
        raise ValueError(f"Install the DuckDB CLI first. The guide at {PORTAL}/#guide shows how.")
    token = session().access_token()
    check_catalog(warehouse, token)
    descriptor, path = tempfile.mkstemp(prefix="iceberg-connect-", suffix=".sql")
    try:
        with os.fdopen(descriptor, "w") as file:
            file.write(duckdb_sql(warehouse, token, alias, write))
        process = popen([cli, "-init", path])
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:  # Ctrl+C cancels a query in DuckDB; keep the shell open.
                pass
    finally:
        Path(path).unlink(missing_ok=True)


def duckdb_connection(warehouse, alias="lakehouse", write=False):
    """A DuckDB connection with the database attached. The token lasts an hour; connect again to renew."""
    import duckdb

    connection = duckdb.connect()
    try:
        for statement in duckdb_sql(warehouse, session().access_token(), alias, write).splitlines():
            connection.execute(statement)
    except duckdb.Error:
        connection.close()
        # DuckDB errors can repeat the CREATE SECRET statement, which contains the token.
        raise RuntimeError(f"Could not attach {warehouse}. Check the name and your access.") from None
    return connection


try:
    from pyiceberg.catalog.rest.auth import AuthManager, AuthManagerFactory
except ImportError:  # DuckDB-only use does not need PyIceberg.
    AuthManager = None

if AuthManager is not None:
    class RefreshingAuthManager(AuthManager):
        def auth_header(self):
            return f"Bearer {session().access_token()}"

    AuthManagerFactory.register("iceberg-platform", RefreshingAuthManager)


def catalog(warehouse, **properties):
    """A PyIceberg catalog for one database. It renews its token as long as the sign-in lasts."""
    from pyiceberg.catalog import load_catalog

    return load_catalog(warehouse, **{
        "type": "rest", "uri": CATALOG_URI, "warehouse": warehouse, "auth": {"type": "iceberg-platform"},
        # Polaris hands out short-lived storage credentials for each table you may access.
        "header.X-Iceberg-Access-Delegation": "vended-credentials", **properties,
    })


# A workspace: a folder on your computer where coding agents find this helper, AGENTS.md, the platform's
# agent skills and its MCP servers. `init` sets it up from the user portal; `update` brings it in line again.
STATE = Path(".iceberg") / "workspace.json"
SKILLS_DIR = ".agents/skills"
MARK = ("<!-- iceberg-platform:start -->", "<!-- iceberg-platform:end -->")
TOML_MARK = ("# iceberg-platform:start", "# iceberg-platform:end")
SCOPES = ["openid", "profile", "offline_access"]
_SAFE_PATH = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._-]*(/[A-Za-z0-9_.][A-Za-z0-9._-]*)*")


def _claude_json(server):
    return {"type": "http", "url": server["url"], "oauth": {"clientId": server["clientId"]}}


# Agent → (its project file, where the servers go in it, one server's entry, a new file's other keys).
MCP_FILES = {
    "claude": (".mcp.json", ("mcpServers",), _claude_json, {}),
    "vscode": (".vscode/mcp.json", ("servers",), _claude_json, {}),
    "copilot": (".github/mcp.json", ("mcpServers",), lambda server: {
        "type": "http", "url": server["url"], "tools": ["*"], "oauthClientId": server["clientId"],
        "oauthPublicClient": True}, {}),
    "opencode": ("opencode.json", ("mcp", "servers"), lambda server: {
        "type": "remote", "url": server["url"], "oauth": {
            "client_id": server["clientId"], "scope": " ".join(SCOPES), "redirect_uri": "http://127.0.0.1:19876/callback"}},
        {"$schema": "https://opencode.ai/config.json"}),
    "antigravity": (".agents/mcp_config.json", ("mcpServers",), lambda server: {
        "serverUrl": server["url"], "oauth": {"clientId": server["clientId"]}}, {}),
}
CODEX_FILE = ".codex/config.toml"
AGENTS = ("claude", "codex", "vscode", "copilot", "opencode", "antigravity")


def claude_pointer(skill, text):
    """Claude Code reads .claude/skills only: a skill there with the same header that leads to the original."""
    match = re.match(r"---\n(.*?\n)---\n", text, re.DOTALL)
    if not match:
        raise ValueError(f"The {skill} skill has no header.")
    return (f"---\n{match[1]}---\n\nRead `{SKILLS_DIR}/{skill}/SKILL.md` and follow it. "
            f"Paths in that skill are relative to `{SKILLS_DIR}/{skill}/`.\n")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _local(url):
    return httpx.URL(url).host in ("localhost", "127.0.0.1", "::1")


class Workspace:
    """Writes what the portal lists into a folder, and never overwrites a file you changed."""

    def __init__(self, root, http=None, out=sys.stdout):
        self.root, self.http, self.out = Path(root), http or httpx.Client(timeout=30, follow_redirects=True), out
        self.state_path = self.root / STATE

    def _say(self, message):
        print(message, file=self.out)

    def state(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return None

    def _target(self, path):
        if not _SAFE_PATH.fullmatch(path) or ".." in path.split("/") or path.split("/")[0] in (".git", ".iceberg"):
            raise ValueError(f"The platform listed an unsafe file name: {path!r}.")
        return self.root / path

    def _fetch(self, url):
        response = self.http.get(url)
        response.raise_for_status()
        return response.content

    def sync(self, manifest, agents=AGENTS, force=False):
        """Bring the folder in line with the manifest. Returns the files and servers it set up."""
        state = self.state() or {}
        if state and state.get("portal") != manifest["portal"] and not force:
            raise ValueError(f"{self.root} is a workspace for {state.get('portal')}. "
                             "Choose another folder, or add --force to switch it to this platform.")
        recorded = state.get("files", {}) if state.get("portal") == manifest["portal"] else {}
        servers = manifest["mcp"]
        for server in servers:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", server["name"]):
                raise ValueError(f"The platform listed an unsafe MCP server name: {server['name']!r}.")
        files, listed = {}, set()
        for entry in manifest["files"]:
            self._target(entry["path"])
            listed.add(entry["path"])
            try:
                files[entry["path"]] = self._fetch(entry["url"])
            except httpx.HTTPError:
                if not entry.get("extension"):
                    raise
                self._say(f"Skipped {entry['path']}: the {entry['extension']} extension did not serve it.")
        for path in list(listed):
            parts = path.split("/")
            if path.startswith(SKILLS_DIR + "/") and len(parts) == 4 and parts[3] == "SKILL.md":
                pointer = f".claude/skills/{parts[2]}/SKILL.md"
                listed.add(pointer)
                if path in files:
                    files[pointer] = claude_pointer(parts[2], files[path].decode()).encode()

        written = {}
        for path, data in files.items():
            if path == "AGENTS.md":
                self._block(self.root / path, data.decode(), MARK)
            elif self._write(path, data, recorded.get(path), force):
                written[path] = _digest(data)
            elif path in recorded:
                written[path] = recorded[path]  # Kept as you changed it; still ours to update once it matches again.
        claude = self.root / "CLAUDE.md"
        if not claude.exists() or "@AGENTS.md" not in claude.read_text().splitlines():
            self._block(claude, "@AGENTS.md\n", MARK)
        for path, digest in recorded.items():
            if path not in listed:
                self._remove(path, digest)
            elif path not in files:
                written[path] = digest  # Its extension did not answer this time: keep the copy from before.

        stale = [name for name in state.get("mcp", []) if name not in {server["name"] for server in servers}]
        for agent in agents:
            if agent == "codex":
                self._codex(servers)
            else:
                self._mcp_json(agent, servers, stale)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({
            "portal": manifest["portal"], "files": dict(sorted(written.items())),
            "mcp": [server["name"] for server in servers], "agents": list(agents)}, indent=2) + "\n")
        local = [url for url in (manifest["portal"], *(server["url"] for server in servers)) if _local(url)]
        if local:
            self._say(f"Note: {local[0]} is on localhost, so this workspace works only on the computer "
                      "that runs the platform.")
        return files, servers

    def _write(self, path, data, digest, force):
        """Write a file unless you changed it since the last sync. False when your version stays."""
        target = self._target(path)
        if target.exists() and not force:
            current = target.read_bytes()
            if current == data:
                return True
            if _digest(current) != digest:
                self._say(f"Kept your changes to {path}. Copy them to a file under another name, then run "
                          "update again, or add --force to replace them.")
                return False
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return True

    def _remove(self, path, digest):
        """A file the platform no longer lists, such as the skill of a removed extension."""
        target = self._target(path)
        if not target.exists():
            return
        if _digest(target.read_bytes()) != digest:
            self._say(f"Kept {path}: the platform no longer provides it, but you changed it.")
            return
        target.unlink()
        with contextlib.suppress(OSError):  # Empty skill folders go too, never a folder with your own files.
            for folder in target.relative_to(self.root).parents:
                if folder != Path("."):
                    (self.root / folder).rmdir()

    def _block(self, path, body, mark):
        """Our part of a file you may also write in, between two marker lines."""
        start, end = mark
        block = f"{start}\n{body.rstrip()}\n{end}\n"
        text = path.read_text() if path.exists() else ""
        if start in text and end in text:
            rest = text[text.index(end) + len(end):].lstrip("\n")
            text = text[:text.index(start)] + block + ("\n" + rest if rest else "")
        else:
            text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + block
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _mcp_json(self, agent, servers, stale):
        name, keys, entry, new = MCP_FILES[agent]
        path = self.root / name
        try:
            document = json.loads(path.read_text()) if path.exists() else dict(new)
        except ValueError:  # Such as JSON with comments, which VS Code allows.
            document = None
        node = document
        for key in keys:
            node = node.setdefault(key, {}) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            self._say(f"Could not add the MCP servers to {name}, which is not plain JSON. "
                      "Add them yourself: see the AI agents page of the documentation.")
            return
        for server in stale:
            node.pop(server, None)
        node.update({server["name"]: entry(server) for server in servers})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n")

    def _codex(self, servers):
        tables = []
        for server in servers:
            tables.append(f"[mcp_servers.{server['name']}]\nurl = {json.dumps(server['url'])}\n"
                          f"scopes = {json.dumps(SCOPES)}\n\n[mcp_servers.{server['name']}.oauth]\n"
                          f"client_id = {json.dumps(server['clientId'])}\n")
        self._block(self.root / CODEX_FILE, "\n".join(tables), TOML_MARK)


def workspace(directory, *, update=False, agents=None, force=False, login=True, http=None, out=sys.stdout):
    """Set up (or update) a workspace for this platform: the files and MCP servers the portal lists.

    Without `agents`, an update keeps the agents the workspace was set up for, and init takes them all.
    """
    folder = Workspace(directory, http, out)
    state = folder.state()
    if update and state is None:
        raise ValueError(f"{directory} is not a workspace yet. Set it up with: uv run iceberg_connect.py init")
    if agents is None:
        agents = tuple((state or {}).get("agents") or AGENTS)
    unknown = sorted(set(agents) - set(AGENTS))
    if unknown:
        raise ValueError(f"Unknown agent {unknown[0]}. Choose from {', '.join(AGENTS)}.")
    response = folder.http.get(f"{PORTAL}/workspace.json")
    response.raise_for_status()
    files, servers = folder.sync(response.json(), agents, force)
    where = "this folder" if Path(directory) == Path(".") else str(directory)
    print(f"{'Updated' if update else 'Set up'} {where}: {len(files)} files, "
          f"{len(servers)} MCP servers for {', '.join(agents)}.", file=out)
    if login and not update:
        try:
            session().access_token()
        except LoginRequired:
            session().login(out=out)
    hints = [hint for agent, hint in (("codex", "codex mcp login <server>"), ("opencode", "opencode mcp auth <server>"))
             if agent in agents]
    print(f"Start your coding agent in {where}. It signs in to each MCP server on first use"
          + (f"; first run {' and '.join(hints)} for each server" if hints else "") + ".", file=out)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Connect your own tools to the Iceberg platform.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help in (("init", "set up a folder for coding agents: this helper, AGENTS.md, skills and MCP servers"),
                       ("update", "bring a workspace in line with the platform again")):
        command = commands.add_parser(name, help=help)
        command.add_argument("directory", nargs="?", default=".", help="the folder (default: the current one)")
        command.add_argument("--agents", help=f"comma-separated agents to register the MCP servers for: {','.join(AGENTS)} "
                             "(default: all for init, the same as before for update)")
        command.add_argument("--force", action="store_true", help="replace files you changed")
        if name == "init":
            command.add_argument("--no-login", action="store_true", help="do not sign in afterwards")
    commands.add_parser("login", help="sign in with your browser")
    commands.add_parser("token", help="print a fresh access token")
    for name, help in (("shell", "open the DuckDB CLI with a database attached"),
                       ("duckdb", "print SQL that attaches a database in DuckDB")):
        command = commands.add_parser(name, help=help)
        command.add_argument("warehouse", help="catalog name of the database, for example db-...")
        command.add_argument("--as", dest="alias", default="lakehouse", help="name to attach it as")
        command.add_argument("--write", action="store_true", help="attach writable (default: read-only)")
    commands.add_parser("logout", help="revoke and forget your sign-in")
    args = parser.parse_args(argv)
    try:
        if args.command in ("init", "update"):
            agents = args.agents and tuple(filter(None, (agent.strip() for agent in args.agents.split(","))))
            workspace(args.directory, update=args.command == "update", agents=agents or None, force=args.force,
                      login=not getattr(args, "no_login", False))
        elif args.command == "login":
            session().login()
        elif args.command == "token":
            print(session().access_token())
        elif args.command == "shell":
            sys.exit(duckdb_shell(args.warehouse, args.alias, args.write))
        elif args.command == "duckdb":
            token = session().access_token()
            check_catalog(args.warehouse, token)
            print(duckdb_sql(args.warehouse, token, args.alias, args.write), end="")
        else:
            session().logout()
            print("Signed out.")
    except (LoginRequired, ValueError) as exc:
        sys.exit(str(exc))
    except httpx.HTTPStatusError as exc:
        sys.exit(f"{_origin(exc.request.url)} refused the request with status {exc.response.status_code}.")
    except httpx.TransportError as exc:
        sys.exit(f"Could not reach {_origin(exc.request.url)}. Is the platform running? {DOWNLOAD_AGAIN}.")


def _origin(url):
    return f"{url.scheme}://{url.netloc.decode()}"


if __name__ == "__main__":
    main()
