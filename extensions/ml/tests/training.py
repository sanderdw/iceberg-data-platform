"""Train a trap table directly with the runner, as the tests and the evaluation suite do without a gateway."""

import tempfile

from evals.traps import NAMESPACE
from runner import train as training
from runner.findings import Findings
from runner.profile import profile
from runner.source import Source
from tests.lakehouse import local_catalog, put

LIMITS = {"maxRows": 2_000_000, "profileRows": 200_000, "maxColumns": 200, "examples": 5, "searchMinutes": 1,
          "maxModelMb": 50, "maxTrials": 3}


def draft_for(trap):
    source = Source(data=trap.table, kind="table", rows=trap.table.num_rows, snapshot="1")
    result = profile(source, Findings("run-" + "d" * 24), target=trap.target, prediction_time=trap.prediction_time)
    return result["draft"]


def job_for(trap, plan, run="run-" + "e" * 24, model="model-" + "f" * 24, limits=None):
    return {"kind": "train", "runId": run, "modelId": model, "team": "team-" + "a" * 32, "environment": "development",
            "plan": {"id": "plan-" + "1" * 24, "name": trap.name, "version": 1, "document": plan},
            "source": {"database": "db-x", "namespace": [NAMESPACE], "table": trap.name},
            "output": {"database": "db-x"}, "limits": {**LIMITS, **(limits or {})}, "extensionVersion": "0.1.0",
            "url": "http://localhost:3015/#/models/x", "approvedBy": "alice", "triggeredBy": "alice"}


def train_trap(trap, catalog=None, plan=None, limits=None, log=lambda text: None):
    catalog = catalog or local_catalog(tempfile.mkdtemp(prefix="ml-train-"))
    put(catalog, NAMESPACE, trap.name, trap.table)
    plan = plan or draft_for(trap)
    return training.train(job_for(trap, plan, limits=limits), "", lambda warehouse: catalog, log), catalog
