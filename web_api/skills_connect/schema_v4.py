"""Allow Codex CLI runs while retaining v3's receipt graph and its guards."""
import sqlite3

from .schema_v2 import TRACKS, VERDICTS

TABLES = ("evolution_runs", "evolution_candidates", "eval_executions", "evolve_applies")
RUNS = f"""
CREATE TABLE evolution_runs(
 run_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, proposal_id INTEGER NOT NULL REFERENCES proposal_decisions(proposal_id),
 skill_key TEXT NOT NULL, base_bundle_sha256 TEXT NOT NULL CHECK(length(base_bundle_sha256)=64),
 track TEXT NOT NULL CHECK(track IN {TRACKS}), suite_id TEXT NOT NULL,
 runner_kind TEXT NOT NULL CHECK(runner_kind IN ('mock','openai','anthropic','codex-cli')),
 dry_run INTEGER NOT NULL CHECK(dry_run IN (0,1)),
 budget_caps_json TEXT NOT NULL CHECK(json_valid(budget_caps_json)),
 budget_used_json TEXT NOT NULL CHECK(json_valid(budget_used_json)),
 status TEXT NOT NULL CHECK(status IN ('RUNNING','FINISHED','STOPPED_BUDGET')),
 gate_verdict TEXT CHECK(gate_verdict IN {VERDICTS}), created_at TEXT NOT NULL, finished_at TEXT,
 metrics_json TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(metrics_json)),
 CHECK((status='RUNNING')=(gate_verdict IS NULL) AND (status='RUNNING')=(finished_at IS NULL)),
 UNIQUE(run_id,base_bundle_sha256),
 FOREIGN KEY(suite_id,track) REFERENCES eval_suites(suite_id,track),
 FOREIGN KEY(proposal_id,scope_id,skill_key,base_bundle_sha256)
 REFERENCES skill_proposals(id,scope_id,target_skill_key,base_bundle_sha256))
"""


def upgrade(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 4:
            return
        if version != 3 or [r[0] for r in db.execute("SELECT version FROM schema_version")] != [3]:
            raise ValueError("incompatible ledger")

        # SQLite rewrites child FKs, indexes and trigger bodies on RENAME. Capture
        # their original definitions first. Keep foreign_keys ON throughout.
        children = []
        guards = []
        for table in TABLES:
            if table != "evolution_runs":
                children.append(db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?",
                                           (table,)).fetchone()[0])
            guards.extend(r[0] for r in db.execute("""SELECT sql FROM sqlite_schema
                WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY rowid""", (table,)))
        for table in TABLES:
            db.execute(f"ALTER TABLE {table} RENAME TO {table}_v3")
        db.execute(RUNS)
        for statement in children:
            db.execute(statement)
        for table in TABLES:
            db.execute(f"INSERT INTO {table} SELECT * FROM {table}_v3 ORDER BY rowid")
        for table in reversed(TABLES):
            db.execute(f"DROP TABLE {table}_v3")
        # Reinstall insert guards only after copying the historical closed runs.
        for statement in guards:
            db.execute(statement)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("invalid migration")
        db.execute("UPDATE schema_version SET version=4 WHERE version=3")
        db.execute("PRAGMA user_version=4")
