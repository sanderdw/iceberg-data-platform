"""Settings from the environment: the Bridge handshake file plus this extension's own options."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.0"
ENVIRONMENTS = ("development", "acceptance", "production")


def contract_range() -> str:
    try:
        return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["iceberg-notebooks"]["bridge-contract"]
    except (OSError, KeyError):
        return ">=1.1,<2"


def flag(value, default: bool = False) -> bool:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    bridge_url: str
    extension_id: str
    client_id: str
    client_secret: str = field(repr=False)
    mcp_client_id: str
    issuer: str
    internal_issuer: str
    origin: str
    launcher_url: str
    launcher_token: str = field(repr=False)
    max_notebooks: int = 8
    max_per_user: int = 3
    examples_enabled: bool = True
    start_seconds: int = 60
    contract: str = ">=1.1,<2"

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        issuer = env["OIDC_ISSUER"].rstrip("/")
        return cls(
            bridge_url=env.get("BRIDGE_URL", "http://bridge:3005").rstrip("/"),
            extension_id=env.get("BRIDGE_EXTENSION_ID", "notebooks"),
            client_id=env["BRIDGE_CLIENT_ID"],
            client_secret=env["BRIDGE_CLIENT_SECRET"],
            mcp_client_id=env["BRIDGE_MCP_CLIENT_ID"],
            issuer=issuer,
            internal_issuer=env.get("OIDC_INTERNAL_ISSUER", issuer).rstrip("/"),
            origin=env.get("EXTENSION_ORIGIN", "http://localhost:3016").rstrip("/"),
            launcher_url=env.get("LAUNCHER_URL", "http://nb-launcher:3026").rstrip("/"),
            launcher_token=env.get("LAUNCHER_TOKEN", ""),
            max_notebooks=max(1, int(env.get("MAX_NOTEBOOKS", "8"))),
            max_per_user=max(1, int(env.get("NOTEBOOKS_MAX_PER_USER", "3"))),
            examples_enabled=flag(env.get("NOTEBOOK_EXAMPLES", "true"), default=True),
            start_seconds=max(10, int(env.get("NOTEBOOK_START_SECONDS", "60"))),
            contract=contract_range(),
        )

    @property
    def secure(self) -> bool:
        return self.origin.startswith("https://")
