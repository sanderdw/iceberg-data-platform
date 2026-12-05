"""One run in an isolated run container: profile a table, train a plan, or score a table with a model.

The launcher stages /work/job.json. The catalog token arrives in ML_TOKEN and is scrubbed from
everything the run writes. The run reaches only the platform's catalog and storage. Its result goes
to /work/out/result.json and its log to /work/out/run.log, which the gateway reads afterwards.
"""

import json
import os
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from runner.scrub import Scrubber

WORK = Path(os.environ.get("RUNNER_WORK", "/work"))
MAX_LOG = 5_000_000


class Tee:
    def __init__(self, stream, log, scrub):
        self.stream, self.log, self.scrub, self.written = stream, log, scrub, 0

    def write(self, text):
        text = self.scrub(text)
        self.stream.write(text)
        if self.written < MAX_LOG:
            self.log.write(text[: MAX_LOG - self.written])
            self.written += len(text)
        return len(text)

    def flush(self):
        self.stream.flush()
        self.log.flush()

    def isatty(self):
        return False


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


class Log:
    """Steps with the time since the run started, so a person sees where a long run is."""

    def __init__(self):
        self.started = time.monotonic()

    def __call__(self, text):
        elapsed = int(time.monotonic() - self.started)
        print(f"[{elapsed // 60}m{elapsed % 60:02d}s] {text}", flush=True)


def run(job, token, catalogs=None):
    """The run's result. `catalogs` (database id → catalog) is injected by the tests; a real run opens the
    platform's REST catalog."""
    from runner import source

    log = Log()
    catalogs = catalogs or source.catalogs(job, token)
    if job["kind"] == "profile":
        from runner.findings import Findings
        from runner.profile import profile

        limits = job["limits"]
        log(f"Reading {'.'.join(job['source']['namespace'])}.{job['source']['table']}")
        found = source.read(catalogs(job["source"]["database"]), job, token, limits["profileRows"])
        log(f"Read {found.data.num_rows:,} of {found.rows:,} rows, {found.data.num_columns} columns")
        result = profile(found, Findings(job["runId"]), target=job["profile"].get("target"),
                         prediction_time=job["profile"].get("predictionTime"), examples=limits["examples"],
                         max_columns=limits["maxColumns"])
        log(f"Profile ready: {len(result['findings'])} findings")
        return result
    if job["kind"] == "train":
        from runner.train import train

        return train(job, token, catalogs, log)
    if job["kind"] == "score":
        from runner.score import score

        return score(job, token, catalogs, log)
    if job["kind"] == "delete":
        from runner.lakehouse import delete_model

        removed = delete_model(catalogs(job["output"]["database"]), job["model"]["id"])
        log(f"Removed {removed} row from ml.models")
        return {"summary": {"removed": removed}}
    raise ValueError(f"Unknown run kind {job['kind']!r}.")


def main(catalogs=None):
    out = WORK / "out"
    out.mkdir(parents=True, exist_ok=True)
    token = os.environ.pop("ML_TOKEN", "")
    scrub = Scrubber([token])
    outcome = {"status": "failed", "startedAt": now(), "result": None, "error": None, "errorCode": None}
    # Line by line: a run killed for memory keeps every line it wrote.
    with open(out / "run.log", "w", encoding="utf-8", buffering=1) as log:
        sys.stdout, sys.stderr = Tee(sys.__stdout__, log, scrub), Tee(sys.__stderr__, log, scrub)
        try:
            job = json.loads((WORK / "job.json").read_text())
            outcome.update(result=run(job, token, catalogs), status="success")
        except Exception as exc:  # noqa: BLE001 - Any failure ends the run with a scrubbed message.
            from runner.source import SourceError

            if isinstance(exc, SourceError):
                print(f"{exc} [{exc.code}]", flush=True)
                outcome["errorCode"] = exc.code
                outcome["error"] = scrub(str(exc))[:2000]
            else:
                traceback.print_exc()
                outcome["error"] = scrub(f"{type(exc).__name__}: {exc}")[:2000]
        finally:
            outcome["finishedAt"] = now()
            (out / "result.json").write_text(json.dumps(outcome, default=str))
            sys.stdout.flush()
            sys.stderr.flush()
            sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    return 0 if outcome["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
