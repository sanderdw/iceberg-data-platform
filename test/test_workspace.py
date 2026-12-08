"""A workspace on someone's computer gets the helper, AGENTS.md, the user skills and every MCP server."""

import json
import re
import tomllib
from io import StringIO
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from server import agent_workspace, extensions
from test.test_oidc import issuer  # noqa: F401 - fixture
from user_portal import workspace
from user_portal.app import create_app
from user_portal.client import iceberg_connect as helper
from user_portal.directory import UserDirectory

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://localhost:13000"
OPERATOR = {"demo-company", "quick-share", "kubernetes-install"}
PLATFORM_SKILLS = sorted(ROOT.glob(".agents/skills/*/SKILL.md"))
EXTENSION_SKILLS = sorted(ROOT.glob("extensions/*/skills/*/SKILL.md"))
REGISTERED = {"dbt": "https://dbt.example.com", "notebooks": "https://notebooks.example.com",
              "openmetadata": "https://openmetadata.example.com"}


@pytest.fixture
def portal(issuer, monkeypatch):  # noqa: F811 - pytest fixture
    monkeypatch.setenv("PLATFORM_EXTENSIONS", ",".join(f"{id}={url}" for id, url in REGISTERED.items()))
    oidc, _ = issuer
    with TestClient(create_app(UserDirectory({}), oidc=oidc)) as client:
        yield client


@pytest.mark.parametrize("skill", PLATFORM_SKILLS + EXTENSION_SKILLS, ids=lambda path: path.parent.name)
def test_every_skill_declares_who_it_is_for(skill):
    expected = "operator" if skill.parent.name in OPERATOR else "user"
    assert agent_workspace.audience(skill.read_text()) == expected


def test_audience_must_be_declared():
    with pytest.raises(ValueError, match="audience"):
        agent_workspace.audience("---\nname: x\ndescription: y\n---\n")
    with pytest.raises(ValueError, match="audience"):
        agent_workspace.audience("---\nname: x\nmetadata:\n  audience: everyone\n---\n")


@pytest.mark.parametrize("id", extensions.AGENT_SKILLS)
def test_each_extension_serves_the_skill_the_portal_names(id):
    name = extensions.AGENT_SKILLS[id]
    app = next(path for path in (ROOT / "extensions" / id).glob("*/app.py") if "\nSKILL = " in path.read_text())
    folder = re.search(r'SKILL = Path\(__file__\)\.resolve\(\)\.parent\.parent / "skills" / "([^"]+)" / "SKILL.md"',
                       app.read_text())[1]
    text = (ROOT / "extensions" / id / "skills" / folder / "SKILL.md").read_text()
    assert re.search(r"^name: (.+)$", agent_workspace.frontmatter(text), re.MULTILINE)[1] == name
    assert '@app.get("/workspace/SKILL.md", include_in_schema=False)' in app.read_text()
    dockerfile = (ROOT / "extensions" / id / "Dockerfile").read_text()
    assert "COPY skills ./skills\n" in dockerfile
    assert id in extensions.TEAM_ENVIRONMENTS


@pytest.mark.parametrize("skill", PLATFORM_SKILLS + EXTENSION_SKILLS, ids=lambda path: path.parent.name)
def test_the_helper_points_claude_code_at_skills_like_the_installer(skill):
    text = skill.read_text()
    assert helper.claude_pointer("x", text) == agent_workspace.claude_pointer("x", text)


def test_agents_md_differs_only_where_the_folder_kind_matters():
    source = workspace.AGENTS_MD.read_text()
    installation = agent_workspace.agents_md(source, "installation")
    remote = agent_workspace.agents_md(source, "workspace")
    for text in (installation, remote):
        assert "<!--" not in text
        assert "## 2. Use the MCP servers" in text and "## 4. Skills in this folder" in text
    assert "{{PORTAL}}" not in installation and "kubectl get ingress" in installation
    assert "{{PORTAL}}" in remote and "kubectl" not in remote and "`.codex/config.toml`" in remote


def test_the_portal_lists_the_workspace_for_its_own_addresses(portal):
    manifest = portal.get("/workspace.json").json()
    assert manifest["portal"] == ORIGIN
    assert manifest["mcp"] == [
        {"name": "iceberg-user", "url": f"{ORIGIN}/mcp", "clientId": "iceberg-user-mcp"},
        {"name": "iceberg-dbt", "url": "https://dbt.example.com/mcp", "clientId": "iceberg-dbt-mcp"},
        {"name": "iceberg-notebooks", "url": "https://notebooks.example.com/mcp", "clientId": "iceberg-notebooks-mcp"},
    ]
    files = {entry["path"]: entry for entry in manifest["files"]}
    assert files["iceberg_connect.py"]["url"] == f"{ORIGIN}/iceberg_connect.py"
    assert ".agents/skills/semantic-model/scripts/semantic_model.py" in files
    assert not any(path.startswith(f".agents/skills/{name}/") for path in files for name in OPERATOR)
    assert files[".agents/skills/dbt-platform/SKILL.md"] == {
        "path": ".agents/skills/dbt-platform/SKILL.md", "url": "https://dbt.example.com/workspace/SKILL.md",
        "extension": "dbt"}
    assert files["iceberg_dbt.py"]["url"] == "https://dbt.example.com/iceberg_dbt.py"
    assert ".agents/skills/notebooks/SKILL.md" in files and ".agents/skills/ingestion/SKILL.md" not in files
    # Every platform file is served; the extensions serve theirs.
    for entry in manifest["files"]:
        if entry["url"].startswith(ORIGIN):
            assert portal.get(entry["url"]).status_code == 200, entry["path"]


def test_workspace_agents_md_names_only_this_platforms_servers_and_skills(portal):
    text = portal.get("/workspace/AGENTS.md").text
    assert f"This folder is a workspace for the Iceberg Data Platform at {ORIGIN}" in text
    assert f"| `iceberg-user` | `{ORIGIN}/mcp` |" in text
    assert "| `iceberg-dbt` | `https://dbt.example.com/mcp` |" in text
    assert "`iceberg-admin`" not in text and "| `iceberg-ingestion` |" not in text
    assert "| `semantic-model` |" in text and "| `dbt-platform` |" in text and "| `notebooks` |" in text
    assert "| `ingestion` |" not in text and "| `demo-company` |" not in text and "| `quick-share` |" not in text
    assert "http://localhost:3002" not in text


@pytest.mark.parametrize("path", ["quick-share/SKILL.md", "semantic-model/../quick-share/SKILL.md",
                                  "semantic-model/missing.md", "semantic-model/%2e%2e/quick-share/SKILL.md"])
def test_only_user_skill_files_are_served(portal, path):
    assert portal.get(f"/workspace/skills/{path}").status_code == 404


def test_without_keycloak_there_is_no_workspace(issuer):  # noqa: F811 - pytest fixture
    with TestClient(create_app(UserDirectory({}))) as client:
        for path in ("/workspace.json", "/workspace/AGENTS.md", "/workspace/skills/semantic-model/SKILL.md"):
            assert client.get(path).status_code == 404


def test_init_sets_up_every_agent_and_skips_an_extension_that_is_down(portal, tmp_path, monkeypatch):
    monkeypatch.setattr(helper, "PORTAL", ORIGIN)
    out = StringIO()
    # The helper's own httpx, with the portal app behind it.
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        (reply := portal.get(str(request.url))).status_code, content=reply.content)))
    helper.workspace(tmp_path, login=False, http=http, out=out)
    # The extensions are not reachable in this test: the rest of the workspace is still set up.
    assert "Skipped .agents/skills/dbt-platform/SKILL.md: the dbt extension did not serve it." in out.getvalue()
    assert "Note: http://localhost:13000 is on localhost" in out.getvalue()
    assert f"ISSUER = {helper.ISSUER!r}" not in (tmp_path / "iceberg_connect.py").read_text()
    assert (tmp_path / "AGENTS.md").read_text().startswith(helper.MARK[0] + "\n# Working with the Iceberg Data Platform")
    assert (tmp_path / "CLAUDE.md").read_text() == f"{helper.MARK[0]}\n@AGENTS.md\n{helper.MARK[1]}\n"
    skill = tmp_path / ".agents/skills/semantic-model"
    assert (skill / "SKILL.md").read_bytes() == (ROOT / ".agents/skills/semantic-model/SKILL.md").read_bytes()
    assert (skill / "scripts/semantic_model.py").is_file()
    assert "Read `.agents/skills/semantic-model/SKILL.md`" in (tmp_path / ".claude/skills/semantic-model/SKILL.md").read_text()
    assert not (tmp_path / ".agents/skills/quick-share").exists()

    user = {"name": "iceberg-user", "url": f"{ORIGIN}/mcp", "client": "iceberg-user-mcp"}
    claude = json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]
    assert claude["iceberg-user"] == {"type": "http", "url": user["url"], "oauth": {"clientId": user["client"]}}
    assert set(claude) == {"iceberg-user", "iceberg-dbt", "iceberg-notebooks"}
    assert json.loads((tmp_path / ".vscode/mcp.json").read_text())["servers"]["iceberg-dbt"]["oauth"] == {
        "clientId": "iceberg-dbt-mcp"}
    assert json.loads((tmp_path / ".github/mcp.json").read_text())["mcpServers"]["iceberg-user"] == {
        "type": "http", "url": user["url"], "tools": ["*"], "oauthClientId": user["client"], "oauthPublicClient": True}
    opencode = json.loads((tmp_path / "opencode.json").read_text())
    assert opencode["$schema"] == "https://opencode.ai/config.json"
    assert opencode["mcp"]["servers"]["iceberg-user"]["oauth"]["scope"] == "openid profile offline_access"
    assert json.loads((tmp_path / ".agents/mcp_config.json").read_text())["mcpServers"]["iceberg-user"] == {
        "serverUrl": user["url"], "oauth": {"clientId": user["client"]}}
    codex = tomllib.loads((tmp_path / ".codex/config.toml").read_text())["mcp_servers"]
    assert codex["iceberg-user"] == {"url": user["url"], "scopes": ["openid", "profile", "offline_access"],
                                     "oauth": {"client_id": user["client"]}}
    state = json.loads((tmp_path / ".iceberg/workspace.json").read_text())
    assert state["portal"] == ORIGIN and state["mcp"] == ["iceberg-user", "iceberg-dbt", "iceberg-notebooks"]
    assert "AGENTS.md" not in state["files"] and ".claude/skills/semantic-model/SKILL.md" in state["files"]


def mock_platform(files, servers=("iceberg-user",), portal="https://users.example.com"):
    """A manifest and an http client that serves its files."""
    manifest = {"format": 1, "portal": portal,
                "files": [{"path": path, "url": f"{portal}/f/{path}"} for path in files],
                "mcp": [{"name": name, "url": f"{portal}/{name}/mcp", "clientId": f"{name}-mcp"} for name in servers]}
    http = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=files[request.url.path.removeprefix("/f/")])))
    return manifest, http


SKILL = b"---\nname: extra\ndescription: An extra skill.\nmetadata:\n  audience: user\n---\n\nBody.\n"


def test_update_keeps_your_changes_and_removes_what_the_platform_dropped(tmp_path):
    out = StringIO()
    files = {"AGENTS.md": b"# Platform\n", "tool.py": b"v1\n", ".agents/skills/extra/SKILL.md": SKILL}
    manifest, http = mock_platform(files, servers=("iceberg-user", "iceberg-dbt"))
    folder = helper.Workspace(tmp_path, http, out)
    folder.sync(manifest)
    (tmp_path / "tool.py").write_text("mine\n")
    (tmp_path / "AGENTS.md").write_text("# My notes\n\n" + (tmp_path / "AGENTS.md").read_text() + "\nMore notes.\n")
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "mine": {"type": "http", "url": "https://mine.example/mcp"}, "iceberg-dbt": {}}}))

    files = {"AGENTS.md": b"# Platform v2\n", "tool.py": b"v2\n"}
    manifest, http = mock_platform(files)
    helper.Workspace(tmp_path, http, out).sync(manifest)
    assert (tmp_path / "tool.py").read_text() == "mine\n"
    assert "Kept your changes to tool.py." in out.getvalue()
    assert (tmp_path / "AGENTS.md").read_text() == (
        f"# My notes\n\n{helper.MARK[0]}\n# Platform v2\n{helper.MARK[1]}\n\nMore notes.\n")
    # The extension's skill went away with the extension; its folders too.
    assert not (tmp_path / ".agents/skills").exists() and not (tmp_path / ".claude/skills/extra").exists()
    assert set(json.loads((tmp_path / ".mcp.json").read_text())["mcpServers"]) == {"mine", "iceberg-user"}
    codex = tomllib.loads((tmp_path / ".codex/config.toml").read_text())
    assert set(codex["mcp_servers"]) == {"iceberg-user"}

    helper.Workspace(tmp_path, http, out).sync(manifest, force=True)
    assert (tmp_path / "tool.py").read_text() == "v2\n"


def test_existing_agent_settings_are_merged_not_replaced(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('model = "gpt"\n')
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode/mcp.json").write_text("{\n  // a comment\n}\n")
    (tmp_path / "CLAUDE.md").write_text("Be brief.\n@AGENTS.md\n")
    out = StringIO()
    manifest, http = mock_platform({"AGENTS.md": b"# Platform\n"})
    helper.Workspace(tmp_path, http, out).sync(manifest, agents=("codex", "vscode"))
    codex = tomllib.loads((tmp_path / ".codex/config.toml").read_text())
    assert codex["model"] == "gpt" and set(codex["mcp_servers"]) == {"iceberg-user"}
    assert "Could not add the MCP servers to .vscode/mcp.json" in out.getvalue()
    assert (tmp_path / "CLAUDE.md").read_text() == "Be brief.\n@AGENTS.md\n"
    assert not (tmp_path / ".mcp.json").exists()


def test_a_workspace_belongs_to_one_platform(tmp_path):
    manifest, http = mock_platform({"AGENTS.md": b"# A\n"})
    helper.Workspace(tmp_path, http).sync(manifest)
    other, http = mock_platform({"AGENTS.md": b"# B\n"}, portal="https://other.example.com")
    with pytest.raises(ValueError, match="is a workspace for https://users.example.com"):
        helper.Workspace(tmp_path, http).sync(other)
    helper.Workspace(tmp_path, http).sync(other, force=True)
    assert "# B" in (tmp_path / "AGENTS.md").read_text()


@pytest.mark.parametrize("path", ["../outside.md", "/etc/passwd", ".git/config", ".iceberg/workspace.json",
                                  "a/../../b", "a\\b"])
def test_unsafe_file_names_are_refused(tmp_path, path):
    manifest, http = mock_platform({path: b"x"})
    with pytest.raises(ValueError, match="unsafe"):
        helper.Workspace(tmp_path, http).sync(manifest)


def test_update_needs_a_workspace_and_keeps_its_agents(tmp_path, monkeypatch):
    manifest, http = mock_platform({"AGENTS.md": b"# A\n"})
    monkeypatch.setattr(helper, "PORTAL", "https://users.example.com")
    routes = httpx.MockTransport(lambda request: httpx.Response(200, json=manifest) if request.url.path == "/workspace.json"
                                 else http._transport.handle_request(request))
    client = httpx.Client(transport=routes)
    with pytest.raises(ValueError, match="not a workspace yet"):
        helper.workspace(tmp_path, update=True, http=client, out=StringIO())
    helper.workspace(tmp_path, agents=("claude",), login=False, http=client, out=StringIO())
    helper.workspace(tmp_path, update=True, http=client, out=StringIO())
    assert json.loads((tmp_path / ".iceberg/workspace.json").read_text())["agents"] == ["claude"]
    assert not (tmp_path / "opencode.json").exists()
    with pytest.raises(ValueError, match="Unknown agent cursor"):
        helper.workspace(tmp_path, update=True, agents=("cursor",), http=client, out=StringIO())


def test_an_extension_that_is_down_during_an_update_keeps_its_skill(tmp_path):
    files = {"AGENTS.md": b"# A\n", ".agents/skills/extra/SKILL.md": SKILL}
    manifest, http = mock_platform(files)
    helper.Workspace(tmp_path, http).sync(manifest)
    manifest["files"][1]["extension"] = "extra"
    down = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(502) if "extra" in request.url.path else http._transport.handle_request(request)))
    out = StringIO()
    helper.Workspace(tmp_path, down, out).sync(manifest)
    assert "Skipped .agents/skills/extra/SKILL.md" in out.getvalue()
    assert (tmp_path / ".agents/skills/extra/SKILL.md").read_bytes() == SKILL
    assert (tmp_path / ".claude/skills/extra/SKILL.md").is_file()
    # Once it answers again, the skill is still the platform's to update.
    state = json.loads((tmp_path / ".iceberg/workspace.json").read_text())
    assert {".agents/skills/extra/SKILL.md", ".claude/skills/extra/SKILL.md"} <= set(state["files"])


def test_server_names_cannot_inject_settings(tmp_path):
    manifest, http = mock_platform({"AGENTS.md": b"# A\n"}, servers=('x]\nevil = "1',))
    with pytest.raises(ValueError, match="unsafe MCP server name"):
        helper.Workspace(tmp_path, http).sync(manifest)
