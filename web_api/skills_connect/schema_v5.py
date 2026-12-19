"""Append-only recipe, decision and paired evaluation ledgers. No v4 table rebuild."""
from hashlib import sha256
import json

from .managed import new_id, require

STRATEGIES = {
    "surgical_fix": "Fix only the smallest instruction responsible for the observed failures.",
    "trigger_precision": "Clarify when to activate, when to abstain and how to select a route.",
    "compact_generalize": "Remove redundant rules and express a short, general procedure.",
}

DDL = """
CREATE TABLE meta_strategies(
 strategy_id TEXT PRIMARY KEY NOT NULL, scope_id TEXT NOT NULL,
 family TEXT NOT NULL CHECK(length(family) BETWEEN 1 AND 64 AND family GLOB '[a-zA-Z_]*'
 AND family NOT GLOB '*[^a-zA-Z0-9_]*'),
 version INTEGER NOT NULL CHECK(typeof(version)='integer' AND version>0),
 parent_strategy_id TEXT, instruction TEXT NOT NULL CHECK(typeof(instruction)='text' AND
 length(CAST(instruction AS BLOB)) BETWEEN 1 AND 2048),
 strategy_sha256 TEXT NOT NULL CHECK(length(strategy_sha256)=64 AND strategy_sha256 NOT GLOB '*[^a-f0-9]*'),
 track_scope TEXT NOT NULL CHECK(track_scope IN ('ALL','TRIGGER_ROUTE','DETERMINISTIC_SANDBOX')),
 origin TEXT NOT NULL CHECK(origin IN ('BUILTIN','PROPOSED')), created_at TEXT NOT NULL,
 UNIQUE(scope_id,family,version), UNIQUE(scope_id,strategy_id), UNIQUE(scope_id,strategy_id,strategy_sha256),
 CHECK((origin='BUILTIN')=(parent_strategy_id IS NULL)),
 FOREIGN KEY(scope_id,parent_strategy_id) REFERENCES meta_strategies(scope_id,strategy_id));
CREATE TABLE meta_eval_runs(
 meta_run_id TEXT PRIMARY KEY NOT NULL, scope_id TEXT NOT NULL, candidate_strategy_id TEXT NOT NULL,
 baseline_strategy_id TEXT NOT NULL, runner_kind TEXT NOT NULL CHECK(runner_kind IN
 ('mock','openai','anthropic','codex-cli')), manifest_sha256 TEXT NOT NULL
 CHECK(length(manifest_sha256)=64 AND manifest_sha256 NOT GLOB '*[^a-f0-9]*'),
 budget_caps_json TEXT NOT NULL CHECK(json_valid(budget_caps_json)),
 budget_used_json TEXT NOT NULL CHECK(json_valid(budget_used_json)),
 status TEXT NOT NULL CHECK(status IN ('RUNNING','FINISHED','STOPPED_BUDGET')), gate_verdict TEXT,
 metrics_json TEXT NOT NULL CHECK(json_valid(metrics_json)), created_at TEXT NOT NULL, finished_at TEXT,
 CHECK((status='RUNNING')=(finished_at IS NULL) AND (status='RUNNING')=(gate_verdict IS NULL)),
 CHECK(candidate_strategy_id<>baseline_strategy_id),
 FOREIGN KEY(scope_id,candidate_strategy_id) REFERENCES meta_strategies(scope_id,strategy_id),
 FOREIGN KEY(scope_id,baseline_strategy_id) REFERENCES meta_strategies(scope_id,strategy_id));
CREATE TABLE meta_eval_items(
 item_id TEXT PRIMARY KEY NOT NULL, meta_run_id TEXT NOT NULL REFERENCES meta_eval_runs(meta_run_id),
 pair_index INTEGER NOT NULL CHECK(pair_index>=0), skill_key TEXT NOT NULL,
 suite_sha256 TEXT NOT NULL REFERENCES eval_suites(suite_sha256),
 baseline_run_id TEXT NOT NULL UNIQUE REFERENCES evolution_runs(run_id),
 candidate_run_id TEXT NOT NULL UNIQUE REFERENCES evolution_runs(run_id), baseline_verdict TEXT NOT NULL,
 candidate_verdict TEXT NOT NULL, holdout_pass_delta REAL CHECK(abs(holdout_pass_delta)<=1),
 metadata_token_delta INTEGER, evidence_level TEXT NOT NULL CHECK(evidence_level IN
 ('E3_VERSION_BOUND','E4_VERIFIED','E5_CONTROLLED_EVAL')), unknown_flag INTEGER NOT NULL CHECK(unknown_flag IN (0,1)),
 UNIQUE(meta_run_id,pair_index), UNIQUE(meta_run_id,skill_key), UNIQUE(meta_run_id,suite_sha256),
 CHECK(candidate_run_id<>baseline_run_id));
CREATE TABLE meta_dispositions(
 disp_id TEXT PRIMARY KEY NOT NULL, scope_id TEXT NOT NULL, strategy_id TEXT NOT NULL, strategy_sha256 TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('CANDIDATE','TRUSTED','DEGRADED','RETIRED')),
 reason_code TEXT NOT NULL CHECK(reason_code IN ('BUILTIN_SEED','META_EVAL_APPROVED',
 'AUTO_DEGRADED_3_STRIKES','MANUAL_ROLLBACK','MANUAL_RETIRE')),
 actor TEXT NOT NULL CHECK(actor IN ('HUMAN','SYSTEM')), evidence_run_id TEXT, created_at TEXT NOT NULL,
 FOREIGN KEY(scope_id,strategy_id,strategy_sha256) REFERENCES meta_strategies(scope_id,strategy_id,strategy_sha256),
 UNIQUE(strategy_id,evidence_run_id));
CREATE INDEX meta_history ON meta_dispositions(strategy_id);
CREATE INDEX meta_gates ON meta_eval_runs(scope_id,candidate_strategy_id);
"""

# Each comparison must refer to completed child runs on the same pinned source,
# suite and transport. A failed generation may have no candidate row.
PAIR = """
CREATE TRIGGER meta_pair BEFORE INSERT ON meta_eval_items WHEN NOT EXISTS(
 SELECT 1 FROM meta_eval_runs m JOIN evolution_runs a ON a.run_id=NEW.baseline_run_id
 JOIN evolution_runs b ON b.run_id=NEW.candidate_run_id
 WHERE m.meta_run_id=NEW.meta_run_id AND a.scope_id=m.scope_id AND b.scope_id=m.scope_id
 AND a.runner_kind=m.runner_kind AND b.runner_kind=m.runner_kind AND a.dry_run=0 AND b.dry_run=0
 AND a.skill_key=NEW.skill_key AND b.skill_key=NEW.skill_key AND a.base_bundle_sha256=b.base_bundle_sha256
 AND a.suite_id=NEW.suite_sha256 AND b.suite_id=NEW.suite_sha256
 AND a.gate_verdict=NEW.baseline_verdict AND b.gate_verdict=NEW.candidate_verdict
 AND (NEW.unknown_flag=1 OR (
   a.status='FINISHED' AND b.status='FINISHED'
   AND NOT EXISTS(SELECT 1 FROM eval_executions e WHERE e.run_id IN (a.run_id,b.run_id) AND e.unknown_flag)
   AND EXISTS(SELECT 1 FROM evolution_candidates c WHERE c.run_id=a.run_id
    AND json_extract(c.hypothesis_json,'$.policySnapshot.strategyId')=m.baseline_strategy_id
    AND json_extract(c.hypothesis_json,'$.policySnapshot.policyMode')='meta_eval')
   AND EXISTS(SELECT 1 FROM evolution_candidates c WHERE c.run_id=b.run_id
    AND json_extract(c.hypothesis_json,'$.policySnapshot.strategyId')=m.candidate_strategy_id
    AND json_extract(c.hypothesis_json,'$.policySnapshot.policyMode')='meta_eval'))))
BEGIN SELECT RAISE(ABORT,'unbound meta comparison'); END
"""

# A recipe with no disposition is a candidate. No fictitious approval reason at creation.
DECISION = """
CREATE TRIGGER meta_evidence BEFORE INSERT ON meta_dispositions
WHEN NOT (
 (NEW.state='TRUSTED' AND NEW.actor='SYSTEM' AND NEW.reason_code='BUILTIN_SEED'
 AND NEW.evidence_run_id IS NULL AND EXISTS(SELECT 1 FROM meta_strategies
 WHERE strategy_id=NEW.strategy_id AND origin='BUILTIN' AND version=1)
 AND NOT EXISTS(SELECT 1 FROM meta_dispositions WHERE strategy_id=NEW.strategy_id))
 OR (NEW.state='TRUSTED' AND NEW.actor='HUMAN' AND NEW.reason_code='META_EVAL_APPROVED'
 AND EXISTS(SELECT 1 FROM meta_eval_runs m WHERE m.meta_run_id=NEW.evidence_run_id
 AND m.scope_id=NEW.scope_id AND m.candidate_strategy_id=NEW.strategy_id
 AND m.status='FINISHED' AND m.gate_verdict='PROMOTE_READY'
 AND json_extract(m.metrics_json,'$.planned')>=2
 AND (SELECT count(*) FROM meta_eval_items i WHERE i.meta_run_id=m.meta_run_id
 AND i.unknown_flag=0)=json_extract(m.metrics_json,'$.planned')
 AND NOT EXISTS(SELECT 1 FROM meta_eval_items i WHERE i.meta_run_id=m.meta_run_id AND i.unknown_flag=1)))
 OR (NEW.state='DEGRADED' AND NEW.actor='SYSTEM' AND NEW.reason_code='AUTO_DEGRADED_3_STRIKES'
 AND EXISTS(SELECT 1 FROM evolution_runs r WHERE r.run_id=NEW.evidence_run_id
 AND r.scope_id=NEW.scope_id AND r.runner_kind<>'mock' AND r.dry_run=0 AND r.status='FINISHED'
 AND EXISTS(SELECT 1 FROM evolution_candidates c WHERE c.run_id=r.run_id
 AND c.status IN ('REJECT_OVERFIT','REJECT_REGRESSION')
 AND json_extract(c.hypothesis_json,'$.policySnapshot.strategyId')=NEW.strategy_id)))
 OR (NEW.state='RETIRED' AND NEW.actor='HUMAN' AND NEW.reason_code IN ('MANUAL_ROLLBACK','MANUAL_RETIRE')
 AND NEW.evidence_run_id IS NULL))
BEGIN SELECT RAISE(ABORT,'invalid meta evidence'); END
"""


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def insert(db, scope, family, parent, text, track, stamp):
    version = db.execute("SELECT coalesce(max(version),0)+1 FROM meta_strategies WHERE scope_id=? AND family=?",
                         (scope, family)).fetchone()[0]
    identity = new_id()
    sha = digest([family, version, parent, text])
    db.execute("INSERT INTO meta_strategies VALUES(?,?,?,?,?,?,?,?,?,?)",
               (identity, scope, family, version, parent, text, sha, track,
                "PROPOSED" if parent else "BUILTIN", stamp))
    return identity, sha, version


def seed(db, scope, stamp):
    for family, text in STRATEGIES.items():
        if not db.execute("SELECT 1 FROM meta_strategies WHERE scope_id=? AND family=? AND version=1",
                          (scope, family)).fetchone():
            identity, sha, _ = insert(db, scope, family, None, text, "ALL", stamp)
            db.execute("INSERT INTO meta_dispositions VALUES(?,?,?,?,'TRUSTED','BUILTIN_SEED','SYSTEM',NULL,?)",
                       (new_id(), scope, identity, sha, stamp))


def upgrade(db, scope, stamp):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        require(version in (4, 5) and [r[0] for r in db.execute("SELECT version FROM schema_version")] == [version])
        if version == 4:
            for sql in DDL.split(";"):
                if sql.strip():
                    db.execute(sql)
            db.execute(PAIR)
            db.execute(DECISION)
            for table in ("meta_strategies", "meta_dispositions", "meta_eval_runs", "meta_eval_items"):
                for op in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER immutable_{table}_{op} BEFORE {op} ON {table}
                        BEGIN SELECT RAISE(ABORT,'immutable'); END""")
            for row in db.execute("""SELECT scope_id FROM skill_snapshots UNION SELECT scope_id FROM skill_profiles
                                  UNION SELECT scope_id FROM evolution_mode_config"""):
                seed(db, row[0], stamp)
        seed(db, scope, stamp)
        if version == 4:
            require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
            db.execute("UPDATE schema_version SET version=5")
            db.execute("PRAGMA user_version=5")
