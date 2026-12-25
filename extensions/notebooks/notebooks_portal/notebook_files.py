"""A team's notebooks, through a session's marimo server: list them, start a new one, copy an example.

The gateway reaches each marimo server with the bearer token it already uses for the proxy, so this
works the same for Docker and Kubernetes runtimes, and only ever inside the team's shared folder
(/work). marimo's file API also wants its server token, which marimo puts in its page.
"""

import re
from urllib.parse import quote

import httpx

from .config import ROOT
from .errors import NotebooksError

NOTEBOOK = ROOT / "runner" / "notebook"
EXAMPLES = NOTEBOOK / "examples"
TEMPLATE = NOTEBOOK / "template.py"
WORK = "/work"
EXAMPLE_FOLDER = "examples"
EXAMPLE_TITLES = {
    "01_pyiceberg_neighborhood.py": "01 · Neighborhood data with PyIceberg",
    "02_duckdb_visualization.py": "02 · Visualize with DuckDB",
    "03_duckdb_iceberg.py": "03 · Native DuckDB on Iceberg",
    "04_duckdb_iceberg_v3_write.py": "04 · Write Iceberg v3 with DuckDB",
    "05_duckdb_iceberg_v3_read.py": "05 · Read Iceberg v3 with DuckDB",
    "06_duckdb_flights_write.py": "06 · Write an AI-ready flights product",
    "07_duckdb_flights_read.py": "07 · Read an AI-ready flights product",
    "08_dlt_ingest.py": "08 · Load data with dlt",
    "09_polars_grid_forecast_write.py": "09 · Write an AI-ready grid forecast with Polars",
    "10_polars_grid_forecast_read.py": "10 · Read an AI-ready grid forecast with Polars",
    "11_duckdb_iceberg_explained.py": "11 · How Apache Iceberg works",
    "12_pyiceberg_partition_evolution.py": "12 · Partition evolution with PyIceberg",
}
COMPANIONS = (".yaml", ".txt")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
SERVER_TOKEN = re.compile(r'<marimo-server-token[^>]*data-token="([^"]+)"')


def examples(examples_enabled: bool = True) -> list[dict]:
    """The examples a team can open, or none when turned off."""
    if not examples_enabled:
        return []
    return [{"id": name, "title": title} for name, title in EXAMPLE_TITLES.items() if (EXAMPLES / name).is_file()]


class NotebookFiles:
    def __init__(self, examples_enabled: bool = True, http=None):
        self.examples_enabled = examples_enabled
        self.http = http

    def _client(self):
        return self.http or httpx.AsyncClient(timeout=15, trust_env=False)

    async def _headers(self, workspace, client, refresh: bool = False):
        if refresh or not workspace.server_token:
            page = await client.get(
                workspace.upstream + workspace.url, headers={"Authorization": f"Bearer {workspace.token}"}
            )
            found = SERVER_TOKEN.search(page.text) if page.status_code == 200 else None
            if not found:
                raise NotebooksError(503, "The session is still starting. Try again in a moment.", "unavailable")
            workspace.server_token = found[1]
        return {"Authorization": f"Bearer {workspace.token}", "Marimo-Server-Token": workspace.server_token}

    async def call(self, workspace, action: str, **kwargs):
        """POST to marimo's file API; renews the server token once if marimo restarted."""
        client = self._client()
        try:
            response = None
            for refresh in (False, True):
                response = await client.post(
                    f"{workspace.upstream}{workspace.url}api/files/{action}",
                    headers=await self._headers(workspace, client, refresh),
                    **kwargs,
                )
                if response.status_code not in (401, 403):
                    break
            if response is None or response.status_code != 200:
                raise NotebooksError(502, "The session did not answer. Try again in a moment.", "platform_error")
            body = response.json()
        except httpx.HTTPError:
            raise NotebooksError(
                502, "The session did not answer. Try again in a moment.", "platform_error"
            ) from None
        finally:
            if client is not self.http:
                await client.aclose()
        if body.get("success") is False:
            raise NotebooksError(502, "The session could not save the notebook.", "platform_error")
        return body

    async def listing(self, workspace, folder: str | None = None):
        return (await self.call(workspace, "list_files", json={"path": folder or WORK})).get("files", [])

    async def upload(self, workspace, folder: str, name: str, content: bytes):
        await self.call(
            workspace,
            "create",
            data={"path": folder, "type": "file", "name": name},
            files={"file": (name, content, "text/x-python")},
        )

    def url(self, workspace, path: str) -> str:
        return f"{workspace.url}?file={quote(path, safe='/')}"

    async def notebooks(self, workspace) -> list[dict]:
        """The team's notebooks: marimo files in /work and /work/examples, newest first."""
        found = []
        root = await self.listing(workspace)
        for item in root:
            if item.get("isMarimoFile") and not item["name"].startswith("."):
                found.append((item["name"], item))
        if any(i.get("isDirectory") and i["name"] == EXAMPLE_FOLDER for i in root):
            for item in await self.listing(workspace, f"{WORK}/{EXAMPLE_FOLDER}"):
                if item.get("isMarimoFile"):
                    found.append((f"{EXAMPLE_FOLDER}/{item['name']}", item))
        found.sort(key=lambda pair: pair[1].get("lastModified") or 0, reverse=True)
        return [
            {"path": path, "url": self.url(workspace, path), "modified": item.get("lastModified")}
            for path, item in found
        ]

    async def files(self, workspace) -> dict:
        return {
            "notebooks": await self.notebooks(workspace),
            "examples": examples(self.examples_enabled),
            "allFilesUrl": workspace.url,
        }

    async def create(self, workspace, name: str) -> dict:
        """Create a new notebook from the starter template; never overwrites an existing file."""
        name = (name or "").strip().lower().removesuffix(".py").replace(" ", "_")
        if not NAME.match(name):
            raise NotebooksError(422, "Use 1 to 63 lowercase letters, digits, - and _ for the name.", "invalid_request")
        filename = name + ".py"
        if any(item["name"] == filename for item in await self.listing(workspace)):
            raise NotebooksError(409, f"{filename} already exists in your team's folder.", "name_taken")
        await self.upload(workspace, WORK, filename, TEMPLATE.read_bytes())
        return {"path": filename, "url": self.url(workspace, filename)}

    async def copy_example(self, workspace, example: str) -> dict:
        """Copy an example and its companion data files into /work/examples on first use."""
        if example not in {e["id"] for e in examples(self.examples_enabled)}:
            raise NotebooksError(404, "No such example on this platform.", "unknown_example")
        if not any(i.get("isDirectory") and i["name"] == EXAMPLE_FOLDER for i in await self.listing(workspace)):
            await self.call(workspace, "create", data={"path": WORK, "type": "directory", "name": EXAMPLE_FOLDER})
        folder = f"{WORK}/{EXAMPLE_FOLDER}"
        present = {item["name"] for item in await self.listing(workspace, folder)}
        wanted = [example, *sorted(p.name for p in EXAMPLES.iterdir() if p.suffix in COMPANIONS)]
        for name in wanted:
            if name not in present:
                await self.upload(workspace, folder, name, (EXAMPLES / name).read_bytes())
        path = f"{EXAMPLE_FOLDER}/{example}"
        return {"path": path, "url": self.url(workspace, path)}
