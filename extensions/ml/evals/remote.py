"""The service methods the agent's tools call, over the running extension's REST API, as the signed-in person.

The agent evaluation runs the teacher in its own process with the real LLM; its tools reach the platform
through this adapter, so profiles and training run in isolated runs on the platform exactly as in the chat.
`without_findings` hides the findings and the drafted plan from profiles, for "what the findings add".
"""

import httpx

from ml.errors import MlError


class RemoteServices:
    def __init__(self, origin, sign_in, without_findings=False):
        """`sign_in()` returns a fresh access token; it is called again when the token expired."""
        self.sign_in = sign_in
        self.http = httpx.AsyncClient(base_url=origin.rstrip("/") + "/api/v1", timeout=httpx.Timeout(30, read=700),
                                      headers={"Authorization": f"Bearer {sign_in()}"})
        self.without_findings = without_findings
        self.calls = []

    async def close(self):
        await self.http.aclose()

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path))
        response = await self.http.request(method, path, **kwargs)
        if response.status_code == 401:
            self.http.headers["Authorization"] = f"Bearer {self.sign_in()}"
            response = await self.http.request(method, path, **kwargs)
        body = response.json() if response.content else {}
        if response.is_error:
            raise MlError(response.status_code, body.get("error", "The extension refused."), body.get("code"),
                          body.get("detail"))
        return body

    async def me(self, caller=None, fresh=False):
        return await self.request("GET", "/me")

    async def enabled(self, caller, teams):
        me = await self.me()
        return {e["team"]: e["environments"] for e in me["enabledEnvironments"] if e["team"] in teams}

    async def list_source_tables(self, caller, team, environment, database):
        return await self.request("GET", "/source-tables", params={"team": team, "environment": environment,
                                                            "database": database})

    async def profile_table(self, caller, team, environment, database, namespace, table, target=None,
                            prediction_time=None, wait=0):
        body = {"team": team, "environment": environment, "database": database, "namespace": namespace,
                "table": table, "wait": wait}
        if target:
            body["target"] = target
        if prediction_time:
            body["predictionTime"] = prediction_time
        return await self.request("POST", "/profiles", json=body)

    async def get_profile(self, caller, profile, wait=0):
        found = await self.request("GET", f"/profiles/{profile}", params={"wait": wait})
        if self.without_findings:
            found = {**found, "findings": [], "draft": None,
                     "columns": [{**c, "role": "feature" if c["role"] != "target" else "target"}
                                 for c in found["columns"]]}
        return found

    async def validate_plan(self, caller, document, team=None, environment=None, profile=None):
        body = {"document": document, **({"team": team} if team else {}),
                **({"environment": environment} if environment else {}),
                **({"profile": profile} if profile and not self.without_findings else {})}
        return await self.request("POST", "/plans/validate", json=body)

    async def create_plan(self, caller, team, environment, name, document, interview=None, database=None):
        return await self.request("POST", "/plans", json={"team": team, "environment": environment, "name": name,
                                                          "document": document, "interview": interview or {}})

    async def update_plan(self, caller, plan, document=None, name=None, interview=None, expected_version=None):
        body = {k: v for k, v in {"document": document, "name": name, "interview": interview}.items()
                if v is not None}
        return await self.request("PATCH", f"/plans/{plan}", json=body)

    async def get_run(self, caller, run, wait=0):
        return await self.request("GET", f"/runs/{run}", params={"wait": wait})

    async def get_model(self, caller, model):
        return await self.request("GET", f"/models/{model}")

    async def score_table(self, caller, model, database, namespace, table, output, accept_verdict=None, wait=0):
        return await self.request("POST", f"/models/{model}/score", json={
            "database": database, "namespace": namespace, "table": table, "output": output, "wait": wait})

    # Used by the evaluation itself, never by the agent.

    async def train(self, plan, version):
        return await self.request("POST", f"/plans/{plan}/train", json={"version": version, "wait": 600})

    async def plan(self, plan):
        return await self.request("GET", f"/plans/{plan}")

    async def plans(self):
        return (await self.request("GET", "/plans"))["plans"]

    async def delete_plan(self, plan, name):
        return await self.request("DELETE", f"/plans/{plan}", params={"confirmName": name})
