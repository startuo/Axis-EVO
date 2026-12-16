"""Transactional v1 upgrade. Never use executescript inside a live migration."""
import sqlite3

TRACKS = ("TRIGGER_ROUTE", "DETERMINISTIC_SANDBOX")
VERDICTS = ("STOPPED_BUDGET", "REJECT_BLOAT", "REJECT_OVERFIT_LINT", "REJECT_UNKNOWN_UNRESOLVED",
            "REJECT_OVERFIT", "REJECT_REGRESSION", "REJECT_NO_GAIN", "RETIRE_RECOMMENDED", "PROMOTE_READY")
EVIDENCE = ("E3_VERSION_BOUND", "E4_VERIFIED", "E5_CONTROLLED_EVAL")
DDL = f"""
ALTER TABLE inventory ADD COLUMN host_enabled INTEGER CHECK(host_enabled IN (0,1));
CREATE UNIQUE INDEX proposal_binding ON skill_proposals(id,scope_id,target_skill_key,base_bundle_sha256);
CREATE TABLE proposal_decisions(
 proposal_id INTEGER PRIMARY KEY, scope_id TEXT NOT NULL, skill_key TEXT NOT NULL,
 base_bundle_sha256 TEXT NOT NULL CHECK(length(base_bundle_sha256)=64),
 decision TEXT NOT NULL CHECK(decision IN ('APPROVED','REJECTED')), created_at TEXT NOT NULL,
 FOREIGN KEY(proposal_id,scope_id,skill_key,base_bundle_sha256)
 REFERENCES skill_proposals(id,scope_id,target_skill_key,base_bundle_sha256));
CREATE TABLE profile_applies(
 apply_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, profile TEXT NOT NULL,
 plan_sha256 TEXT NOT NULL CHECK(length(plan_sha256)=64),
 before_sha256 TEXT NOT NULL CHECK(length(before_sha256)=64),
 after_sha256 TEXT NOT NULL CHECK(length(after_sha256)=64),
 existed INTEGER NOT NULL CHECK(existed IN (0,1)), backup_rel_path TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('APPLIED','ROLLED_BACK')), created_at TEXT NOT NULL,
 rollback_of TEXT UNIQUE REFERENCES profile_applies(apply_id),
 CHECK((status='ROLLED_BACK')=(rollback_of IS NOT NULL)),
 FOREIGN KEY(scope_id,profile) REFERENCES skill_profiles(scope_id,profile));
CREATE TABLE eval_suites(
 suite_id TEXT PRIMARY KEY, track TEXT NOT NULL CHECK(track IN {TRACKS}),
 suite_sha256 TEXT NOT NULL UNIQUE CHECK(length(suite_sha256)=64),
 train_count INTEGER NOT NULL CHECK(train_count>0), holdout_count INTEGER NOT NULL CHECK(holdout_count>0),
 created_at TEXT NOT NULL, UNIQUE(suite_id,track));
CREATE TABLE evolution_runs(
 run_id TEXT PRIMARY KEY, scope_id TEXT NOT NULL, proposal_id INTEGER NOT NULL REFERENCES proposal_decisions(proposal_id),
 skill_key TEXT NOT NULL, base_bundle_sha256 TEXT NOT NULL CHECK(length(base_bundle_sha256)=64),
 track TEXT NOT NULL CHECK(track IN {TRACKS}), suite_id TEXT NOT NULL,
 runner_kind TEXT NOT NULL CHECK(runner_kind IN ('mock','openai','anthropic')),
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
 REFERENCES skill_proposals(id,scope_id,target_skill_key,base_bundle_sha256));
CREATE TABLE evolution_candidates(
 candidate_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
 parent_bundle_sha256 TEXT NOT NULL, candidate_bundle_sha256 TEXT NOT NULL CHECK(length(candidate_bundle_sha256)=64),
 hypothesis_json TEXT NOT NULL CHECK(json_valid(hypothesis_json)),
 text_change_ratio REAL NOT NULL CHECK(text_change_ratio BETWEEN 0 AND 1),
 size_ratio REAL NOT NULL CHECK(size_ratio>=0), gso_lint_json TEXT NOT NULL CHECK(json_valid(gso_lint_json)),
 staged_rel_path TEXT, status TEXT NOT NULL CHECK(status IN {VERDICTS}),
 UNIQUE(candidate_id,run_id), UNIQUE(candidate_id,parent_bundle_sha256,candidate_bundle_sha256),
 FOREIGN KEY(run_id,parent_bundle_sha256) REFERENCES evolution_runs(run_id,base_bundle_sha256));
CREATE TABLE eval_executions(
 exec_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES evolution_runs(run_id), candidate_id TEXT NOT NULL,
 arm TEXT NOT NULL CHECK(arm IN ('NO_SKILL','BASELINE','CANDIDATE')), case_id TEXT NOT NULL,
 split TEXT NOT NULL CHECK(split IN ('TRAIN','HOLDOUT')), bound_bundle_sha256 TEXT,
 passed INTEGER NOT NULL CHECK(passed IN (0,1)), unknown_flag INTEGER NOT NULL CHECK(unknown_flag IN (0,1)),
 turns INTEGER NOT NULL CHECK(turns>=0), all_tokens INTEGER NOT NULL CHECK(all_tokens>=0),
 uncached_tokens INTEGER NOT NULL CHECK(uncached_tokens BETWEEN 0 AND all_tokens),
 wall_ms INTEGER NOT NULL CHECK(wall_ms>=0), receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256)=64),
 evidence_level TEXT NOT NULL CHECK(evidence_level IN {EVIDENCE}),
 CHECK(passed+unknown_flag<=1 AND (unknown_flag=1)=(evidence_level='E3_VERSION_BOUND')),
 CHECK((arm='NO_SKILL')=(bound_bundle_sha256 IS NULL)),
 CHECK(bound_bundle_sha256 IS NULL OR length(bound_bundle_sha256)=64),
 UNIQUE(run_id,case_id,arm), FOREIGN KEY(candidate_id,run_id) REFERENCES evolution_candidates(candidate_id,run_id));
CREATE TABLE evolve_applies(
 apply_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, skill_key TEXT NOT NULL,
 before_bundle_sha256 TEXT NOT NULL, after_bundle_sha256 TEXT NOT NULL, backup_rel_path TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('APPLIED','ROLLED_BACK')), created_at TEXT NOT NULL,
 rollback_of TEXT UNIQUE REFERENCES evolve_applies(apply_id),
 CHECK((status='ROLLED_BACK')=(rollback_of IS NOT NULL)),
 FOREIGN KEY(candidate_id,before_bundle_sha256,after_bundle_sha256)
 REFERENCES evolution_candidates(candidate_id,parent_bundle_sha256,candidate_bundle_sha256));
CREATE UNIQUE INDEX once_per_candidate ON evolve_applies(candidate_id) WHERE status='APPLIED';
UPDATE schema_version SET version=2 WHERE version=1;
PRAGMA user_version=2;
"""


def upgrade(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 2:
            return
        if version != 1 or [r[0] for r in db.execute("SELECT version FROM schema_version")] != [1]:
            raise ValueError("incompatible ledger")
        for statement in DDL.split(";"):
            if statement.strip():
                db.execute(statement)
        for table in ("proposal_decisions", "profile_applies", "eval_suites", "evolution_candidates",
                      "eval_executions", "evolve_applies"):
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER immutable_{table}_{op} BEFORE {op} ON {table}
                    BEGIN SELECT RAISE(ABORT,'immutable'); END""")
        db.execute("""CREATE TRIGGER decision BEFORE INSERT ON proposal_decisions
            WHEN (SELECT status FROM skill_proposals WHERE id=NEW.proposal_id)!='PENDING'
            BEGIN SELECT RAISE(ABORT,'already decided'); END""")
        db.execute("""CREATE TRIGGER only_decision BEFORE UPDATE OF status ON skill_proposals
            WHEN OLD.status!='PENDING' OR NOT EXISTS(SELECT 1 FROM proposal_decisions
                 WHERE proposal_id=OLD.id AND decision=NEW.status)
            BEGIN SELECT RAISE(ABORT,'missing approval'); END""")
        db.execute("""CREATE TRIGGER transition AFTER INSERT ON proposal_decisions
            BEGIN UPDATE skill_proposals SET status=NEW.decision WHERE id=NEW.proposal_id; END""")
        db.execute("""CREATE TRIGGER approved_run BEFORE INSERT ON evolution_runs
            WHEN NOT EXISTS(SELECT 1 FROM proposal_decisions
                 WHERE proposal_id=NEW.proposal_id AND decision='APPROVED')
            BEGIN SELECT RAISE(ABORT,'missing approval'); END""")
        db.execute("""CREATE TRIGGER version_binding BEFORE INSERT ON eval_executions
            WHEN NOT EXISTS(SELECT 1 FROM evolution_candidates c JOIN evolution_runs r USING(run_id)
              WHERE c.candidate_id=NEW.candidate_id AND r.status='RUNNING' AND
              NEW.bound_bundle_sha256 IS CASE NEW.arm WHEN 'BASELINE' THEN c.parent_bundle_sha256
                WHEN 'CANDIDATE' THEN c.candidate_bundle_sha256 ELSE NULL END)
            BEGIN SELECT RAISE(ABORT,'invalid binding'); END""")
        db.execute("""CREATE TRIGGER frozen_run BEFORE UPDATE ON evolution_runs WHEN OLD.status!='RUNNING'
            BEGIN SELECT RAISE(ABORT,'immutable'); END""")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("invalid migration")
