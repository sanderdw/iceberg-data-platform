"""The public artifact must preserve source and reject accidental private additions."""

import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile

import pytest

from scripts.release import (
    ROOT,
    build,
    build_install,
    check,
    conversationalbi_bundle,
    dbt_bundle,
    ingestion_bundle,
    installer_source,
    local_secrets,
    maintenance_bundle,
    notebooks_bundle,
    release_channel,
    release_files,
    replication_bundle,
)
from server import agent_workspace

# Most tests here copy the source tree and build archives with Docker Compose.
pytestmark = pytest.mark.slow


def test_local_secrets_ignores_only_the_public_telemetry_example(tmp_path):
    env = tmp_path / ".env"
    secret = secrets.token_hex(24)
    env.write_text((ROOT / ".env.example").read_text() + f"\n# OTEL_EXPORTER_OTLP_HEADERS=Authorization={secret}\n")
    values = local_secrets([env], words=("HEADERS",))
    assert "Authorization=<API key>" not in values
    assert f"Authorization={secret}" in values


@pytest.fixture
def release_tree(tmp_path):
    root = tmp_path / "source"
    for path in release_files():
        target = root / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    # The installation bundle also carries Conversational BI's compose file and setup.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py"):
        target = root / "extensions/conversationalbi" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/conversationalbi" / name, target)
    # And the dbt extension's compose file, setup, agent skill and terminal script.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/dbt-platform/SKILL.md",
                 "dbt_portal/client/iceberg_dbt.py"):
        target = root / "extensions/dbt" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/dbt" / name, target)
    # And the Ingestion extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/ingestion/SKILL.md"):
        target = root / "extensions/ingestion" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/ingestion" / name, target)
    # And the Replication extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/replication/SKILL.md"):
        target = root / "extensions/replication" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/replication" / name, target)
    # And the Maintenance extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/maintenance/SKILL.md"):
        target = root / "extensions/maintenance" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/maintenance" / name, target)
    # And the Evaluations extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/agent-evaluations/SKILL.md"):
        target = root / "extensions/evaluations" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/evaluations" / name, target)
    # And the Machine Learning extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/ml/SKILL.md"):
        target = root / "extensions/ml" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/ml" / name, target)
    # And the Notebooks extension's compose file, setup and agent skill.
    for name in ("pyproject.toml", "compose.yaml", "scripts/setup.py", "skills/notebooks/SKILL.md"):
        target = root / "extensions/notebooks" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "extensions/notebooks" / name, target)
    return root


def test_notebooks_bundle_uses_its_published_images(release_tree):
    version, files = notebooks_bundle(release_tree)
    compose = files["notebooks/compose.yaml"].decode()
    assert compose.count(f"image: ghcr.io/sanderdw/iceberg-notebooks:{version}\n") == 2
    assert f"image: ghcr.io/sanderdw/iceberg-notebooks-runner:{version}\n" in compose
    assert f"RUNNER_IMAGE: ${{RUNNER_IMAGE:-ghcr.io/sanderdw/iceberg-notebooks-runner:{version}}}" in compose
    assert "build:" not in compose and "context:" not in compose
    assert files["notebooks/scripts/setup.py"] == (
        release_tree / "extensions/notebooks/scripts/setup.py").read_bytes()
    assert files[".agents/skills/notebooks/SKILL.md"] == (
        release_tree / "extensions/notebooks/skills/notebooks/SKILL.md").read_bytes()
    assert ":preview-1" in notebooks_bundle(release_tree, "preview-1")[1]["notebooks/compose.yaml"].decode()


def test_ml_bundle_uses_its_published_images(release_tree):
    from scripts.release import ml_bundle

    version, files = ml_bundle(release_tree)
    compose = files["ml/compose.yaml"].decode()
    for image in ("iceberg-ml", "iceberg-ml-runtime"):
        assert f"image: ghcr.io/sanderdw/{image}:{version}\n" in compose
    assert f"ghcr.io/sanderdw/iceberg-ml-runner:{version}" in compose
    assert "build:" not in compose and "context:" not in compose
    assert files[".agents/skills/machine-learning/SKILL.md"] == (release_tree / "extensions/ml/skills/ml/SKILL.md").read_bytes()
    assert ":preview-1" in ml_bundle(release_tree, "preview-1")[1]["ml/compose.yaml"].decode()


def test_evaluations_bundle_uses_its_published_image(release_tree):
    from scripts.release import evaluations_bundle

    version, files = evaluations_bundle(release_tree)
    compose = files["evaluations/compose.yaml"].decode()
    assert f"image: ghcr.io/sanderdw/iceberg-evaluations:{version}\n" in compose and "build:" not in compose
    assert ".agents/skills/agent-evaluations/SKILL.md" in files
    assert "preview-1" in evaluations_bundle(release_tree, "preview-1")[1]["evaluations/compose.yaml"].decode()


def test_conversationalbi_bundle_uses_its_published_images(release_tree):
    version, files = conversationalbi_bundle(release_tree)
    compose = files["conversationalbi/compose.yaml"].decode()
    assert f"image: ghcr.io/sanderdw/iceberg-conversationalbi:{version}\n" in compose
    assert f"image: ghcr.io/sanderdw/iceberg-conversationalbi-runtime:{version}\n" in compose
    assert "build:" not in compose
    assert "env_file: [llm.env, .env.bridge]" in compose
    assert files["conversationalbi/scripts/setup.py"] == (
        release_tree / "extensions/conversationalbi/scripts/setup.py").read_bytes()


def test_a_preview_bundle_uses_the_conversationalbi_images_of_its_build(release_tree):
    files = conversationalbi_bundle(release_tree, "branch-12-1")[1]
    compose = files["conversationalbi/compose.yaml"].decode()
    assert "image: ghcr.io/sanderdw/iceberg-conversationalbi:branch-12-1\n" in compose
    assert "image: ghcr.io/sanderdw/iceberg-conversationalbi-runtime:branch-12-1\n" in compose
    with pytest.raises(ValueError, match="Invalid Conversational BI image tag"):
        conversationalbi_bundle(release_tree, "x;rm -rf /")


def test_conversationalbi_bundle_needs_the_versioned_images(release_tree):
    compose = release_tree / "extensions/conversationalbi/compose.yaml"
    compose.write_text(compose.read_text().replace("iceberg-conversationalbi:0", "iceberg-conversationalbi:9"))
    with pytest.raises(ValueError, match="must use iceberg-conversationalbi:"):
        conversationalbi_bundle(release_tree)


@pytest.mark.parametrize("env_file", [".env", ".env.bridge", "llm.env"])
def test_conversationalbi_credentials_never_reach_the_bundle(release_tree, env_file):
    secret = secrets.token_hex(24)
    (release_tree / "extensions/conversationalbi" / env_file).write_text(f"ANTHROPIC_API_KEY={secret}\n")
    setup = release_tree / "extensions/conversationalbi/scripts/setup.py"
    setup.write_text(setup.read_text() + f"# {secret}\n")
    with pytest.raises(ValueError, match="bundled conversationalbi/scripts/setup.py"):
        build_install(release_tree)


def test_dbt_bundle_uses_its_published_images(release_tree):
    version, files = dbt_bundle(release_tree)
    compose = files["dbt/compose.yaml"].decode()
    assert compose.count(f"image: ghcr.io/sanderdw/iceberg-dbt:{version}\n") == 2
    assert f"image: ghcr.io/sanderdw/iceberg-dbt-runner:{version}\n" in compose
    # The launcher starts runs from the published runner image, not a locally built one.
    assert f"RUNNER_IMAGE: ${{RUNNER_IMAGE:-ghcr.io/sanderdw/iceberg-dbt-runner:{version}}}" in compose
    assert "build:" not in compose and "context:" not in compose
    assert files["dbt/scripts/setup.py"] == (release_tree / "extensions/dbt/scripts/setup.py").read_bytes()
    assert files["dbt/iceberg_dbt.py"] == (release_tree / "extensions/dbt/dbt_portal/client/iceberg_dbt.py").read_bytes()
    assert files[".agents/skills/dbt-platform/SKILL.md"] == (
        release_tree / "extensions/dbt/skills/dbt-platform/SKILL.md").read_bytes()


def test_a_preview_bundle_uses_the_dbt_images_of_its_build(release_tree):
    compose = dbt_bundle(release_tree, "branch-12-1")[1]["dbt/compose.yaml"].decode()
    assert compose.count(":branch-12-1") == 4 and ":0." not in compose
    with pytest.raises(ValueError, match="Invalid dbt image tag"):
        dbt_bundle(release_tree, "x;rm -rf /")


def test_dbt_bundle_needs_the_versioned_images(release_tree):
    compose = release_tree / "extensions/dbt/compose.yaml"
    compose.write_text(compose.read_text().replace("iceberg-dbt-runner:0", "iceberg-dbt-runner:9", 1))
    with pytest.raises(ValueError, match="must use"):
        dbt_bundle(release_tree)


@pytest.mark.parametrize("env_file", [".env", ".env.bridge"])
def test_dbt_credentials_never_reach_the_bundle(release_tree, env_file):
    secret = secrets.token_hex(24)
    (release_tree / "extensions/dbt" / env_file).write_text(f"LAUNCHER_TOKEN={secret}\n")
    setup = release_tree / "extensions/dbt/scripts/setup.py"
    setup.write_text(setup.read_text() + f"# {secret}\n")
    with pytest.raises(ValueError, match="bundled dbt/scripts/setup.py"):
        build_install(release_tree)


def test_ingestion_bundle_uses_its_published_images(release_tree):
    version, files = ingestion_bundle(release_tree)
    compose = files["ingestion/compose.yaml"].decode()
    assert compose.count(f"image: ghcr.io/sanderdw/iceberg-ingestion:{version}\n") == 2
    assert f"image: ghcr.io/sanderdw/iceberg-ingestion-runner:{version}\n" in compose
    assert f"RUNNER_IMAGE: ${{RUNNER_IMAGE:-ghcr.io/sanderdw/iceberg-ingestion-runner:{version}}}" in compose
    assert "build:" not in compose and "context:" not in compose
    assert files["ingestion/scripts/setup.py"] == (release_tree / "extensions/ingestion/scripts/setup.py").read_bytes()
    assert files[".agents/skills/ingestion/SKILL.md"] == (
        release_tree / "extensions/ingestion/skills/ingestion/SKILL.md").read_bytes()


def test_replication_bundle_uses_its_published_images(release_tree):
    version, files = replication_bundle(release_tree)
    compose = files["replication/compose.yaml"].decode()
    assert compose.count(f"image: ghcr.io/sanderdw/iceberg-replication:{version}\n") == 2
    assert f"RUNNER_IMAGE: ${{RUNNER_IMAGE:-ghcr.io/sanderdw/iceberg-replication-runner:{version}}}" in compose
    assert "build:" not in compose
    assert files[".agents/skills/replication/SKILL.md"] == (
        release_tree / "extensions/replication/skills/replication/SKILL.md").read_bytes()


def test_a_preview_bundle_uses_the_ingestion_images_of_its_build(release_tree):
    compose = ingestion_bundle(release_tree, "branch-12-1")[1]["ingestion/compose.yaml"].decode()
    assert compose.count(":branch-12-1") == 4 and ":0." not in compose
    with pytest.raises(ValueError, match="Invalid ingestion image tag"):
        ingestion_bundle(release_tree, "x;rm -rf /")


def test_ingestion_bundle_needs_the_versioned_images(release_tree):
    compose = release_tree / "extensions/ingestion/compose.yaml"
    compose.write_text(compose.read_text().replace("iceberg-ingestion-runner:0", "iceberg-ingestion-runner:9", 1))
    with pytest.raises(ValueError, match="must use"):
        ingestion_bundle(release_tree)


@pytest.mark.parametrize("env_file", [".env", ".env.bridge"])
@pytest.mark.parametrize("key", ["LAUNCHER_TOKEN", "ING_SECRET_KEY"])
def test_ingestion_credentials_never_reach_the_bundle(release_tree, env_file, key):
    secret = secrets.token_hex(24)
    (release_tree / "extensions/ingestion" / env_file).write_text(f"{key}={secret}\n")
    setup = release_tree / "extensions/ingestion/scripts/setup.py"
    setup.write_text(setup.read_text() + f"# {secret}\n")
    with pytest.raises(ValueError, match="bundled ingestion/scripts/setup.py"):
        build_install(release_tree)


def test_maintenance_bundle_uses_its_published_images(release_tree):
    version, files = maintenance_bundle(release_tree)
    compose = files["maintenance/compose.yaml"].decode()
    assert compose.count(f"image: ghcr.io/sanderdw/iceberg-maintenance:{version}\n") == 2
    assert f"image: ghcr.io/sanderdw/iceberg-maintenance-runner:{version}\n" in compose
    assert f"RUNNER_IMAGE: ${{RUNNER_IMAGE:-ghcr.io/sanderdw/iceberg-maintenance-runner:{version}}}" in compose
    # Its runner builds from its own directory (build: context: runner): gone like any other build section.
    assert "build:" not in compose and "context:" not in compose
    assert files["maintenance/scripts/setup.py"] == (
        release_tree / "extensions/maintenance/scripts/setup.py").read_bytes()
    assert files[".agents/skills/maintenance/SKILL.md"] == (
        release_tree / "extensions/maintenance/skills/maintenance/SKILL.md").read_bytes()


def test_a_preview_bundle_uses_the_maintenance_images_of_its_build(release_tree):
    compose = maintenance_bundle(release_tree, "branch-12-1")[1]["maintenance/compose.yaml"].decode()
    version = maintenance_bundle(release_tree)[0]
    assert compose.count(":branch-12-1") == 4 and f":{version}" not in compose
    with pytest.raises(ValueError, match="Invalid maintenance image tag"):
        maintenance_bundle(release_tree, "x;rm -rf /")


def test_maintenance_bundle_needs_the_versioned_images(release_tree):
    compose = release_tree / "extensions/maintenance/compose.yaml"
    compose.write_text(compose.read_text().replace("iceberg-maintenance-runner:0", "iceberg-maintenance-runner:9", 1))
    with pytest.raises(ValueError, match="must use"):
        maintenance_bundle(release_tree)


@pytest.mark.parametrize("env_file", [".env", ".env.bridge"])
@pytest.mark.parametrize("key", ["LAUNCHER_TOKEN", "BRIDGE_CLIENT_SECRET"])
def test_maintenance_credentials_never_reach_the_bundle(release_tree, env_file, key):
    secret = secrets.token_hex(24)
    (release_tree / "extensions/maintenance" / env_file).write_text(f"{key}={secret}\n")
    setup = release_tree / "extensions/maintenance/scripts/setup.py"
    setup.write_text(setup.read_text() + f"# {secret}\n")
    with pytest.raises(ValueError, match="bundled maintenance/scripts/setup.py"):
        build_install(release_tree)


def test_source_archive_is_reproducible_and_excludes_local_state(release_tree):
    (release_tree / ".env").write_text("LOCAL_PASSWORD=" + secrets.token_hex(24))
    (release_tree / ".venv").mkdir()
    (release_tree / ".venv" / "private.txt").write_text("private data")
    nested_environment = release_tree / "user_portal" / "reporting" / ".venv"
    nested_environment.mkdir(parents=True)
    (nested_environment / ".lock").write_text("local environment lock")
    (nested_environment / "private.py").write_text("private local environment content")
    local_only = release_tree / "docs" / "local_only"
    local_only.mkdir()
    (local_only / "LAN.md").write_text("Private notes for 192.168" + ".1.20 in /home" + "/someone/")
    (local_only / "diagram.drawio").write_text("<mxfile/>")
    first = build(release_tree)
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    second = build(release_tree)
    assert hashlib.sha256(second.read_bytes()).hexdigest() == digest
    with tarfile.open(first) as archive:
        members = archive.getnames()
        assert any(name.endswith("/.env.example") for name in members)
        assert any(name.endswith("/GLOSSARY.md") for name in members)
        assert any(name.endswith("/LICENSE") for name in members)
        assert any(name.endswith("/user_portal/sql/executor.py") for name in members)
        pgadmin = next(name for name in members if name.endswith("/pgadmin/servers.json"))
        assert archive.extractfile(pgadmin).read() == (release_tree / "pgadmin" / "servers.json").read_bytes()
        screenshot = next(name for name in members if name.endswith("/docs/portal.png"))
        assert archive.extractfile(screenshot).read() == (release_tree / "docs" / "portal.png").read_bytes()
        assert not any(name.endswith("/.env") or "/.venv/" in name or "/dist/" in name for name in members)
        assert not any("/docs/local_only/" in name for name in members)


@pytest.mark.parametrize("env_file", [".env", ".env.private"])
def test_known_local_secret_in_public_source_is_rejected(release_tree, env_file):
    secret = secrets.token_hex(24)
    (release_tree / env_file).write_text("LOCAL_PASSWORD=" + secret)
    (release_tree / "server" / "accidental.py").write_text("credential = " + repr(secret))
    with pytest.raises(ValueError, match="Local credential") as exc:
        check(release_tree)
    assert secret not in str(exc.value)


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose is required to render the bundle")
@pytest.mark.parametrize("extension,key", [
    ("conversationalbi", "ANTHROPIC_API_KEY"), ("dbt", "LAUNCHER_TOKEN"), ("ingestion", "ING_SECRET_KEY"),
    ("maintenance", "LAUNCHER_TOKEN"), ("replication", "REP_SECRET_KEY"), ("replication", "LAUNCHER_TOKEN"),
    ("evaluations", "LAUNCHER_TOKEN"), ("ml", "LAUNCHER_TOKEN"), ("notebooks", "LAUNCHER_TOKEN"),
])
def test_install_bundle_refuses_an_extensions_local_secret(release_tree, extension, key):
    secret = secrets.token_hex(24)
    folder = release_tree / "extensions" / extension
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".env").write_text(f"{key}={secret}\n")
    (folder / "compose.yaml").write_text((folder / "compose.yaml").read_text() + f"# {secret}\n")
    with pytest.raises(ValueError, match="Local credential") as exc:
        build_install(release_tree)
    assert secret not in str(exc.value)


def test_symlink_and_unexpected_private_file_are_rejected(release_tree, tmp_path):
    private = release_tree / "user_portal" / "key.json"
    private.write_text("{}")
    with pytest.raises(ValueError, match="Unexpected file"):
        check(release_tree)
    private.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    (release_tree / "docs" / "linked.md").symlink_to(outside)
    with pytest.raises(ValueError, match="Symlinks"):
        check(release_tree)


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose is required to render the bundle")
@pytest.mark.parametrize("tag,image_tag", [
    ("latest", "latest"), ("keycloak-123-1", "keycloak-123-1"), ("v0.2.1", "0.2.1"),
])
def test_install_bundle_pins_the_release_and_image_tags(release_tree, tag, image_tag):
    bundle = build_install(release_tree, release_tag=tag, image_tag=image_tag)
    with tarfile.open(bundle) as archive:
        files = {name.split("/", 1)[1]: archive.extractfile(name).read() for name in archive.getnames()}
    admin = json.loads(files["compose.yaml"])
    users = json.loads(files["compose.users.yaml"])
    assert users["services"]["sql-worker"]["image"] == users["services"]["users"]["image"]
    assert users["services"]["users"]["image"] == f"ghcr.io/sanderdw/iceberg-data-platform-users:{image_tag}"
    for model in (admin, users):
        for service in model["services"].values():
            if service["image"].startswith("ghcr.io/sanderdw/"):
                assert service["image"].endswith(":" + image_tag)
    for filename in ("install.sh", "install.ps1"):
        assert files[filename] == (bundle.parent / filename).read_bytes()
        assert files[filename] == installer_source(release_tree, filename, tag, image_tag)
        if tag == "latest":
            assert files[filename] == (release_tree / filename).read_bytes()
        else:
            assert b":latest" not in files[filename]
            assert tag.encode() in files[filename]
            assert f"iceberg-data-platform-portal:{image_tag}".encode() in files[filename]


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker Compose is required to render the bundle")
def test_install_bundle_is_portable_and_excludes_secrets(release_tree):
    # One channel; test_install_bundle_pins_the_release_and_image_tags covers the others.
    tag, image_tag = "v0.2.1", "0.2.1"
    secret = secrets.token_hex(24)
    (release_tree / ".env").write_text(f"PORTAL_PASSWORD={secret}\n")
    source = build(release_tree)
    bundle = build_install(release_tree, release_tag=tag, image_tag=image_tag)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert hashlib.sha256(build_install(release_tree, release_tag=tag, image_tag=image_tag).read_bytes()).hexdigest() == digest
    with tarfile.open(bundle) as archive:
        files = {name.split("/", 1)[1]: archive.extractfile(name).read() for name in archive.getnames()}
    assert ".env" not in files
    assert "scripts/setup.py" in files
    assert files["scripts/mcp_quality.py"] == (release_tree / "scripts/mcp_quality.py").read_bytes()
    assert {"conversationalbi/compose.yaml", "conversationalbi/scripts/setup.py"} <= set(files)
    assert {"dbt/compose.yaml", "dbt/scripts/setup.py", ".agents/skills/dbt-platform/SKILL.md"} <= set(files)
    assert b"Read `.agents/skills/dbt-platform/SKILL.md`" in files[".claude/skills/dbt-platform/SKILL.md"]
    assert {"ingestion/compose.yaml", "ingestion/scripts/setup.py", ".agents/skills/ingestion/SKILL.md"} <= set(files)
    assert b"Read `.agents/skills/ingestion/SKILL.md`" in files[".claude/skills/ingestion/SKILL.md"]
    assert {"maintenance/compose.yaml", "maintenance/scripts/setup.py", ".agents/skills/maintenance/SKILL.md"} <= set(files)
    assert b"Read `.agents/skills/maintenance/SKILL.md`" in files[".claude/skills/maintenance/SKILL.md"]
    assert {"notebooks/compose.yaml", "notebooks/scripts/setup.py", ".agents/skills/notebooks/SKILL.md"} <= set(files)
    assert b"Read `.agents/skills/notebooks/SKILL.md`" in files[".claude/skills/notebooks/SKILL.md"]
    assert "pgadmin/servers.json" in files
    assert files["iceberg_connect.py"] == (release_tree / "user_portal/client/iceberg_connect.py").read_bytes()
    assert files["AGENTS.md"] == agent_workspace.agents_md(
        (release_tree / "user_portal/client/AGENTS.md").read_text(), "installation").encode()
    assert b"{{PORTAL}}" not in files["AGENTS.md"] and b"<!--" not in files["AGENTS.md"]
    assert files["CLAUDE.md"] == b"@AGENTS.md\n"
    skills = sorted(path.relative_to(release_tree).as_posix()
                    for path in (release_tree / ".agents/skills").rglob("*") if path.is_file())
    assert {".agents/skills/quick-share/SKILL.md", ".agents/skills/quick-share/assets/Caddyfile",
            ".agents/skills/demo-company/SKILL.md", ".agents/skills/demo-company/references/retail.md",
            ".agents/skills/semantic-model/SKILL.md", ".agents/skills/semantic-model/scripts/semantic_model.py"} <= set(skills)
    assert all(files[name] == (release_tree / name).read_bytes() for name in skills)
    # Claude Code finds each skill through a pointer with the same name and description.
    for skill in ("quick-share", "demo-company", "semantic-model"):
        pointer = files[f".claude/skills/{skill}/SKILL.md"].decode()
        original = (release_tree / f".agents/skills/{skill}/SKILL.md").read_text()
        assert pointer.split("---\n", 2)[1] == original.split("---\n", 2)[1]
        assert f"Read `.agents/skills/{skill}/SKILL.md` and follow it." in pointer
    for content in files.values():
        assert secret.encode() not in content
        assert str(release_tree).encode() not in content
    admin = json.loads(files["compose.yaml"])
    users = json.loads(files["compose.users.yaml"])
    assert "compose.keycloak.yaml" not in files
    assert "users" not in admin["services"]
    assert "keycloak" not in users["services"]
    assert admin["services"]["polaris"]["environment"]["POLARIS_AUTHENTICATION_TYPE"] == "mixed"
    assert admin["services"]["keycloak-bootstrap"]["image"] == admin["services"]["portal"]["image"]
    assert admin["name"] == "iceberg-platform"
    assert users["name"] == "iceberg-workspaces"
    for model in (admin, users):
        assert all("build" not in service for service in model["services"].values())
    assert admin["services"]["portal"]["image"] == admin["services"]["monitor"]["image"]
    assert admin["services"]["portal"]["environment"]["PORTAL_PASSWORD"] == "${PORTAL_PASSWORD}"
    mounts = admin["services"]["pgadmin"]["volumes"]
    assert any(mount.get("source") == "./pgadmin/servers.json" for mount in mounts)
    checksums = (bundle.parent / "SHA256SUMS").read_text()
    for path in (source, bundle, bundle.parent / "install.sh", bundle.parent / "install.ps1"):
        assert f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" in checksums
    # Resolve the distributed configuration only after generating its private env.
    # In particular, the realm import must remain a bind mount through rendering.
    installed = release_tree.parent / "installed"
    for name, content in files.items():
        target = installed / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    subprocess.run([sys.executable, str(installed / "scripts/setup.py")], check=True)
    resolved = []
    for filename, expected in (("compose.yaml", "iceberg-platform"), ("compose.users.yaml", "iceberg-workspaces")):
        result = subprocess.check_output(["docker", "compose", "--env-file", str(installed / ".env"),
                                          "-f", str(installed / filename), "config", "--format", "json"])
        model = json.loads(result)
        assert model["name"] == expected
        resolved.append(model)
    platform_model, workspace_model = resolved
    # Conversational BI as the installer adds it: registered, set up, and its compose file resolved
    # from the installation directory with the env file next to it.
    subprocess.run([sys.executable, str(installed / "scripts/setup.py"), "--extension", "conversationalbi",
                    "--origin", "http://localhost:3007", "--handshake", str(installed / "conversationalbi/.env.bridge")],
                   check=True, capture_output=True)
    subprocess.run([sys.executable, str(installed / "conversationalbi/scripts/setup.py")], check=True,
                   env={"PATH": os.environ["PATH"], "LLM_MODEL": "anthropic:claude-sonnet-5-5",
                        "ANTHROPIC_API_KEY": "a" * 20}, stdin=subprocess.DEVNULL, capture_output=True)
    cbi = json.loads(subprocess.check_output(["docker", "compose", "-f", "conversationalbi/compose.yaml", "config",
                                              "--format", "json"], cwd=installed))
    gateway = cbi["services"]["cbi-gateway"]
    assert gateway["image"].startswith("ghcr.io/sanderdw/iceberg-conversationalbi:")
    assert gateway["environment"]["LLM_MODEL"] == "anthropic:claude-sonnet-5-5"
    assert gateway["environment"]["RUNTIME_KEY"] == cbi["services"]["cbi-runtime"]["environment"]["RUNTIME_KEY"]
    assert "ANTHROPIC_API_KEY" not in cbi["services"]["cbi-runtime"]["environment"]
    assert cbi["networks"]["platform"]["name"] == platform_model["networks"]["default"]["name"]
    # The dbt extension the same way.
    subprocess.run([sys.executable, str(installed / "scripts/setup.py"), "--extension", "dbt",
                    "--origin", "http://localhost:3004", "--handshake", str(installed / "dbt/.env.bridge")],
                   check=True, capture_output=True)
    subprocess.run([sys.executable, str(installed / "dbt/scripts/setup.py")], check=True, capture_output=True)
    dbt = json.loads(subprocess.check_output(["docker", "compose", "-f", "dbt/compose.yaml", "--profile", "images",
                                              "config", "--format", "json"], cwd=installed))
    assert dbt["services"]["dbt-portal"]["image"].startswith("ghcr.io/sanderdw/iceberg-dbt:")
    assert dbt["services"]["runner-image"]["image"] == dbt["services"]["dbt-launcher"]["environment"]["RUNNER_IMAGE"]
    assert dbt["services"]["dbt-portal"]["environment"]["LAUNCHER_TOKEN"] == (
        dbt["services"]["dbt-launcher"]["environment"]["LAUNCHER_TOKEN"])
    assert dbt["networks"]["platform"]["name"] == platform_model["networks"]["default"]["name"]
    # And Ingestion.
    subprocess.run([sys.executable, str(installed / "scripts/setup.py"), "--extension", "ingestion",
                    "--origin", "http://localhost:3008", "--handshake", str(installed / "ingestion/.env.bridge")],
                   check=True, capture_output=True)
    subprocess.run([sys.executable, str(installed / "ingestion/scripts/setup.py")], check=True, capture_output=True)
    ing = json.loads(subprocess.check_output(["docker", "compose", "-f", "ingestion/compose.yaml", "--profile",
                                              "images", "config", "--format", "json"], cwd=installed))
    assert ing["services"]["ing-gateway"]["image"].startswith("ghcr.io/sanderdw/iceberg-ingestion:")
    assert ing["services"]["runner-image"]["image"] == ing["services"]["ing-launcher"]["environment"]["RUNNER_IMAGE"]
    assert ing["services"]["ing-gateway"]["environment"]["LAUNCHER_TOKEN"] == (
        ing["services"]["ing-launcher"]["environment"]["LAUNCHER_TOKEN"])
    assert ing["services"]["ing-gateway"]["environment"]["ING_SECRET_KEY"]
    assert ing["networks"]["platform"]["name"] == platform_model["networks"]["default"]["name"]
    # And Maintenance.
    subprocess.run([sys.executable, str(installed / "scripts/setup.py"), "--extension", "maintenance",
                    "--origin", "http://localhost:3013", "--handshake", str(installed / "maintenance/.env.bridge")],
                   check=True, capture_output=True)
    subprocess.run([sys.executable, str(installed / "maintenance/scripts/setup.py")], check=True, capture_output=True)
    mnt = json.loads(subprocess.check_output(["docker", "compose", "-f", "maintenance/compose.yaml", "--profile",
                                              "images", "config", "--format", "json"], cwd=installed))
    assert mnt["services"]["mnt-gateway"]["image"].startswith("ghcr.io/sanderdw/iceberg-maintenance:")
    assert mnt["services"]["runner-image"]["image"] == mnt["services"]["mnt-launcher"]["environment"]["RUNNER_IMAGE"]
    assert mnt["services"]["mnt-gateway"]["environment"]["LAUNCHER_TOKEN"] == (
        mnt["services"]["mnt-launcher"]["environment"]["LAUNCHER_TOKEN"])
    assert mnt["services"]["mnt-gateway"]["ports"][0]["published"] == "3013"
    assert mnt["networks"]["platform"]["name"] == platform_model["networks"]["default"]["name"]
    # And Notebooks.
    subprocess.run([sys.executable, str(installed / "scripts/setup.py"), "--extension", "notebooks",
                    "--origin", "http://localhost:3016", "--handshake", str(installed / "notebooks/.env.bridge")],
                   check=True, capture_output=True)
    subprocess.run([sys.executable, str(installed / "notebooks/scripts/setup.py")], check=True, capture_output=True)
    nb = json.loads(subprocess.check_output(["docker", "compose", "-f", "notebooks/compose.yaml", "--profile",
                                             "images", "config", "--format", "json"], cwd=installed))
    assert nb["services"]["nb-gateway"]["image"].startswith("ghcr.io/sanderdw/iceberg-notebooks:")
    assert nb["services"]["runner-image"]["image"] == nb["services"]["nb-launcher"]["environment"]["RUNNER_IMAGE"]
    assert nb["services"]["nb-gateway"]["environment"]["LAUNCHER_TOKEN"] == (
        nb["services"]["nb-launcher"]["environment"]["LAUNCHER_TOKEN"])
    assert nb["services"]["nb-gateway"]["ports"][0]["published"] == "3016"
    assert nb["networks"]["platform"]["name"] == platform_model["networks"]["default"]["name"]
    assert workspace_model["services"]["sql-worker"]["image"] == (
        f"ghcr.io/sanderdw/iceberg-data-platform-users:{image_tag}"
    )
    assert platform_model["networks"]["default"]["name"] == workspace_model["networks"]["catalog"]["name"]
    assert platform_model["volumes"]["keycloak-data"]["name"] == "iceberg-platform_keycloak-data"


@pytest.mark.parametrize("release_tag,image_tag", [
    ("keycloak-123-1", "latest"), ("latest", "keycloak-123-1"),
    ("bad;tag", "keycloak"), ("keycloak", "bad$(command)"),
])
def test_installer_rejects_mixed_channels_and_unsafe_tags(release_tag, image_tag):
    with pytest.raises(ValueError):
        installer_source(ROOT, "install.sh", release_tag, image_tag)


def test_release_channel_names_stable_and_branch_releases():
    stable = release_channel("refs/tags/v0.2.1", "0.2.1", "123", "1")
    assert stable == {"version": "0.2.1", "preview": "false", "release_tag": "v0.2.1", "image_tag": "0.2.1",
                      "entrypoint": "", "slug": "", "chart_version": "0.2.1"}
    branch = release_channel("refs/heads/keycloak", "0.2.1", "123", "1")
    assert branch == {"version": "0.2.1", "preview": "true", "release_tag": "keycloak-123-1",
                      "image_tag": "keycloak-123-1", "entrypoint": "keycloak-preview", "slug": "keycloak",
                      "chart_version": "0.2.1-keycloak-123-1"}
    nested = release_channel("refs/heads/feature/Foo_bar+x", "0.2.1", "123", "2")
    assert (nested["release_tag"], nested["entrypoint"]) == ("feature-foo_bar-x-123-2", "feature-foo_bar-x-preview")
    dotted = release_channel("refs/heads/release_0.09", "0.2.1", "123", "1")
    long_branch = release_channel("refs/heads/" + "a" * 59 + "/b", "0.2.1", "123", "1")
    assert long_branch["slug"] == "a" * 59
    for channel in (branch, nested, long_branch, dotted):
        # Every generated name must be accepted as an installer literal, and every chart version by Helm.
        installer_source(ROOT, "install.sh", channel["release_tag"], channel["image_tag"])
        assert re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-(0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(\.(0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*)?", channel["chart_version"])
    assert dotted["chart_version"] == "0.2.1-release-0-09-123-1"


@pytest.mark.parametrize("ref,version", [
    ("refs/tags/v9.9.9", "0.2.1"), ("refs/tags/keycloak-preview", "0.2.1"), ("refs/pull/1/merge", "0.2.1"),
    ("refs/heads/v2", "0.2.1"), ("refs/heads/V0.3.0-fixes", "0.2.1"), ("refs/heads/---", "0.2.1"),
    ("refs/heads/keycloak", "0.2.1-rc1"),
])
def test_release_channel_rejects_other_tags_and_unusable_branch_names(ref, version):
    with pytest.raises(ValueError):
        release_channel(ref, version, "123", "1")


@pytest.mark.parametrize("api_path", ["server/app.py", "user_portal/app.py"])
def test_api_version_must_match_the_project_version(release_tree, api_path):
    app = release_tree / api_path
    app.write_text(app.read_text().replace('version="', 'version="0.0.', 1))
    with pytest.raises(ValueError, match="API version"):
        check(release_tree)


def test_python_lockfile_project_version_must_match(release_tree):
    lock = release_tree / "uv.lock"
    lock.write_text(lock.read_text().replace('name = "iceberg-platform-portal"\nversion = "',
                                            'name = "iceberg-platform-portal"\nversion = "0.0.', 1))
    with pytest.raises(ValueError, match="uv.lock"):
        check(release_tree)


def test_npm_lockfile_root_package_version_must_match(release_tree):
    lock = release_tree / "package-lock.json"
    data = json.loads(lock.read_text())
    data["packages"][""]["version"] = "0.0.0"
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="npm lockfile"):
        check(release_tree)


def test_user_image_copies_all_modules_needed_to_import_the_gateway(tmp_path):
    # Reproduce the local COPY instructions without building an image or using the source checkout on sys.path.
    for line in (ROOT / "user_portal" / "Dockerfile").read_text().splitlines():
        if not line.startswith("COPY ") or line.startswith("COPY --from="):
            continue
        *sources, destination = shlex.split(line)[1:]
        target = tmp_path / destination
        target.mkdir(parents=True, exist_ok=True)
        for source in sources:
            path = ROOT / source
            if path.is_dir():
                shutil.copytree(path, target, dirs_exist_ok=True)
            else:
                shutil.copyfile(path, target / path.name)
    subprocess.run([sys.executable, "-c", """
from pathlib import Path
from user_portal import app
from server import validation
assert Path(app.__file__).is_relative_to(Path.cwd())
assert Path(validation.__file__).is_relative_to(Path.cwd())
"""], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}, check=True)


@pytest.mark.parametrize("name", ["Dockerfile", "user_portal/Dockerfile"])
def test_image_compiles_the_standard_library_and_all_application_code(name):
    lines = (ROOT / name).read_text().splitlines()
    compiled = [i for i, line in enumerate(lines) if line.startswith("RUN python -m compileall ")]
    assert len(compiled) == 2
    stdlib, application = (shlex.split(lines[i])[1:] for i in compiled)
    assert all("--invalidation-mode checked-hash" in lines[i] for i in compiled)
    assert stdlib[-1] == "/usr/local/lib/python3.*"
    copied = {shlex.split(line)[-1].removeprefix("./").split("/")[0]: i for i, line in enumerate(lines)
              if line.startswith("COPY ") and not line.startswith("COPY --from=")
              and any(source.endswith(".py") or any((ROOT / source).glob("*.py")) for source in shlex.split(line)[1:-1])}
    assert copied and copied.keys() == set(application[6:])
    assert max(copied.values()) < compiled[1] < lines.index("USER 10001:10001")
    # A failed compilation must fail the build, not ship a slow image.
    assert not any("||" in lines[i] for i in compiled)
