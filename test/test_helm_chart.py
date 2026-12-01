"""The Helm chart, rendered with `helm template` (skipped when helm is not installed)."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "deploy" / "helm" / "iceberg-data-platform"
HELM = shutil.which("helm") or (ROOT / ".local" / "bin" / "helm")
pytestmark = pytest.mark.skipif(not Path(HELM).exists(), reason="helm is not installed")


def render(*settings):
    command = [str(HELM), "template", "t", str(CHART), "-n", "iceberg", "--set", "baseDomain=example.com"]
    for setting in settings:
        command += ["--set", setting]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def env(docs, kind, name, container=None):
    resource = next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)
    spec = resource["spec"]["template"]["spec"]
    containers = spec.get("initContainers", []) + spec["containers"]
    found = next(c for c in containers if container in (None, c["name"]))
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in found["env"]}


EXTERNAL = ("postgres.external.enabled=true", "postgres.external.host=10.1.2.3",
            "postgres.external.existingSecret=pg", "postgres.external.polaris.database=catalog")


def test_bundled_postgres_is_the_default():
    docs = render()
    assert any(d["kind"] == "StatefulSet" and d["metadata"]["name"] == "postgres" for d in docs)
    polaris = env(docs, "Deployment", "polaris", "polaris")
    assert polaris["QUARKUS_DATASOURCE_JDBC_URL"].startswith("jdbc:postgresql://postgres:5432/polaris?")
    assert polaris["QUARKUS_DATASOURCE_PASSWORD"]["secretKeyRef"] == {"name": "iceberg-platform",
                                                                      "key": "POSTGRES_PASSWORD"}


def test_external_postgres_replaces_the_bundled_one():
    docs = render(*EXTERNAL)
    assert not any(d["metadata"]["name"] in ("postgres", "postgres-init") for d in docs)
    for container in ("bootstrap", "polaris"):
        polaris = env(docs, "Deployment", "polaris", container)
        assert polaris["QUARKUS_DATASOURCE_JDBC_URL"] == (
            "jdbc:postgresql://10.1.2.3:5432/catalog?currentSchema=public&sslmode=require")
        assert polaris["QUARKUS_DATASOURCE_PASSWORD"]["secretKeyRef"] == {"name": "pg", "key": "POLARIS_DB_PASSWORD"}
    keycloak = env(docs, "Deployment", "keycloak", "keycloak")
    assert keycloak["KC_DB_URL_HOST"] == "10.1.2.3" and keycloak["KC_DB_URL_PROPERTIES"] == "?sslmode=require"
    assert keycloak["KC_DB_PASSWORD"]["secretKeyRef"] == {"name": "pg", "key": "KEYCLOAK_DB_PASSWORD"}
    monitor = env(docs, "Deployment", "monitor")
    assert (monitor["PGHOST"], monitor["PGDATABASE"], monitor["PGSSLMODE"]) == ("10.1.2.3", "catalog", "require")
    assert not any(d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "postgres" for d in docs)


def test_external_postgres_needs_its_host_and_secret():
    with pytest.raises(RuntimeError, match="postgres.external needs host and existingSecret"):
        render("postgres.external.enabled=true", "postgres.external.host=10.1.2.3")


def test_isolated_namespaces_cannot_reach_sign_in_or_the_portals():
    docs = render()
    notebooks = next(d for d in docs if d["kind"] == "Namespace")
    assert notebooks["metadata"]["labels"]["io.iceberg-platform.isolated"] == "true"
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}
    for name in ("keycloak", "portal", "users"):
        allowed = policies[name]["ingress"][0]["from"]
        assert allowed[0]["namespaceSelector"]["matchExpressions"] == [
            {"key": "io.iceberg-platform.isolated", "operator": "DoesNotExist"}]
    # Only the user portal also takes notebooks, for their session token.
    assert len(policies["users"]["ingress"][0]["from"]) == 2 and len(policies["keycloak"]["ingress"][0]["from"]) == 1


def test_external_polaris_keeps_the_bridge_names_and_writes_the_official_values():
    docs = render("polaris.external.enabled=true", "imagePullSecrets[0].name=mirror")
    assert not any(d["kind"] == "Deployment" and d["metadata"]["name"] == "polaris" for d in docs)
    services = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Service"}
    for name in ("polaris", "polaris-control-plane"):
        assert services[name]["spec"]["selector"] == {"app.kubernetes.io/part-of": "iceberg-data-platform",
                                                      "app.kubernetes.io/component": "polaris"}
    job = next(d for d in docs if d["kind"] == "Job" and d["metadata"]["name"] == "polaris-bootstrap")
    assert job["metadata"]["annotations"]["helm.sh/hook-weight"] == "-5"
    assert job["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/component"] == "polaris-bootstrap"
    values = yaml.safe_load(next(d for d in docs if d["kind"] == "ConfigMap"
                                 and d["metadata"]["name"] == "iceberg-polaris-values")["data"]["values.yaml"])
    assert values["podLabels"]["app.kubernetes.io/component"] == "polaris"
    assert values["imagePullSecrets"] == ["mirror"]
    assert values["persistence"]["relationalJdbc"]["secret"]["name"] == "iceberg-polaris-db"
    assert values["advancedConfig"]["quarkus.oidc.token.issuer"] == "https://auth.example.com/realms/iceberg"
    database = next(d for d in docs if d["kind"] == "Secret" and d["metadata"]["name"] == "iceberg-polaris-db")
    assert database["stringData"]["jdbcUrl"].startswith("jdbc:postgresql://postgres:5432/polaris?")
    assert database["stringData"]["password"]


def test_opentelemetry_is_off_until_an_endpoint_is_set():
    docs = render()
    for name in ("portal", "bridge", "users", "monitor"):
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in env(docs, "Deployment", name)
    assert env(docs, "Deployment", "polaris", "polaris")["QUARKUS_OTEL_SDK_DISABLED"] == "true"

    # Polaris's traces are opt-in, as POLARIS_OTEL_DISABLED is in Compose.
    assert env(render("otel.endpoint=http://collector:4318"), "Deployment", "polaris",
               "polaris")["QUARKUS_OTEL_SDK_DISABLED"] == "true"
    docs = render("otel.endpoint=http://collector:4318", "otel.headersSecret=otel", "otel.polaris=true")
    for name in ("portal", "bridge", "users", "monitor"):
        found = env(docs, "Deployment", name)
        assert found["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector:4318"
        assert found["OTEL_EXPORTER_OTLP_HEADERS"] == {
            "secretKeyRef": {"name": "otel", "key": "OTEL_EXPORTER_OTLP_HEADERS"}}
    polaris = env(docs, "Deployment", "polaris", "polaris")
    assert polaris["QUARKUS_OTEL_SDK_DISABLED"] == "false"
    assert polaris["QUARKUS_OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector:4318"
    # The bootstrap is a one-off command: never traced.
    assert env(docs, "Deployment", "polaris", "bootstrap")["QUARKUS_OTEL_SDK_DISABLED"] == "true"


def test_each_extension_chart_finds_its_handshake():
    # The hosts the documentation registers; an extension chart reads iceberg-bridge-<id> (its bridgeSecret).
    hosts = {"dbt": "dbt", "ingestion": "ingest", "conversationalbi": "cbi", "evaluations": "eval",
             "maintenance": "maintain", "replication": "replicate", "ml": "ml"}
    charts = sorted((ROOT / "extensions").glob("*/deploy/helm/iceberg-*/values.yaml"))
    assert {path.parents[3].name for path in charts} == set(hosts)
    docs = render(*(f"extensions.{id}.host={host}" for id, host in hosts.items()))
    for path in charts:
        id = path.parents[3].name
        secret = next(d for d in docs if d["kind"] == "Secret"
                      and d["metadata"]["name"] == yaml.safe_load(path.read_text())["bridgeSecret"])
        assert secret["stringData"]["BRIDGE_EXTENSION_ID"] == id
        assert secret["stringData"]["EXTENSION_ORIGIN"] == f"https://{hosts[id]}.example.com"
    assert "maintenance=https://maintain.example.com" in env(docs, "Deployment", "portal")["PLATFORM_EXTENSIONS"]


def test_no_chart_writes_a_number_as_a_float():
    # Helm reads 2000000 as a float and `quote` prints it as "2e+06", which an int() setting refuses: pipe such
    # values through int64.
    import re

    charts = [CHART, *sorted((ROOT / "extensions").glob("*/deploy/helm/iceberg-*"))]
    for chart in charts:
        settings = ["--set", "baseDomain=example.com"] if chart == CHART else \
            ["--set", "ingress.host=x.example.com", "--set", "llm.model=test"]
        rendered = subprocess.run([str(HELM), "template", "t", str(chart), "-n", "iceberg", *settings],
                                  check=True, capture_output=True, text=True).stdout
        assert not re.search(r"\b\d+(\.\d+)?e\+\d+\b", rendered), chart.name
