"""This extension's own state in SQLite (WAL): plans and their versions, runs with their results, and models.

It never holds platform credentials. Teams, roles and databases are always read from the Bridge.
The model files themselves live in the team's database (`ml.models`); this store keeps each model's
report, so the chat, the API and the report page answer without reading the catalog.
"""

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
  id TEXT PRIMARY KEY, team TEXT NOT NULL, environment TEXT NOT NULL, name TEXT NOT NULL,
  database TEXT NOT NULL, interview TEXT NOT NULL DEFAULT '{}', version INTEGER NOT NULL DEFAULT 1,
  promoted_from TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, created_by TEXT NOT NULL,
  updated_at REAL NOT NULL, updated_by TEXT NOT NULL,
  UNIQUE (team, environment, name)
);
CREATE TABLE IF NOT EXISTS plan_versions (
  plan TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE, version INTEGER NOT NULL,
  document TEXT NOT NULL, created_at REAL NOT NULL, created_by TEXT NOT NULL,
  PRIMARY KEY (plan, version)
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, team TEXT NOT NULL, environment TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '{}', plan TEXT NOT NULL DEFAULT '', plan_version INTEGER,
  model TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL,
  triggered_by TEXT NOT NULL, agent TEXT NOT NULL DEFAULT '', accepted_verdict TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, started_at REAL, finished_at REAL, exit_code INTEGER,
  summary TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS runs_by_plan ON runs (plan, created_at DESC);
CREATE INDEX IF NOT EXISTS runs_by_team ON runs (team, environment, created_at DESC);
-- One plan trains once at a time, even when two requests start it together.
CREATE UNIQUE INDEX IF NOT EXISTS one_training ON runs (plan) WHERE kind = 'train' AND status IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS results (
  run TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE, result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS models (
  id TEXT PRIMARY KEY, team TEXT NOT NULL, environment TEXT NOT NULL, plan TEXT NOT NULL,
  plan_version INTEGER NOT NULL, run TEXT NOT NULL, database TEXT NOT NULL, name TEXT NOT NULL,
  problem TEXT NOT NULL, verdict TEXT NOT NULL, threshold REAL, threshold_by TEXT NOT NULL DEFAULT '',
  report TEXT NOT NULL, created_at REAL NOT NULL, created_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS models_by_plan ON models (plan, created_at DESC);
"""

JSON_FIELDS = ("source", "target", "summary", "interview", "document", "result", "report")


def new_id(prefix):
    return f"{prefix}-{secrets.token_hex(12)}"


def decode(row):
    if row:
        for key in JSON_FIELDS:
            if key in row:
                row[key] = json.loads(row[key] or "{}")
    return row


def encode(fields):
    return {k: json.dumps(v) if k in JSON_FIELDS else v for k, v in fields.items()}


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def query(self, sql, *args):
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        rows = self.query(sql, *args)
        return rows[0] if rows else None

    def execute(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).rowcount

    def insert(self, table, fields):
        fields = encode(fields)
        self.execute(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                     *fields.values())

    def update(self, table, key, id, fields):
        fields = encode(fields)
        return self.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in fields)} WHERE {key} = ?",
                            *fields.values(), id)

    @staticmethod
    def teams_clause(teams):
        return ",".join("?" * len(teams))

    # Plans and their versions: a version never changes, a change makes the next one.

    def create_plan(self, document, **fields):
        id, now = new_id("plan"), time.time()
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                values = encode({"id": id, "created_at": now, "updated_at": now, "updated_by": fields["created_by"],
                                 "version": 1, **fields})
                self.db.execute(f"INSERT INTO plans ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                                tuple(values.values()))
                self.db.execute("INSERT INTO plan_versions (plan, version, document, created_at, created_by) "
                                "VALUES (?, 1, ?, ?, ?)", (id, json.dumps(document), now, fields["created_by"]))
            except sqlite3.IntegrityError:
                self.db.execute("ROLLBACK")
                return None
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")
        return self.plan(id)

    def plan(self, id):
        return decode(self.one("SELECT * FROM plans WHERE id = ?", id))

    def plan_named(self, team, environment, name):
        return decode(self.one("SELECT * FROM plans WHERE team = ? AND environment = ? AND name = ?",
                               team, environment, name))

    def plans(self, teams):
        if not teams:
            return []
        rows = self.query(f"SELECT * FROM plans WHERE team IN ({self.teams_clause(teams)}) "
                          "ORDER BY updated_at DESC", *teams)
        return [decode(row) for row in rows]

    def version(self, plan, version):
        return decode(self.one("SELECT * FROM plan_versions WHERE plan = ? AND version = ?", plan, version))

    def versions(self, plan):
        return [decode(r) for r in self.query("SELECT * FROM plan_versions WHERE plan = ? ORDER BY version DESC",
                                              plan)]

    def update_plan(self, id, by, document=None, expected_version=None, **fields):
        """A new version when `document` is given; with expected_version, only when nobody changed it meanwhile.

        Returns the plan, or False when the expected version is not the current one."""
        now = time.time()
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                current = self.db.execute("SELECT version FROM plans WHERE id = ?", (id,)).fetchone()
                if current is None or (expected_version is not None and current[0] != expected_version):
                    self.db.execute("ROLLBACK")
                    return False
                version = current[0]
                if document is not None:
                    version += 1
                    self.db.execute("INSERT INTO plan_versions (plan, version, document, created_at, created_by) "
                                    "VALUES (?, ?, ?, ?, ?)", (id, version, json.dumps(document), now, by))
                values = encode({**fields, "version": version, "updated_at": now, "updated_by": by})
                self.db.execute(f"UPDATE plans SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?",
                                (*values.values(), id))
            except sqlite3.IntegrityError:
                self.db.execute("ROLLBACK")
                return None
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")
        return self.plan(id)

    def delete_plan(self, id):
        """The plan with its versions' runs and models, all or nothing."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("DELETE FROM models WHERE plan = ?", (id,))
                self.db.execute("DELETE FROM runs WHERE plan = ?", (id,))
                deleted = self.db.execute("DELETE FROM plans WHERE id = ?", (id,)).rowcount
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")
        return deleted

    def logged_runs_beyond(self, team, keep, batch=20):
        """Finished runs of a team just past its newest `keep`: the ones whose logs go next."""
        return self.query("SELECT id FROM runs WHERE team = ? AND status NOT IN ('queued', 'running') "
                          "ORDER BY created_at DESC LIMIT ? OFFSET ?", team, batch, keep)

    # Runs: profile, train and score

    def create_run(self, **fields):
        """The new run, or None while the plan is already training."""
        id = new_id("run")
        try:
            self.insert("runs", {"id": id, "created_at": time.time(), "status": "queued", **fields})
        except sqlite3.IntegrityError:
            return None
        return self.run(id)

    def update_run(self, id, **fields):
        self.update("runs", "id", id, fields)
        return self.run(id)

    def run(self, id):
        return decode(self.one("SELECT * FROM runs WHERE id = ?", id))

    def runs(self, teams, plan=None, kind=None, environment=None, limit=50):
        if not teams:
            return []
        sql, args = f"SELECT * FROM runs WHERE team IN ({self.teams_clause(teams)})", [*teams]
        for column, value in (("plan", plan), ("kind", kind), ("environment", environment)):
            if value is not None:
                sql, args = sql + f" AND {column} = ?", [*args, value]
        rows = self.query(sql + " ORDER BY created_at DESC LIMIT ?", *args, limit)
        return [decode(row) for row in rows]

    def unfinished_runs(self):
        return self.query("SELECT * FROM runs WHERE status IN ('queued', 'running')")

    def active_training(self, plan):
        return self.one("SELECT * FROM runs WHERE plan = ? AND kind = 'train' AND status IN ('queued', 'running')",
                        plan)

    def save_result(self, run, result):
        self.execute("INSERT OR REPLACE INTO results (run, result) VALUES (?, ?)", run, json.dumps(result))

    def result(self, run):
        row = self.one("SELECT result FROM results WHERE run = ?", run)
        return json.loads(row["result"]) if row else None

    # Models

    def create_model(self, id, **fields):
        self.insert("models", {"id": id, "created_at": time.time(), **fields})
        return self.model(id)

    def model(self, id):
        return decode(self.one("SELECT * FROM models WHERE id = ?", id))

    def models(self, teams, plan=None, environment=None):
        if not teams:
            return []
        sql, args = f"SELECT * FROM models WHERE team IN ({self.teams_clause(teams)})", [*teams]
        for column, value in (("plan", plan), ("environment", environment)):
            if value is not None:
                sql, args = sql + f" AND {column} = ?", [*args, value]
        return [decode(row) for row in self.query(sql + " ORDER BY created_at DESC", *args)]

    def update_model(self, id, **fields):
        self.update("models", "id", id, fields)
        return self.model(id)

    def delete_model(self, id):
        return self.execute("DELETE FROM models WHERE id = ?", id)
