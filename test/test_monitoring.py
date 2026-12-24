import asyncio
import time
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from server import app as portal_app
from server import monitoring
from server.models import ServiceError
from server.monitoring import Monitor, bucket_usage, container_usage


def test_infrastructure_requires_portal_session(portal, monkeypatch):
    monkeypatch.delenv("MONITOR_URL", raising=False)
    response = portal.client.get("/api/infrastructure")
    assert response.status_code == 503
    assert "not configured" in response.json()["error"]
    portal.client.cookies.clear()
    assert portal.client.get("/api/infrastructure").status_code == 401


@pytest.mark.parametrize("upstream_status", [200, 401, 500])
def test_portal_proxies_only_authenticated_snapshots(portal, monkeypatch, upstream_status):
    monkeypatch.setenv("MONITOR_URL", "http://collector")
    client_type = httpx.AsyncClient

    def upstream(request):
        assert request.url.path == "/snapshot"
        assert request.headers["x-monitor-token"]
        return httpx.Response(
            upstream_status,
            json={"services": {"status": "collecting"}}
            if upstream_status == 200
            else {"error": "upstream-private-secret"},
        )

    monkeypatch.setattr(
        portal_app.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(upstream))
    )
    response = portal.client.get("/api/infrastructure")
    assert response.status_code == (200 if upstream_status == 200 else 503)
    assert "upstream-private-secret" not in response.text


def test_collector_endpoint_requires_secret(monkeypatch):
    secret = "monitor-secret-at-least-16"
    monkeypatch.setenv("PORTAL_PASSWORD", secret)
    collector = Mock()
    collector.snapshot.return_value = {"services": {"status": "collecting"}}
    monkeypatch.setattr(monitoring, "Monitor", lambda env: collector)
    client = TestClient(monitoring.create_monitor_app())
    assert client.get("/snapshot").status_code == 401
    assert client.get("/snapshot", headers={"X-Monitor-Token": "wrong"}).status_code == 401
    response = client.get("/snapshot", headers={"X-Monitor-Token": secret})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert secret not in response.text
    assert client.get("/docs").status_code == 404


def test_container_cpu_memory_and_missing_samples():
    sample = {
        "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
        "precpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 1000},
        "memory_stats": {"usage": 1024, "limit": 4096, "stats": {"inactive_file": 256}},
    }
    assert container_usage(sample) == {"cpuPercent": 40.0, "memoryBytes": 768, "memoryLimitBytes": 4096}
    sample["cpu_stats"]["cpu_usage"]["total_usage"] = 10
    assert container_usage(sample)["cpuPercent"] is None  # counter reset
    assert container_usage({}) == {"cpuPercent": None, "memoryBytes": None, "memoryLimitBytes": None}


def test_bucket_scan_paginates_and_rejects_incomplete_totals():
    storage = Mock()
    storage.call.side_effect = [
        {"Contents": [{"Size": 10}], "IsTruncated": True, "NextContinuationToken": "next"},
        {"Contents": [{"Size": 20}, {"Size": 30}]},
    ]
    assert bucket_usage(storage, "bucket", time.monotonic() + 10) == {"bytes": 60, "objects": 3}
    assert storage.call.call_args.kwargs["ContinuationToken"] == "next"
    storage.call.side_effect = None
    storage.call.return_value = {"Contents": [{"Size": 10}], "IsTruncated": True}
    with pytest.raises(ValueError):
        bucket_usage(storage, "bucket", time.monotonic() + 10)
    with pytest.raises(TimeoutError):
        bucket_usage(storage, "bucket", time.monotonic() - 1)
    storage.call.return_value = {"IsTruncated": True, "NextContinuationToken": "next"}
    with pytest.raises(TimeoutError):
        bucket_usage(storage, "bucket", time.monotonic() + 10, max_pages=1)


def test_failed_bucket_does_not_make_partial_total_look_complete():
    monitor = Monitor.__new__(Monitor)
    monitor.provider = Mock()
    monitor.provider.list_databases.return_value = [
        {"name": "first", "bucket": "one", "team": "team"},
        {"name": "second", "bucket": "two", "team": "team"},
    ]
    monitor.provider.storage.call.side_effect = [{"Contents": [{"Size": 42}]}, ServiceError(503, "secret")]
    result = monitor.storage()
    assert result["bytes"] is None and result["objects"] is None
    assert result["complete"] is False
    assert result["buckets"][0]["bytes"] == 42
    assert result["buckets"][1]["status"] == "unavailable"
    assert "secret" not in str(result)


def test_failed_source_preserves_last_successful_timestamp(monkeypatch):
    monitor = Monitor.__new__(Monitor)
    monitor.samples = {"disk": {"status": "online", "updatedAt": "old", "data": {"freeBytes": 42}}}

    async def stop(interval):
        raise asyncio.CancelledError

    monkeypatch.setattr(monitoring.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(monitor.poll("disk", Mock(side_effect=RuntimeError("secret")), 15))
    assert monitor.samples["disk"]["updatedAt"] == "old"
    assert monitor.samples["disk"]["data"]["freeBytes"] == 42
    assert monitor.samples["disk"]["status"] == "unavailable"
    assert "secret" not in str(monitor.snapshot())


def test_probe_history_is_bounded_and_http_errors_are_failures():
    monitor = Monitor.__new__(Monitor)
    monitor.env, monitor.history = {}, {}
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        monitor.http = client
        for _ in range(65):
            results = monitor.services()
    for service in results:
        assert service["status"] == "offline"
        assert service["samples"] == 60
        assert len(service["history"]) == 60
        assert service["availabilityPercent"] == 0
        assert service["latencyMs"] is None


def test_containers_include_labelled_extension_stacks_once():
    monitor = Monitor({"MONITOR_PROJECTS": "iceberg-platform"})
    platform = {"Id": "a", "Names": ["/iceberg-platform-bridge-1"], "State": "exited",
                "Labels": {"com.docker.compose.service": "bridge"}}
    extension = {"Id": "b", "Names": ["/iceberg-dbt-dbt-portal-1"], "State": "exited",
                 "Labels": {"com.docker.compose.service": "dbt-portal", "io.iceberg-platform.extension": "dbt"}}
    listings = {'{"label": ["com.docker.compose.project=iceberg-platform"]}': [platform],
                '{"label": ["io.iceberg-platform.extension"]}': [extension, platform]}

    def docker_get(path, **params):
        if path == "/containers/json":
            return listings[params["filters"]]
        return {"RestartCount": 0, "State": {"StartedAt": "2026-09-29T00:00:00Z"}}

    monitor.docker_get = docker_get
    rows = monitor.containers()
    assert [(r["name"], r["service"]) for r in rows] == [
        ("iceberg-dbt-dbt-portal-1", "dbt-portal"), ("iceberg-platform-bridge-1", "bridge")]


def stats(cpu, system, usage=1024):
    return {"cpu_stats": {"cpu_usage": {"total_usage": cpu}, "system_cpu_usage": system, "online_cpus": 4},
            "precpu_stats": {"cpu_usage": {"total_usage": 0}}, "memory_stats": {"usage": usage, "limit": 4096}}


def test_containers_wait_once_for_cpu_and_isolate_failures(monkeypatch):
    names = ["busy", "vanished", "slow", "restarted", "stopped", "unreadable", "paused"]
    listing = [{"Id": name, "Names": [f"/{name}"], "State": "paused" if name == "paused" else "running"}
               for name in names]
    missing, stopped = httpx.Response(404), {"cpu_stats": {"cpu_usage": {"total_usage": 0}}, "memory_stats": {}}
    samples = {
        "busy": [stats(200, 1000), stats(300, 2000, 2048)],
        "vanished": [stats(200, 1000), missing],
        "slow": [httpx.ReadTimeout("secret")],
        "restarted": [stats(200, 1000), stats(10, 2000)],
        "stopped": [stats(200, 1000), stopped],
        "unreadable": [stats(200, 1000), httpx.Response(200, text="secret")],
    }
    calls, sleeps = [], []

    def docker(request):
        path = request.url.path
        if path == "/containers/json":
            return httpx.Response(200, json=listing)
        name, action = path.split("/")[2:]
        if action == "json":
            return httpx.Response(200, json={"RestartCount": 0, "State": {"StartedAt": "2026-09-29T00:00:00Z"}})
        assert dict(request.url.params) == {"stream": "false", "one-shot": "true"}
        calls.append((name, len(sleeps)))
        reply = samples[name].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(monitoring.time, "sleep", sleeps.append)
    monitor = Monitor({"MONITOR_PROJECTS": "iceberg-platform"})
    monitor.docker = httpx.Client(transport=httpx.MockTransport(docker), base_url="http://docker")
    rows = {row["name"]: row for row in monitor.containers()}
    assert sleeps == [1]
    assert calls == [(name, 0) for name in names[:-1]] + [(name, 1) for name in names[:-1] if name != "slow"]
    assert (rows["busy"]["cpuPercent"], rows["busy"]["memoryBytes"]) == (40.0, 2048)
    assert {name for name, row in rows.items() if row["status"] == "unavailable"} == {"vanished", "slow", "unreadable"}
    assert rows["restarted"]["cpuPercent"] is None and rows["restarted"]["memoryBytes"] == 1024
    assert rows["stopped"]["cpuPercent"] is None and rows["stopped"]["memoryBytes"] is None
    assert "cpuPercent" not in rows["paused"]
    assert "secret" not in str(rows)
