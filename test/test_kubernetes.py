"""The Kubernetes backends: API client, monitor rows and the realm-only setup."""

import json

import httpx
import pytest

from scripts.setup import write_realm
from server.kube import Kube, KubeError
from server.monitoring import pod_rows, quantity


def test_kube_client_reads_the_rotating_token_and_follows_pages(tmp_path):
    token = tmp_path / "token"
    seen = []

    def api(request):
        seen.append((request.headers["authorization"], dict(request.url.params)))
        if request.url.params.get("continue") == "next":
            return httpx.Response(200, json={"items": [{"n": 2}], "metadata": {}})
        if request.url.path.endswith("/missing"):
            return httpx.Response(404, json={"reason": "NotFound"})
        if request.url.path.endswith("/forbidden"):
            return httpx.Response(403, json={"reason": "Forbidden"})
        return httpx.Response(200, json={"items": [{"n": 1}], "metadata": {"continue": "next"}})

    kube = Kube("https://api", token_file=token, transport=httpx.MockTransport(api))
    token.write_text("first\n")
    assert kube.list("/api/v1/pods", "a=b") == [{"n": 1}, {"n": 2}]
    assert seen[0] == ("Bearer first", {"limit": "500", "labelSelector": "a=b"})
    token.write_text("rotated")
    assert kube.get("/api/v1/missing", missing_ok=True) is None
    assert seen[-1][0] == "Bearer rotated"
    with pytest.raises(KubeError, match="403: Forbidden"):
        kube.get("/api/v1/forbidden")


def test_monitor_rows_from_pods_and_metrics():
    assert quantity("250m") == 0.25 and quantity("512Mi") == 512 * 2**20 and quantity("1500000n") == 0.0015
    assert quantity("83672Ki") == 83672 * 2**10 and quantity("2") == 2
    pods = [{
        "metadata": {"name": "polaris-abc", "namespace": "iceberg",
                     "labels": {"app.kubernetes.io/component": "polaris"}},
        "spec": {"containers": [{"name": "polaris", "resources": {"limits": {"memory": "1Gi"}}}]},
        "status": {"phase": "Running", "containerStatuses": [
            {"name": "polaris", "restartCount": 2, "state": {"running": {"startedAt": "2026-10-17T10:00:00Z"}}}]},
    }]
    metrics = [{"metadata": {"name": "polaris-abc", "namespace": "iceberg"},
                "containers": [{"name": "polaris", "usage": {"cpu": "125m", "memory": "300Mi"}}]}]
    row, = pod_rows(pods, metrics)
    assert row == {"name": "polaris-abc", "state": "running", "service": "polaris", "restarts": 2,
                   "startedAt": "2026-10-17T10:00:00Z", "cpuPercent": 12.5, "memoryBytes": 300 * 2**20,
                   "memoryLimitBytes": 2**30, "status": "online"}
    # Without metrics-server the pod is still listed.
    assert pod_rows(pods, [])[0]["cpuPercent"] is None


def test_realm_only_setup_uses_the_given_origins(tmp_path):
    target = tmp_path / "import" / "iceberg-realm.json"
    write_realm(target, {"PORTAL_ORIGIN": "https://admin.example.com", "USER_ORIGIN": "https://users.example.com"})
    realm = json.loads(target.read_text())
    clients = {c["clientId"]: c for c in realm["clients"]}
    assert clients["iceberg-admin"]["redirectUris"] == ["https://admin.example.com/auth/callback"]
    assert clients["iceberg-users"]["webOrigins"] == ["https://users.example.com"]
    assert clients["iceberg-admin"]["secret"] == "${OIDC_PORTAL_SECRET}"
    assert realm["users"][0]["username"] == "platform-admin"
    assert "${PLATFORM_ADMIN_PASSWORD}" in json.dumps(realm["users"])
