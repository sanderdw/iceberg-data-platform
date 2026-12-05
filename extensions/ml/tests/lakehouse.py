"""A local Iceberg catalog (SQLite, files on disk) and a launcher that runs the real runner against it.

The launcher fake answers the launcher protocol like the real one, but instead of a container it
unpacks the staged /work and calls `runner.entrypoint.main` in this process. One catalog stands in
for every database: the tests address tables by namespace.
"""

import base64
import io
import json
import os
import tarfile
from pathlib import Path

import httpx
from pyiceberg.catalog.sql import SqlCatalog

from runner import entrypoint


def local_catalog(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    return SqlCatalog("local", uri=f"sqlite:///{root / 'catalog.db'}", warehouse=(root / "warehouse").as_uri())


def put(catalog, namespace, name, table, properties=None):
    if (namespace,) not in catalog.list_namespaces():
        catalog.create_namespace(namespace)
    if catalog.table_exists((namespace, name)):
        catalog.drop_table((namespace, name))
    created = catalog.create_table((namespace, name), schema=table.schema, properties=properties or {})
    created.append(table)
    return created


class RunnerLauncher:
    def __init__(self, artifacts, catalog):
        self.artifacts = Path(artifacts)
        self.catalog = catalog
        self.started = {}
        self.killed = []
        self.hold = False

    def handler(self, request):
        path = request.url.path
        if request.method == "POST" and path == "/runs":
            body = json.loads(request.content)
            work = self.artifacts / body["id"]
            work.mkdir(parents=True, exist_ok=True)
            with tarfile.open(fileobj=io.BytesIO(base64.b64decode(body["archive"]))) as tar:
                tar.extractall(work, filter="data")
            job = json.loads((work / "job.json").read_text())
            self.started[body["id"]] = {"token": body["token"], "timeout": body["timeout"], "job": job}
            if not self.hold:
                self.execute(body["id"], body["token"])
            return httpx.Response(202, json={"id": body["id"], "state": "running"})
        if request.method == "GET" and path.endswith("/logs"):
            id = path.split("/")[2]
            log = self.artifacts / id / "out" / "run.log"
            return httpx.Response(200, text=log.read_text() if log.exists() else "")
        if request.method == "GET" and path.startswith("/runs/"):
            id = path.split("/")[2]
            if self.hold and id not in self.killed:
                return httpx.Response(200, json={"state": "running"})
            if id in self.killed:
                return httpx.Response(200, json={"state": "finished", "exitCode": 137, "timedOut": False})
            return httpx.Response(200, json={"state": "finished", "exitCode": self.started[id]["exit"],
                                             "timedOut": False})
        if request.method == "DELETE" and path.endswith("/artifacts"):
            import shutil

            target = self.artifacts / path.split("/")[2]
            if not target.exists():
                return httpx.Response(404, json={"error": "No artifacts."})
            shutil.rmtree(target)
            return httpx.Response(200, json={"removed": True})
        if request.method == "DELETE":
            self.killed.append(path.split("/")[2])
            return httpx.Response(200, json={"cancelled": True})
        return httpx.Response(404, json={"error": "unknown"})

    def execute(self, id, token):
        entrypoint.WORK = self.artifacts / id
        os.environ["ML_TOKEN"] = token
        self.started[id]["exit"] = entrypoint.main(catalogs=lambda warehouse: self.catalog)
