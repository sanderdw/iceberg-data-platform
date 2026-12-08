"""The workspace that `iceberg_connect.py init` sets up on someone's computer.

The portal lists what belongs in it (`/workspace.json`): the helper, `AGENTS.md` with this platform's
addresses, the agent skills for users, and one MCP server for the portal and each registered extension.
Extensions serve their own skill, so it always matches the tools they run. Nothing here is secret.
"""

import re
from pathlib import Path

from server import agent_workspace, extensions

SKILLS = Path(__file__).resolve().parent.parent / agent_workspace.SKILLS_DIR
AGENTS_MD = Path(__file__).parent / "client" / "AGENTS.md"
USER_SERVER = "iceberg-user"
_ROW = re.compile(r"^\| `([a-z0-9-]+)` \|")


def user_skills(root=SKILLS):
    """The platform's own skills for users: name → the paths of its files, relative to the skill's folder."""
    found = {}
    for skill in sorted(root.glob("*/SKILL.md")):
        if agent_workspace.audience(skill.read_text()) == "user":
            folder = skill.parent
            found[folder.name] = sorted(path.relative_to(folder).as_posix()
                                        for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    return found


def servers(origin, registered):
    """MCP servers as agents register them: the user portal's, then each registered extension's."""
    found = [{"name": USER_SERVER, "url": f"{origin}/mcp", "clientId": f"{USER_SERVER}-mcp"}]
    for id, url in registered.items():
        if id in extensions.TEAM_ENVIRONMENTS:
            found.append({"name": f"iceberg-{id}", "url": f"{url}/mcp", "clientId": extensions.mcp_client_id(id)})
    return found


def skills(registered, root=SKILLS):
    """Every skill in the workspace: the platform's for users and those of the registered extensions."""
    return [*user_skills(root), *(extensions.AGENT_SKILLS[id] for id in registered if id in extensions.AGENT_SKILLS)]


def manifest(origin, registered, root=SKILLS):
    files = [{"path": "iceberg_connect.py", "url": f"{origin}/iceberg_connect.py"},
             {"path": "AGENTS.md", "url": f"{origin}/workspace/AGENTS.md"}]
    for name, paths in user_skills(root).items():
        files += [{"path": f"{agent_workspace.SKILLS_DIR}/{name}/{path}", "url": f"{origin}/workspace/skills/{name}/{path}"}
                  for path in paths]
    for id, url in registered.items():
        # An extension that is down or older than this portal must not stop the rest of the workspace.
        if id in extensions.AGENT_SKILLS:
            files.append({"path": f"{agent_workspace.SKILLS_DIR}/{extensions.AGENT_SKILLS[id]}/SKILL.md",
                          "url": f"{url}/workspace/SKILL.md", "extension": id})
        files += [{"path": name, "url": f"{url}/{name}", "extension": id} for name in extensions.WORKSPACE_FILES.get(id, ())]
    return {"format": 1, "portal": origin, "files": files, "mcp": servers(origin, registered)}


def agents_md(origin, registered, root=SKILLS, text=None):
    """`AGENTS.md` for a workspace: this platform's addresses, and only its servers and skills."""
    text = agent_workspace.agents_md(text or AGENTS_MD.read_text(), "workspace").replace("{{PORTAL}}", origin)
    addresses = {server["name"]: server["url"] for server in servers(origin, registered)}
    present = set(skills(registered, root))
    lines = []
    section = None
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            section = line
        row = _ROW.match(line)
        if row and "MCP servers" in (section or ""):
            if row[1] not in addresses:
                continue
            line = re.sub(r"`http://localhost:\d+/mcp`", f"`{addresses[row[1]]}`", line, count=1)
        elif row and "Skills" in (section or "") and row[1] not in present:
            continue
        lines.append(line)
    return "".join(lines)
