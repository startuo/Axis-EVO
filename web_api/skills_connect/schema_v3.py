"""Lift v2's single-candidate constraints without duplicating shared control receipts."""
import sqlite3

from .schema_v2 import EVIDENCE, VERDICTS

TABLES = ("evolution_candidates", "eval_executions", "evolve_applies")
DDL = f"""
CREATE TABLE evolution_candidates(
 candidate_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
 parent_bundle_sha256 TEXT NOT NULL, candidate_bundle_sha256 TEXT NOT NULL CHECK(length(candidate_bundle_sha256)=64),
 hypothesis_json TEXT NOT NULL CHECK(json_valid(hypothesis_json)),
 text_change_ratio REAL NOT NULL CHECK(text_change_ratio BETWEEN 0 AND 1),
 size_ratio REAL NOT NULL CHECK(size_ratio>=0), gso_lint_json TEXT NOT NULL CHECK(json_valid(gso_lint_json)),
 staged_rel_path TEXT, status TEXT NOT NULL CHECK(status IN {VERDICTS + ('TRAIN_NOT_SELECTED',)}),
 UNIQUE(candidate_id,run_id), UNIQUE(candidate_id,parent_bundle_sha256,candidate_bundle_sha256),
 FOREIGN KEY(run_id,parent_bundle_sha256) REFERENCES evolution_runs(run_id,base_bundle_sha256));
CREATE UNIQUE INDEX single_promotion ON evolution_candidates(run_id) WHERE status='PROMOTE_READY';
CREATE TABLE eval_executions(
 exec_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES evolution_runs(run_id), candidate_id TEXT,
 arm TEXT NOT NULL CHECK(arm IN ('NO_SKILL','BASELINE','CANDIDATE')), case_id TEXT NOT NULL,
 split TEXT NOT NULL CHECK(split IN ('TRAIN','HOLDOUT')), bound_bundle_sha256 TEXT,
 passed INTEGER NOT NULL CHECK(passed IN (0,1)), unknown_flag INTEGER NOT NULL CHECK(unknown_flag IN (0,1)),
 turns INTEGER NOT NULL CHECK(turns>=0), all_tokens INTEGER NOT NULL CHECK(all_tokens>=0),
 uncached_tokens INTEGER NOT NULL CHECK(uncached_tokens BETWEEN 0 AND all_tokens),
 wall_ms INTEGER NOT NULL CHECK(wall_ms>=0), receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256)=64),
 evidence_level TEXT NOT NULL CHECK(evidence_level IN {EVIDENCE}),
 CHECK(passed+unknown_flag<=1 AND (unknown_flag=1)=(evidence_level='E3_VERSION_BOUND')),
 CHECK((arm='NO_SKILL')=(bound_bundle_sha256 IS NULL)),
 CHECK(arm!='CANDIDATE' OR candidate_id IS NOT NULL),
 CHECK(bound_bundle_sha256 IS NULL OR length(bound_bundle_sha256)=64),
 UNIQUE(run_id,candidate_id,case_id,arm),
 FOREIGN KEY(candidate_id,run_id) REFERENCES evolution_candidates(candidate_id,run_id));
CREATE UNIQUE INDEX shared_controls ON eval_executions(run_id,case_id,arm)
 WHERE arm!='CANDIDATE' OR split='HOLDOUT';
CREATE TABLE evolve_applies(
 apply_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, skill_key TEXT NOT NULL,
 before_bundle_sha256 TEXT NOT NULL, after_bundle_sha256 TEXT NOT NULL, backup_rel_path TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('APPLIED','ROLLED_BACK')), created_at TEXT NOT NULL,
 rollback_of TEXT UNIQUE REFERENCES evolve_applies(apply_id),
 CHECK((status='ROLLED_BACK')=(rollback_of IS NOT NULL)),
 FOREIGN KEY(candidate_id,before_bundle_sha256,after_bundle_sha256)
 REFERENCES evolution_candidates(candidate_id,parent_bundle_sha256,candidate_bundle_sha256));
CREATE UNIQUE INDEX once_per_candidate ON evolve_applies(candidate_id) WHERE status='APPLIED';
"""


def upgrade(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 3:
            return
        if version != 2 or [r[0] for r in db.execute("SELECT version FROM schema_version")] != [2]:
            raise ValueError("incompatible ledger")
        db.execute("DROP INDEX once_per_candidate")
        for table in TABLES:
            db.execute(f"ALTER TABLE {table} RENAME TO {table}_v2")
        for statement in DDL.split(";"):
            if statement.strip():
                db.execute(statement)
        for table in TABLES:
            db.execute(f"INSERT INTO {table} SELECT * FROM {table}_v2")
        for table in reversed(TABLES):
            db.execute(f"DROP TABLE {table}_v2")
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER immutable_{table}_{op} BEFORE {op} ON {table}
                    BEGIN SELECT RAISE(ABORT,'immutable'); END""")
        db.execute("""CREATE TRIGGER candidate_limit BEFORE INSERT ON evolution_candidates
            WHEN (SELECT status FROM evolution_runs WHERE run_id=NEW.run_id)!='RUNNING'
              OR (SELECT count(*) FROM evolution_candidates WHERE run_id=NEW.run_id)>=3
            BEGIN SELECT RAISE(ABORT,'candidate limit'); END""")
        db.execute("""CREATE TRIGGER version_binding BEFORE INSERT ON eval_executions
            WHEN NOT EXISTS(SELECT 1 FROM evolution_runs r LEFT JOIN evolution_candidates c
              ON c.run_id=r.run_id AND c.candidate_id=NEW.candidate_id
              WHERE r.run_id=NEW.run_id AND r.status='RUNNING' AND
              NEW.bound_bundle_sha256 IS CASE NEW.arm WHEN 'BASELINE' THEN r.base_bundle_sha256
                WHEN 'CANDIDATE' THEN c.candidate_bundle_sha256 ELSE NULL END)
            BEGIN SELECT RAISE(ABORT,'invalid binding'); END""")
        db.execute("""CREATE TRIGGER holdout_lock BEFORE INSERT ON eval_executions
            WHEN NEW.arm='CANDIDATE' AND NEW.split='HOLDOUT' AND EXISTS(
              SELECT 1 FROM eval_executions WHERE run_id=NEW.run_id AND split='HOLDOUT'
                AND arm='CANDIDATE' AND candidate_id!=NEW.candidate_id)
            BEGIN SELECT RAISE(ABORT,'holdout already assigned'); END""")
        db.execute("UPDATE schema_version SET version=3 WHERE version=2")
        db.execute("PRAGMA user_version=3")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("invalid migration")
