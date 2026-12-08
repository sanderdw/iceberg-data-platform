"""Write the trap tables (evals/traps.py) to a development database of their own, for the agent evaluation.

As the team administrator it creates the database `ml-eval` in development through the user portal's MCP
server when it is missing, enables Machine Learning there when it is off, and writes every trap table to
the namespace `ml_traps`, replacing what an earlier run wrote. Nothing else is touched.

    uv run python -m scripts.trap_tables            # create or refresh
    uv run python -m scripts.trap_tables --remove   # delete the database with everything in it
"""

import asyncio
import os
import sys

from evals.traps import NAMESPACE, all_traps
from scripts.live import Agent, settings, tokens

DATABASE = os.environ.get("ML_EVAL_DATABASE", "ml-eval")


async def prepare(remove=False):
    config = settings()
    found = tokens(config, roles=("admin",))
    async with Agent(config["origin"] + "/mcp", found["admin"]) as admin, \
            Agent(config["users"] + "/mcp", found["portal"]) as portal:
        me = await admin.call("whoami")
        team = next(m for m in me["memberships"] if m["role"] in ("admin", "bucket-admin"))["team"]
        listed = await portal.call("list_databases")
        databases = [d for t in listed.get("teams", []) for d in t.get("databases", [])] or listed.get("databases", [])
        database = next((d for d in databases if d["name"] == DATABASE and d["environment"] == "development"), None)
        if remove:
            if database:
                await portal.call("delete_database", database=database["id"], confirm_name=DATABASE)
                print(f"Removed {DATABASE}.")
            return None
        if database is None:
            database = await portal.call("create_database", team=team, name=DATABASE, environment="development",
                                         description="Trap tables for the Machine Learning agent evaluation.")
        state = await admin.call("list_environments", team=team)
        if not next(e for e in state["environments"] if e["environment"] == "development")["enabled"]:
            await admin.call("enable_environment", team=team, environment="development")
    write(config, found["portal"], database["id"])
    print(f"Wrote {len(all_traps())} trap tables to {DATABASE}.{NAMESPACE} ({database['id']}).")
    return {"team": team, "database": database}


def write(config, token, database):
    from pyiceberg.catalog import load_catalog

    catalog = load_catalog(f"traps-{database}", type="rest", uri=config["catalog"], warehouse=database, token=token,
                           **{"header.X-Iceberg-Access-Delegation": "vended-credentials"})
    catalog.create_namespace_if_not_exists((NAMESPACE,))
    for trap in all_traps():
        identifier = (NAMESPACE, trap.name)
        if catalog.table_exists(identifier):
            catalog.drop_table(identifier)
        # No comment: a trap's description says its answer, and the agent reads table comments.
        table = catalog.create_table(identifier, schema=trap.table.schema)
        table.append(trap.table)


if __name__ == "__main__":
    asyncio.run(prepare(remove="--remove" in sys.argv))
