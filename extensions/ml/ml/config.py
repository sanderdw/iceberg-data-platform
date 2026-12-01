"""Settings from the environment: the Bridge handshake file plus this extension's own options."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.0"
ENVIRONMENTS = ("development", "acceptance", "production")
DEFAULT_MODEL = "google:gemini-3.8-flash"


def contract_range():
    try:
        return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["iceberg-ml"]["bridge-contract"]
    except (OSError, KeyError):
        return ">=1.0,<2"


def number(env, name, default, low, high):
    """A whole number setting within its limits. 2e+06 is read as 2000000, as a chart may write it."""
    return max(low, min(int(float(env.get(name) or default)), high))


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
    state_dir: Path
    launcher_url: str
    launcher_token: str = field(repr=False)
    runtime_url: str = "http://ml-runtime:4000"
    runtime_key: str = field(default="", repr=False)
    # The chat's LLM: a Pydantic AI model string, from llm.env.
    model: str = DEFAULT_MODEL
    model_configured: bool = True
    allow_test_model: bool = False
    max_runs: int = 4
    # One team cannot take every slot; runs of one team queue behind each other beyond this.
    max_runs_per_team: int = 2
    # Rows a training run reads; above it a stratified sample, reported as the finding SAMPLED.
    max_rows: int = 2_000_000
    # Rows a profile looks at closely (statistics, examples, relations with the target).
    profile_rows: int = 200_000
    max_columns: int = 200
    search_minutes: int = 10
    # XGBoost settings the search tries at most, within its minutes.
    max_trials: int = 25
    max_model_mb: int = 50
    # Example values per column the LLM may see; none for identifiers, e-mail addresses and free text.
    llm_examples: int = 5
    # Runs end 15 minutes before their catalog token expires; this only lowers that further.
    run_timeout: int = 43200
    # The logs of a team's newest runs are kept; older runs keep their row, report and model, not their log.
    run_retention: int = 200
    mcp_callback_port: int = 3010
    contract: str = ">=1.0,<2"

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        issuer = env["OIDC_ISSUER"].rstrip("/")
        return cls(
            bridge_url=env.get("BRIDGE_URL", "http://bridge:3005").rstrip("/"),
            extension_id=env.get("BRIDGE_EXTENSION_ID", "ml"),
            client_id=env["BRIDGE_CLIENT_ID"],
            client_secret=env["BRIDGE_CLIENT_SECRET"],
            mcp_client_id=env.get("BRIDGE_MCP_CLIENT_ID", env["BRIDGE_CLIENT_ID"] + "-mcp"),
            issuer=issuer,
            internal_issuer=env.get("OIDC_INTERNAL_ISSUER", issuer).rstrip("/"),
            origin=env.get("EXTENSION_ORIGIN", "http://localhost:3015").rstrip("/"),
            state_dir=Path(env.get("ML_STATE_DIR", "/data")),
            launcher_url=env.get("LAUNCHER_URL", "http://ml-launcher:3019").rstrip("/"),
            launcher_token=env.get("LAUNCHER_TOKEN", ""),
            runtime_url=env.get("RUNTIME_URL", "http://ml-runtime:4000").rstrip("/"),
            runtime_key=env.get("RUNTIME_KEY", ""),
            model=env.get("LLM_MODEL", "") or DEFAULT_MODEL,
            model_configured=bool(env.get("LLM_MODEL", "")),
            allow_test_model=env.get("ML_ALLOW_TEST_MODEL") == "1",
            max_runs=number(env, "ML_MAX_CONCURRENT_RUNS", 4, 1, 64),
            max_runs_per_team=number(env, "ML_MAX_RUNS_PER_TEAM", 2, 1, 64),
            max_rows=number(env, "ML_MAX_ROWS", 2_000_000, 1000, 50_000_000),
            profile_rows=number(env, "ML_PROFILE_ROWS", 200_000, 1000, 2_000_000),
            max_columns=number(env, "ML_MAX_COLUMNS", 200, 2, 1000),
            search_minutes=number(env, "ML_SEARCH_MINUTES", 10, 1, 120),
            max_trials=number(env, "ML_MAX_TRIALS", 25, 1, 500),
            max_model_mb=number(env, "ML_MAX_MODEL_MB", 50, 1, 500),
            llm_examples=number(env, "ML_LLM_EXAMPLES", 5, 0, 20),
            run_timeout=number(env, "ML_RUN_TIMEOUT_SECONDS", 43200, 60, 43200),
            run_retention=number(env, "ML_RUN_RETENTION", 200, 10, 100_000),
            mcp_callback_port=int(env.get("MCP_CALLBACK_PORT", "3010")),
            contract=contract_range(),
        )

    @property
    def secure(self):
        return self.origin.startswith("https://")
