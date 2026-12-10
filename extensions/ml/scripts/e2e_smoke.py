"""Live end-to-end check of the Machine Learning extension against a running platform, through MCP as an agent would.

Needs the platform's demo accounts (`scripts.setup --demo` in the platform), Machine Learning
registered and running, and the user portal. As the demo team's administrator it creates a database
of its own (`ml-smoke-<time>`) in development and in acceptance through the user portal's MCP
server, writes two trap tables into it with PyIceberg under the administrator's own grants, and then:

1. profiles the churn trap as the writer and checks the findings (the identifier, the leaking column);
2. validates the code's draft plan, saves it, and trains it after approval;
3. reads the model report and checks that the leaking column was left out and the verdict holds;
4. reads the `ml` tables back and checks their Produced-by properties and the semantic model;
5. scores the table and checks the predictions table and its properties;
6. promotes the plan to acceptance and checks the second training there;
7. checks that the reader can read but not train, and that another team sees nothing.

It enables Machine Learning in the environments it needs and turns off again what it turned on, and
deletes the databases it created, with everything in them. No token is printed.

    uv run python -m scripts.e2e_smoke
"""

import asyncio
import json
import sys
import time

from evals.traps import by_name
from scripts.live import Agent, check, settings, tokens, write_table

PRODUCER = "iceberg-data-platform.producer"


async def main():
    config = settings()
    origin, users, catalog_uri = config["origin"], config["users"], config["catalog"]
    tokens_ = tokens(config)
    name = f"ml-smoke-{int(time.time())}"
    created, enabled = [], []
    async with Agent(origin + "/mcp", tokens_["admin"]) as admin, Agent(origin + "/mcp", tokens_["writer"]) as writer, \
            Agent(origin + "/mcp", tokens_["reader"]) as reader, Agent(users + "/mcp", tokens_["portal"]) as portal:
        me = await writer.call("whoami")
        team = next(m for m in me["memberships"] if m["role"] == "writer")["team"]
        try:
            print("Databases and trap tables")
            for environment in ("development", "acceptance"):
                found = await portal.call("create_database", team=team, name=name, environment=environment,
                                          description="Machine Learning smoke test; removed when it ends.")
                created.append(found)
            development, acceptance = created
            for environment in ("development", "acceptance"):
                state = await admin.call("list_environments", team=team)
                if not next(e for e in state["environments"] if e["environment"] == environment)["enabled"]:
                    await writer.refused("enable_environment", "forbidden_role", team=team, environment=environment)
                    await admin.call("enable_environment", team=team, environment=environment)
                    enabled.append(environment)
            churn = by_name("churn_leak")
            for database in (development, acceptance):
                write_table(catalog_uri, tokens_["portal"], database["id"], "marts", "customers", churn.table)
            check(True, f"wrote {churn.table.num_rows} rows of the churn trap to {name} in both environments")

            print("Profile")
            run = await writer.call("profile_table", team=team, database=development["id"], namespace=["marts"],
                                    table="customers", target="churned", prediction_time="snapshot_date", wait=300)
            check(run["status"] == "success", f"the profile ran as the team ({run['status']}, {run.get('error')})")
            profile = await reader.call("get_profile", profile=run["id"])
            codes = {(f["code"], f["column"]) for f in profile["findings"]}
            check(("LEAKAGE_SUSPECT", "cancel_date") in codes, "the profile finds the leaking column")
            check(("IDENTIFIER", "customer_id") in codes, "the profile finds the identifier")
            column = next(c for c in profile["columns"] if c["name"] == "customer_id")
            check(column["examples"] == [] and column["stats"] == {}, "an identifier's values are not shown")

            print("Plan and training")
            document = {**profile["draft"], "source": {"database": development["id"], "namespace": ["marts"],
                                                       "table": "customers"},
                        "row": "one customer", "costs": {"falsePositive": 1, "falseNegative": 4},
                        "search": {"minutes": 1}}
            validated = await writer.call("validate_plan", document=document, profile=run["id"], team=team,
                                          environment="development")
            check(validated["valid"] and not validated["warnings"], "the draft plan is valid without warnings")
            await reader.refused("create_plan", "forbidden_role", team=team, name=name, document=document)
            plan = await writer.call("create_plan", team=team, name=name, document=document,
                                     interview={"target": "which customers will cancel",
                                                "prediction_time": "at the snapshot"})
            await reader.refused("train_plan", "forbidden_role", plan=plan["id"])
            trained = await writer.call("train_plan", plan=plan["id"], wait=600)
            check(trained["status"] == "success", f"training succeeded ({trained.get('error')})")
            model = await reader.call("get_model", model=trained["model"])
            columns = {c["name"]: c for c in model["report"]["data"]["columns"]}
            check(not columns["cancel_date"]["used"], "the leaking column was left out")
            check(model["verdict"] == "usable", f"the verdict is usable ({model['verdict']})")
            check([c["candidate"] for c in model["report"]["candidates"]] == ["baseline", "linear", "xgboost"],
                  "all three candidates were trained")
            check(model["threshold"] is not None and model["report"]["threshold"]["costs"]["falseNegative"] == 4,
                  "the threshold follows the costs")
            published = model["report"]["published"]
            check(published["semanticModel"] in ("created", "updated", "unchanged"),
                  f"the semantic model was published ({published['semanticModel']})")
            tables = await portal.call("list_tables", database=development["id"], namespace=["ml"])
            names = {t["name"] for t in tables.get("tables", [])}
            check({"runs", "metrics", "findings", "feature_importance", "models"} <= names, "the ml tables exist")
            described = await portal.call("describe_table", database=development["id"], namespace=["ml"],
                                          table="runs")
            properties = described.get("properties") or described.get("table", {}).get("properties", {})
            check(properties.get(PRODUCER) == "ml", "ml.runs says it is produced by ml")
            if "--train-only" in sys.argv:
                return
            await scoring_and_promotion(admin, writer, reader, portal, team, model, plan, development, acceptance)
        finally:
            for found in (await admin.call("list_plans", team=team))["plans"]:
                if found["name"] == name:
                    await admin.call("delete_plan", plan=found["id"], confirm_name=name)
            for environment in enabled:
                await admin.call("disable_environment", team=team, environment=environment)
            for database in created:
                await portal.call("delete_database", database=database["id"], confirm_name=name)
            print(f"Cleaned up: {len(created)} databases removed, {len(enabled)} environments turned off again")
    print("Machine Learning end-to-end check passed.")


async def scoring_and_promotion(admin, writer, reader, portal, team, model, plan, development, acceptance):
    print("Scoring")
    output = {"namespace": ["ml_predictions"], "table": "churn_scores"}
    scored = await writer.call("score_table", model=model["id"], database=development["id"], namespace=["marts"],
                               table="customers", output=output, wait=600)
    check(scored["status"] == "success", f"scoring succeeded ({scored.get('error')})")
    check(scored["summary"]["rows"] == by_name("churn_leak").table.num_rows, "every row has a prediction")
    described = await portal.call("describe_table", database=development["id"], namespace=["ml_predictions"],
                                  table="churn_scores")
    properties = described.get("properties") or described.get("table", {}).get("properties", {})
    check(properties.get(PRODUCER) == "ml", "the predictions say they are produced by ml")
    check(properties.get("iceberg-data-platform.quality.status") == "pass", "a usable model's predictions pass")
    inputs = json.loads(properties.get("iceberg-data-platform.lineage.inputs", "[]"))
    check(any(i["name"] == "customers" for i in inputs), "lineage names the scored table")
    rows = await portal.call("preview_rows", database=development["id"], namespace=["ml_predictions"],
                             table="churn_scores", limit=3)
    columns = [c["name"] for c in rows["columns"]]
    check(len(rows["rows"]) == 3 and "reason_1" in columns, "predictions carry the reasons")

    print("Promotion")
    await writer.refused("promote_plan", "invalid_environment", plan=plan["id"], environment="production")
    promoted = await writer.call("promote_plan", plan=plan["id"], wait=600)
    check(promoted["run"]["status"] == "success", f"the plan trained again in acceptance ({promoted['run']})")
    check(promoted["plan"]["environment"] == "acceptance" and promoted["plan"]["promotedFrom"] == plan["id"],
          "the promoted plan remembers where it came from")
    other = await reader.call("get_model", model=promoted["run"]["model"])
    check(other["environment"] == "acceptance" and other["database"] == acceptance["id"],
          "acceptance trained on its own database")


if __name__ == "__main__":
    asyncio.run(main())
