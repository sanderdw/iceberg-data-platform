"""Launch isolated marimo editors as Kubernetes pods in a dedicated notebooks namespace.

The notebooks namespace holds only notebook pods, their storage (one ReadWriteOnce PVC per team
and environment) and their own Secrets: creating pods there grants nothing else. ExternalName
Services named polaris, rustfs and workspace-gateway point at the platform and gateway, so
notebooks see the same addresses as on Docker; a NetworkPolicy in the chart replaces the
per-session Docker network.
"""

import re
import threading
import time
from typing import Any

from launcher.app import (
    EXTENSION_LABEL,
    RECONCILE_GRACE_SECONDS,
    RUNTIME_LABEL,
    SESSION_LABEL,
    LauncherError,
    StartNotebookInput,
    notebook_environment,
)
from launcher.kube import Kube, KubeError
from notebooks_portal.config import VERSION

FILESPACE_LABEL = "io.iceberg-notebooks.filespace"


def quantity(value: str) -> str:
    """Docker memory sizes (2g, 512m) as Kubernetes quantities (2Gi, 512Mi)."""
    match = re.fullmatch(r"(\d+)([kmg]?)b?", value.strip().lower())
    if not match:
        return value
    number, unit = match.groups()
    return number + {"k": "Ki", "m": "Mi", "g": "Gi", "": ""}[unit]


class KubernetesLauncher:
    backend = "kubernetes"

    def __init__(self, env, kube=None):
        self.kube = kube or Kube()
        self.scope = env.get("NOTEBOOK_STACK_NAME", "iceberg-notebooks")
        self.image = env.get("RUNNER_IMAGE", f"iceberg-notebooks-runner:{VERSION}")
        self.namespace = env["NOTEBOOK_NAMESPACE"]
        self.extension = env.get("BRIDGE_EXTENSION_ID", "notebooks")
        self.gateway_port = int(env.get("GATEWAY_PORT", "3016"))
        self.limit = max(1, int(env.get("MAX_NOTEBOOKS", "8")))
        self.memory = quantity(env.get("NOTEBOOK_MEMORY", "2g"))
        self.memory_request = quantity(env.get("NOTEBOOK_MEMORY_REQUEST", "512m"))
        self.storage = env.get("NOTEBOOK_STORAGE", "5Gi")
        self.storage_class = env.get("NOTEBOOK_STORAGE_CLASS") or None
        self.pull_policy = env.get("NOTEBOOK_PULL_POLICY", "IfNotPresent")
        self.pull_secrets = [name.strip() for name in env.get("NOTEBOOK_PULL_SECRETS", "").split(",") if name.strip()]
        # The gateway waits this long plus a margin for an answer; set both from the same value.
        self.start_seconds = int(env.get("NOTEBOOK_START_SECONDS", "60"))
        self.sessions: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def labels(self, **extra) -> dict[str, str]:
        return {RUNTIME_LABEL: self.scope, EXTENSION_LABEL: self.extension, **extra}

    def path(self, kind: str, name: str = "") -> str:
        return f"/api/v1/namespaces/{self.namespace}/{kind}" + (f"/{name}" if name else "")

    def recover(self):
        """Remove orphan notebook pods and secrets; team PVCs persist."""
        selector = f"{RUNTIME_LABEL}={self.scope}"
        try:
            self.kube.delete_collection(self.path("pods"), selector)
            self.kube.delete_collection(self.path("secrets"), selector)
        except KubeError as exc:
            raise LauncherError(503, str(exc)) from exc
        with self.lock:
            self.sessions.clear()

    def ensure_storage(self, key: str) -> str:
        name = f"{self.scope}-work-{key}"
        claim = self.kube.get(self.path("persistentvolumeclaims", name), missing_ok=True)
        if claim is None:
            spec: dict[str, Any] = {
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": self.storage}},
            }
            if self.storage_class:
                spec["storageClassName"] = self.storage_class
            self.kube.create(
                self.path("persistentvolumeclaims"),
                {"metadata": {"name": name, "labels": self.labels(**{FILESPACE_LABEL: key})}, "spec": spec},
            )
        elif claim["metadata"].get("labels", {}).get(RUNTIME_LABEL) != self.scope:
            raise LauncherError(409, "The notebook storage does not belong to this stack.")
        return name

    def pod_spec(self, id: str, key: str, claim: str, secret: str) -> dict[str, Any]:
        labels = self.labels(
            **{
                FILESPACE_LABEL: key,
                SESSION_LABEL: id,
                "app.kubernetes.io/name": "iceberg-notebooks",
                "app.kubernetes.io/component": "notebook",
            }
        )
        return {
            "metadata": {"name": f"{self.scope}-marimo-{id}", "labels": labels},
            "spec": {
                "restartPolicy": "Never",
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "terminationGracePeriodSeconds": 5,
                "imagePullSecrets": [{"name": name} for name in self.pull_secrets],
                "securityContext": {
                    "runAsUser": 10001,
                    "runAsGroup": 10001,
                    "fsGroup": 10001,
                    "runAsNonRoot": True,
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "affinity": {
                    "podAffinity": {
                        "requiredDuringSchedulingIgnoredDuringExecution": [
                            {
                                "labelSelector": {"matchLabels": {FILESPACE_LABEL: key}},
                                "topologyKey": "kubernetes.io/hostname",
                            }
                        ]
                    }
                },
                "containers": [
                    {
                        "name": "marimo",
                        "image": self.image,
                        "imagePullPolicy": self.pull_policy,
                        "ports": [{"containerPort": 2718, "name": "marimo"}],
                        "envFrom": [{"secretRef": {"name": secret}}],
                        "resources": {
                            "limits": {"memory": self.memory, "cpu": "2"},
                            "requests": {"memory": self.memory_request, "cpu": "100m"},
                        },
                        "securityContext": {
                            "readOnlyRootFilesystem": True,
                            "allowPrivilegeEscalation": False,
                            "capabilities": {"drop": ["ALL"]},
                        },
                        "volumeMounts": [
                            {"name": "work", "mountPath": "/work"},
                            {"name": "tmp", "mountPath": "/tmp"},
                        ],
                    }
                ],
                "volumes": [
                    {"name": "work", "persistentVolumeClaim": {"claimName": claim}},
                    {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "256Mi"}},
                ],
            },
        }

    def start(self, data: StartNotebookInput) -> dict[str, Any]:
        with self.lock:
            if data.id in self.sessions:
                raise LauncherError(409, "This notebook session already exists.")
            if len(self.sessions) >= self.limit:
                raise LauncherError(409, "All notebook slots are in use. Close a notebook first.")
            self.sessions[data.id] = {"state": "starting", "started": time.monotonic()}
        name = f"{self.scope}-marimo-{data.id}"
        try:
            claim = self.ensure_storage(data.filespace)
            self.kube.create(
                self.path("secrets"),
                {
                    "metadata": {"name": name, "labels": self.labels(**{SESSION_LABEL: data.id})},
                    "type": "Opaque",
                    "stringData": notebook_environment(data, self.gateway_port),
                },
            )
            pod = self.kube.create(self.path("pods"), self.pod_spec(data.id, data.filespace, claim, name))
            self.kube.patch(
                self.path("secrets", name),
                {
                    "metadata": {
                        "ownerReferences": [
                            {"apiVersion": "v1", "kind": "Pod", "name": name, "uid": pod["metadata"]["uid"]}
                        ]
                    }
                },
            )
            ip = self.wait_for_ip(name)
            upstream = f"http://{ip}:2718"
            with self.lock:
                if data.id not in self.sessions:
                    raise LauncherError(409, "This notebook session was stopped while it started.")
                self.sessions[data.id].update({"state": "running", "pod": name, "upstream": upstream})
            return {"id": data.id, "upstream": upstream}
        except KubeError as exc:
            self.remove(name)
            with self.lock:
                self.sessions.pop(data.id, None)
            raise LauncherError(503, str(exc)) from exc
        except Exception:
            self.remove(name)
            with self.lock:
                self.sessions.pop(data.id, None)
            raise

    def wait_for_ip(self, name: str) -> str:
        deadline = time.monotonic() + self.start_seconds
        while time.monotonic() < deadline:
            pod = self.kube.get(self.path("pods", name), missing_ok=True) or {}
            status = pod.get("status", {})
            if status.get("podIP"):
                return status["podIP"]
            if status.get("phase") in ("Failed", "Succeeded") or not pod:
                break
            time.sleep(0.5)
        raise LauncherError(503, "Marimo could not start. Check the notebook image and try again.")

    def alive(self, id: str) -> bool:
        with self.lock:
            entry = self.sessions.get(id)
        if not entry or "pod" not in entry:
            return False
        try:
            pod = self.kube.get(self.path("pods", entry["pod"]), missing_ok=True) or {}
            return pod.get("status", {}).get("phase") in ("Pending", "Running")
        except KubeError:
            return False

    def remove(self, name: str):
        try:
            self.kube.delete(self.path("pods", name), grace_seconds=0)
            self.kube.delete(self.path("secrets", name))
        except KubeError:
            pass

    def stop(self, id: str) -> bool:
        with self.lock:
            entry = self.sessions.pop(id, None)
        if not entry or "pod" not in entry:
            return False
        try:
            self.kube.delete(self.path("pods", entry["pod"]), grace_seconds=0)
            self.kube.delete(self.path("secrets", entry["pod"]))
        except KubeError as exc:
            raise LauncherError(502, str(exc)) from exc
        return True

    def reconcile(self, keep: set[str]) -> list[str]:
        """Stop running sessions that are dead or not in `keep` (after a grace), delete labelled pods this launcher
        does not know; returns the ids in `keep` that are alive."""
        now = time.monotonic()
        with self.lock:
            entries = dict(self.sessions)
        try:
            for id, entry in entries.items():
                if entry["state"] != "running":
                    continue
                if (id in keep and not self.alive(id)) or (
                    id not in keep and entry["started"] <= now - RECONCILE_GRACE_SECONDS
                ):
                    self.stop(id)
            for pod in self.kube.list(self.path("pods"), f"{RUNTIME_LABEL}={self.scope}"):
                id = pod["metadata"].get("labels", {}).get(SESSION_LABEL)
                with self.lock:
                    known = id in self.sessions
                if not known:
                    self.remove(pod["metadata"]["name"])
        except KubeError as exc:
            raise LauncherError(503, str(exc)) from exc
        return [id for id in keep if self.alive(id)]

    def close(self):
        for id in list(self.sessions):
            try:
                self.stop(id)
            except LauncherError:
                pass
        self.kube.close()
