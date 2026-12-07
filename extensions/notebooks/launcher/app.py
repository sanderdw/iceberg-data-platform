"""The launcher: the only part of the Notebooks extension with the Docker socket, or on Kubernetes
the right to create Pods, PVCs and Secrets in the notebooks namespace (`LAUNCHER_BACKEND=kubernetes`).

It starts one pinned marimo runner image per notebook session, with fixed isolation flags, on a
per-session network that connects only the gateway (`workspace-gateway`), the platform's catalog
(`polaris`) and storage (`rustfs`), found by their Bridge role labels. The gateway can ask for
nothing else: no image, flag, mount or network choice.
"""

import json
import logging
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

import docker
from docker.errors import APIError, DockerException, NotFound
from docker.types import LogConfig
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from notebooks_portal.config import VERSION

EXTENSION_LABEL = "io.iceberg-platform.extension"
ROLE_LABEL = "io.iceberg-platform.role"
RUNTIME_LABEL = "io.iceberg-notebooks.runtime"
SESSION_LABEL = "io.iceberg-notebooks.session"
NOTEBOOK_ID = r"^[a-f0-9]{32}$"
FILESPACE_ID = r"^[a-f0-9]{32}$"
LOG = logging.getLogger(__name__)
PLATFORM_ALIASES = {"catalog": "polaris", "storage": "rustfs"}
# A session the gateway does not track is stopped only once it is this old, so a start in flight is never reaped.
RECONCILE_GRACE_SECONDS = 600


class StartNotebookInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=NOTEBOOK_ID)
    token: str = Field(min_length=16, max_length=256, repr=False)
    filespace: str = Field(pattern=FILESPACE_ID)
    database: str = Field(min_length=1, max_length=128)
    databaseName: str = Field(default="", max_length=128)
    environment: str = Field(pattern=r"^(development|acceptance|production)$")
    namespace: list[str] = Field(default_factory=list, max_length=16)
    table: str = Field(default="", max_length=256)
    sharedObjects: list[dict[str, Any]] | None = None


class ReconcileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep: list[str] = Field(default_factory=list, max_length=1024)


def notebook_environment(data: StartNotebookInput, gateway_port: int = 3016) -> dict[str, str]:
    """The notebook container's environment: in-network addresses and the gateway's token endpoint, no credential
    but the gateway token, which start.py moves to a private file before marimo starts."""
    return {
        "HOME": "/tmp/home",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": "/tmp/packages:/app",
        "MARIMO_UV_TARGET": "/tmp/packages",
        "MARIMO_SKIP_UPDATE_CHECK": "1",
        "MARIMO_BASE_URL": f"/workspaces/{data.id}",
        "MARIMO_GATEWAY_TOKEN": data.token,
        "ICEBERG_DATABASE": data.database,
        "ICEBERG_DATABASE_NAME": data.databaseName or data.database,
        "ICEBERG_ENVIRONMENT": data.environment,
        "ICEBERG_NAMESPACE": json.dumps(data.namespace),
        "ICEBERG_TABLE": data.table or "",
        **({"ICEBERG_SHARED_OBJECTS": json.dumps(data.sharedObjects)} if data.sharedObjects is not None else {}),
        "ICEBERG_SESSION_TOKEN_URL": f"http://workspace-gateway:{gateway_port}/internal/notebooks/{data.id}/token",
        "ICEBERG_CATALOG_URI": "http://polaris:8181/api/catalog",
        "ICEBERG_S3_ENDPOINT": "http://rustfs:9000",
    }


class LauncherError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class DockerLauncher:
    backend = "docker"

    def __init__(self, env, client=None):
        self.docker = client or docker.from_env(timeout=30)
        self.scope = env.get("NOTEBOOK_STACK_NAME", "iceberg-notebooks")
        self.image = env.get("RUNNER_IMAGE", f"iceberg-notebooks-runner:{VERSION}")
        self.extension = env.get("BRIDGE_EXTENSION_ID", "notebooks")
        self.gateway_port = int(env.get("GATEWAY_PORT", "3016"))
        self.limit = max(1, int(env.get("MAX_NOTEBOOKS", "8")))
        self.memory = env.get("NOTEBOOK_MEMORY", "2g")
        self.cpus = float(env.get("NOTEBOOK_CPUS", "2"))
        self.sessions: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def cleanup_network(self, network):
        try:
            network.reload()
            for container_id in network.attrs.get("Containers", {}):
                try:
                    network.disconnect(container_id, force=True)
                except NotFound:
                    pass
            network.remove()
        except NotFound:
            pass

    def recover(self):
        """Remove orphan notebook containers and networks from a previous run; team volumes persist."""
        filters = {"label": f"{RUNTIME_LABEL}={self.scope}"}
        for container in self.docker.containers.list(all=True, filters=filters):
            try:
                container.remove(force=True)
            except NotFound:
                pass
        for network in self.docker.networks.list(filters=filters):
            self.cleanup_network(network)
        with self.lock:
            self.sessions.clear()

    def platform_service(self, role: str):
        found = self.docker.containers.list(filters={"label": f"{ROLE_LABEL}={role}", "status": "running"})
        if not found:
            raise LauncherError(503, f"No running platform container has the label {ROLE_LABEL}={role}.")
        return found[0]

    def gateway_container(self):
        found = self.docker.containers.list(
            filters={"label": [f"{EXTENSION_LABEL}={self.extension}", f"{ROLE_LABEL}=gateway"], "status": "running"}
        )
        if not found:
            raise LauncherError(503, "No running Notebooks gateway container was found.")
        return found[0]

    def start(self, data: StartNotebookInput) -> dict[str, Any]:
        with self.lock:
            if data.id in self.sessions:
                raise LauncherError(409, "This notebook session already exists.")
            if len(self.sessions) >= self.limit:
                raise LauncherError(409, "All notebook slots are in use. Close a notebook first.")
            self.sessions[data.id] = {"state": "starting", "started": time.monotonic()}
        labels = {RUNTIME_LABEL: self.scope, EXTENSION_LABEL: self.extension, SESSION_LABEL: data.id}
        volume_name = f"{self.scope}-work-{data.filespace}"
        network = None
        container = None
        try:
            try:
                volume = self.docker.volumes.get(volume_name)
                if volume.attrs.get("Labels", {}).get(RUNTIME_LABEL) != self.scope:
                    raise LauncherError(409, "The notebook storage does not belong to this stack.")
            except NotFound:
                self.docker.volumes.create(volume_name, labels={RUNTIME_LABEL: self.scope})

            # Prefix with "z-" so Docker's alphabetical default-gateway selection never
            # hijacks the default route of nb-gateway, polaris, or rustfs away from iceberg-platform_default.
            network = self.docker.networks.create(f"z-{self.scope}-session-{data.id}", internal=False, labels=labels)
            network.connect(self.gateway_container(), aliases=["workspace-gateway"])
            for role, alias in PLATFORM_ALIASES.items():
                network.connect(self.platform_service(role), aliases=[alias])

            container = self.docker.containers.run(
                self.image,
                detach=True,
                name=f"{self.scope}-marimo-{data.id}",
                labels={
                    **labels,
                    "com.docker.compose.project": self.scope,
                    "com.docker.compose.service": "notebook",
                    "com.docker.compose.oneoff": "True",
                },
                network=network.name,
                user="10001:10001",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=self.memory,
                nano_cpus=int(self.cpus * 1_000_000_000),
                pids_limit=256,
                volumes={volume_name: {"bind": "/work", "mode": "rw"}},
                tmpfs={"/tmp": "rw,nosuid,nodev,size=256m,mode=1777"},
                log_config=LogConfig(type="none"),
                environment=notebook_environment(data, self.gateway_port),
            )
            container.reload()
            ip = container.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]
            if not ip:
                raise LauncherError(503, "Notebook container did not receive an address.")
            upstream = f"http://{ip}:2718"
            with self.lock:
                if data.id not in self.sessions:
                    raise LauncherError(409, "This notebook session was stopped while it started.")
                self.sessions[data.id].update(
                    {"state": "running", "container": container, "network": network, "upstream": upstream}
                )
            return {"id": data.id, "upstream": upstream}
        except Exception:
            if container is not None:
                try:
                    container.remove(force=True)
                except DockerException:
                    pass
            if network is not None:
                self.cleanup_network(network)
            with self.lock:
                self.sessions.pop(data.id, None)
            raise

    def alive(self, id: str) -> bool:
        with self.lock:
            entry = self.sessions.get(id)
        if not entry or "container" not in entry:
            return False
        try:
            entry["container"].reload()
            return entry["container"].status == "running"
        except DockerException:
            return False

    def stop(self, id: str) -> bool:
        with self.lock:
            entry = self.sessions.pop(id, None)
        if not entry:
            return False
        if "container" in entry:
            try:
                entry["container"].remove(force=True)
            except NotFound:
                pass
        if "network" in entry:
            try:
                self.cleanup_network(entry["network"])
            except NotFound:
                pass
        return True

    def reconcile(self, keep: set[str]) -> list[str]:
        """Stop running sessions that are dead or not in `keep` (after a grace), remove labelled containers this
        launcher does not know; returns the ids in `keep` that are alive."""
        now = time.monotonic()
        with self.lock:
            entries = dict(self.sessions)
        for id, entry in entries.items():
            if entry["state"] != "running":
                continue
            if (id in keep and not self.alive(id)) or (
                id not in keep and entry["started"] <= now - RECONCILE_GRACE_SECONDS
            ):
                LOG.info("Stopping notebook %s: %s", id[:8], "gone" if id in keep else "not tracked")
                self.stop(id)
        filters = {"label": f"{RUNTIME_LABEL}={self.scope}"}
        for container in self.docker.containers.list(all=True, filters=filters):
            if not self.known(container.labels.get(SESSION_LABEL)):
                LOG.info("Removing untracked notebook container %s", container.name)
                try:
                    container.remove(force=True)
                except NotFound:
                    pass
        for network in self.docker.networks.list(filters=filters):
            if not self.known((network.attrs.get("Labels") or {}).get(SESSION_LABEL)):
                self.cleanup_network(network)
        return [id for id in keep if self.alive(id)]

    def known(self, id: str | None) -> bool:
        with self.lock:
            return id in self.sessions

    def close(self):
        for id in list(self.sessions):
            try:
                self.stop(id)
            except (APIError, DockerException):
                pass
        self.docker.close()


def create_app(launcher=None, env=None):
    env = os.environ if env is None else env
    token = env.get("LAUNCHER_TOKEN", "")
    if len(token) < 32:
        raise RuntimeError("LAUNCHER_TOKEN must be at least 32 characters.")
    if launcher is None and env.get("LAUNCHER_BACKEND", "docker") == "kubernetes":
        from launcher.kubernetes import KubernetesLauncher

        launcher = KubernetesLauncher(env)
    launcher = launcher or DockerLauncher(env)

    @asynccontextmanager
    async def lifespan(app):
        launcher.recover()
        try:
            yield
        finally:
            launcher.close()

    app = FastAPI(title="notebooks launcher", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path != "/health" and not secrets.compare_digest(
            request.headers.get("x-launcher-token", ""), token
        ):
            return JSONResponse({"error": "Launcher token required."}, status_code=401)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "ok", "backend": getattr(launcher, "backend", "docker")}

    @app.post("/recover")
    def recover():
        launcher.recover()
        return {"recovered": True}

    @app.post("/notebooks", status_code=201)
    def start(data: StartNotebookInput):
        try:
            return launcher.start(data)
        except LauncherError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except DockerException as exc:
            LOG.error("Notebook %s could not start: %s", data.id, exc)
            return JSONResponse(
                {"error": "Marimo could not start. Check the notebook runner image and try again."},
                status_code=503,
            )

    @app.post("/reconcile")
    def reconcile(data: ReconcileInput):
        try:
            return {"alive": launcher.reconcile(set(data.keep))}
        except LauncherError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except DockerException as exc:
            LOG.error("Reconciliation failed: %s", exc)
            return JSONResponse({"error": "The notebook runtimes could not be listed."}, status_code=502)

    @app.get("/notebooks/{id}")
    def status(id: str):
        return {"id": id, "alive": launcher.alive(id)}

    @app.delete("/notebooks/{id}")
    def stop(id: str):
        try:
            stopped = launcher.stop(id)
        except LauncherError as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except DockerException as exc:
            LOG.error("Notebook %s could not stop: %s", id, exc)
            return JSONResponse({"error": "The notebook container could not be stopped."}, status_code=502)
        return {"stopped": stopped}

    return app
