"""What a coding agent finds in a folder that works with the platform.

Two kinds of folder get the same `AGENTS.md` and agent skills: the installation folder, which the
installer fills, and a workspace on someone's computer, which `iceberg_connect.py init` fills from the
user portal. Standard library only: the release build imports this without the portal's dependencies.
"""

import re

SKILLS_DIR = ".agents/skills"
AUDIENCES = ("user", "operator")
KINDS = ("installation", "workspace")
# Text that only one kind of folder gets: `<!-- installation -->…<!-- /installation -->`.
_BLOCK = re.compile(r"<!-- (installation|workspace) -->\n(.*?)<!-- /\1 -->\n", re.DOTALL)


def frontmatter(text):
    """The `---` header of a SKILL.md as its raw text, without the fences."""
    match = re.match(r"---\n(.*?\n)---\n", text, re.DOTALL)
    if not match:
        raise ValueError("A skill starts with a --- header")
    return match[1]


def audience(text):
    """`user` for skills that work with the platform as a signed-in person; `operator` for skills that need
    the installation itself (its `.env`, Docker or the administration portal)."""
    match = re.search(r"^metadata:\n(?:  .*\n)*?  audience: (\w+)$", frontmatter(text), re.MULTILINE)
    if not match or match[1] not in AUDIENCES:
        raise ValueError("A skill declares metadata.audience: user or operator")
    return match[1]


def claude_pointer(skill, text):
    """Claude Code reads `.claude/skills` only: a skill there with the same header that leads to the original."""
    return (f"---\n{frontmatter(text)}---\n\nRead `{SKILLS_DIR}/{skill}/SKILL.md` and follow it. "
            f"Paths in that skill are relative to `{SKILLS_DIR}/{skill}/`.\n")


def agents_md(text, kind):
    """`AGENTS.md` for one kind of folder: its own blocks without their markers, the other kind's left out."""
    if kind not in KINDS:
        raise ValueError(f"Unknown folder kind: {kind!r}")
    return _BLOCK.sub(lambda match: match[2] if match[1] == kind else "", text)
