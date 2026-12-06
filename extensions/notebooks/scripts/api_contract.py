"""Write contracts/notebooks-api/v1/openapi.yaml (JSON, which is valid YAML) from the implementation."""

import json
import os

from notebooks_portal.config import ROOT, Settings

CONTRACT = ROOT / "contracts" / "notebooks-api" / "v1" / "openapi.yaml"


def render():
    from notebooks_portal.app import create_app

    env = {
        "OIDC_ISSUER": "http://localhost:8080/realms/iceberg",
        "BRIDGE_CLIENT_ID": "ext-notebooks",
        "BRIDGE_MCP_CLIENT_ID": "iceberg-notebooks-mcp",
        "BRIDGE_CLIENT_SECRET": "unused",
        "LAUNCHER_TOKEN": "unused",
    }
    app = create_app(Settings.from_env({**os.environ, **env}))
    return json.dumps(app.openapi(), indent=2) + "\n"


def main():
    CONTRACT.parent.mkdir(parents=True, exist_ok=True)
    CONTRACT.write_text(render())
    print(f"Wrote {CONTRACT}")


if __name__ == "__main__":
    main()
