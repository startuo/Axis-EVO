"""SQLite v5. Snapshots are immutable, inventory points only to the last complete scan."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3

from .codex_observer import observe
from .paths import identifier
from .scanner import discover
from . import schema_v2, schema_v3, schema_v4, schema_v5

MODES = ("AUDIT_ONLY", "STRICT_GATE", "EVOLVE_SKILL", "META_RSI")
LEGACY = {"OFF": "AUDIT_ONLY", "OBSERVE": "AUDIT_ONLY", "AUTO": "STRICT_GATE"}
TYPES = ("PRUNE", "RETIRE", "DEDUPLICATE", "PROFILE_TOGGLE", "EVOLVE_HYPOTHESIS")
REASONS = ("STATIC_BLOAT", "SAME_BUNDLE", "SCAFFOLD_NO_SIGNAL", "HIGH_METADATA_NO_SIGNAL", "MANUAL_REVIEW")
CAPS = {"maxCalls": 100, "maxTokens": 1000000, "maxCostMicros": 10000000}
SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO schema_version VALUES (1);
CREATE TABLE IF NOT EXISTS skill_snapshots(
 id INTEGER PRIMARY KEY, scope_id TEXT NOT NULL, skill_key TEXT NOT NULL, name TEXT NOT NULL,
 bundle_sha256 TEXT, skill_md_sha256 TEXT, body_sha256 TEXT NOT NULL, file_manifest_json TEXT NOT NULL,
 host TEXT NOT NULL DEFAULT 'codex', scope TEXT NOT NULL, source_alias TEXT NOT NULL, category TEXT NOT NULL,
 file_count INTEGER NOT NULL, total_bytes INTEGER NOT NULL,
 metadata_tokens INTEGER NOT NULL, body_tokens INTEGER NOT NULL, health_status TEXT NOT NULL,
 hard_rule_count INTEGER NOT NULL, scaffolding_ratio REAL NOT NULL, issues_json TEXT NOT NULL,
 keywords_json TEXT NOT NULL, captured_at TEXT NOT NULL, UNIQUE(scope_id,skill_key,id));
CREATE TRIGGER IF NOT EXISTS frozen_update BEFORE UPDATE ON skill_snapshots
 BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS frozen_delete BEFORE DELETE ON skill_snapshots
 BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TABLE IF NOT EXISTS inventory(scope_id TEXT, skill_key TEXT, snapshot_id INTEGER,
 PRIMARY KEY(scope_id,skill_key), FOREIGN KEY(scope_id,skill_key,snapshot_id)
 REFERENCES skill_snapshots(scope_id,skill_key,id));
CREATE TABLE IF NOT EXISTS session_cache(scope_id TEXT,file_id TEXT,mtime_ns INTEGER,size INTEGER,
 catalog TEXT,dropped INTEGER,PRIMARY KEY(scope_id,file_id));
CREATE TABLE IF NOT EXISTS skill_observations(
 scope_id TEXT, file_id TEXT, skill_key TEXT, session_hash TEXT, observed_at TEXT, signal_kind TEXT,
 evidence_level TEXT NOT NULL DEFAULT 'E2_OBSERVED_ACTIVE' CHECK(evidence_level IN
 ('E0_INSTALLED','E1_DISCOVERED','E2_OBSERVED_ACTIVE','E3_VERSION_BOUND','E4_VERIFIED','E5_CONTROLLED_EVAL')),
 host TEXT NOT NULL DEFAULT 'codex', FOREIGN KEY(scope_id,file_id)
 REFERENCES session_cache(scope_id,file_id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS obs_window ON skill_observations(scope_id,observed_at,skill_key);
CREATE TABLE IF NOT EXISTS skill_proposals(
 id INTEGER PRIMARY KEY, scope_id TEXT NOT NULL, proposal_type TEXT NOT NULL CHECK(proposal_type IN {TYPES}),
 target_skill_key TEXT NOT NULL, base_bundle_sha256 TEXT NOT NULL, rationale TEXT NOT NULL CHECK(rationale IN {REASONS}),
 status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REJECTED')), created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS pending_proposal ON skill_proposals(
 scope_id,proposal_type,target_skill_key,base_bundle_sha256) WHERE status='PENDING';
CREATE TABLE IF NOT EXISTS skill_profiles(scope_id TEXT, profile TEXT, enabled_json TEXT NOT NULL,
 disabled_json TEXT NOT NULL, PRIMARY KEY(scope_id,profile));
CREATE TABLE IF NOT EXISTS evolution_mode_config(scope_id TEXT PRIMARY KEY,
 mode TEXT NOT NULL CHECK(mode IN {MODES}), max_calls INTEGER NOT NULL CHECK(max_calls BETWEEN 0 AND {CAPS['maxCalls']}),
 max_tokens INTEGER NOT NULL CHECK(max_tokens BETWEEN 0 AND {CAPS['maxTokens']}),
 max_cost_micros INTEGER NOT NULL CHECK(max_cost_micros BETWEEN 0 AND {CAPS['maxCostMicros']}));
PRAGMA user_version=1;
COMMIT;
"""


def now():
    return datetime.now(timezone.utc)


@contextmanager
def connect(roots, path=None, *, readonly=False, existing=False):
    db_path = roots.database(path)
    empty = (readonly or existing) and not db_path.exists()
    if not readonly and not existing:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    db = (sqlite3.connect(":memory:") if empty else
          sqlite3.connect(db_path.as_uri()+"?mode=ro", uri=True) if readonly else
          sqlite3.connect(db_path, timeout=10))
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if (empty or not (readonly or existing)) and version == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        if not empty and db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            raise ValueError("incompatible ledger")
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            if readonly and not empty:
                # Preview v1 without upgrading the user's database on a query.
                copy = sqlite3.connect(":memory:")
                db.backup(copy)
                db.close()
                db = copy
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
            schema_v2.upgrade(db)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 2 and not (readonly or existing):
            schema_v3.upgrade(db)
            version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 3 and not (readonly or existing):
            schema_v4.upgrade(db)
            version = db.execute("PRAGMA user_version").fetchone()[0]
        if version in (4, 5) and not (readonly or existing):
            schema_v5.upgrade(db, roots.scope_id, now().isoformat())
            version = db.execute("PRAGMA user_version").fetchone()[0]
        if (version not in (2, 3, 4, 5) or
                [r[0] for r in db.execute("SELECT version FROM schema_version")] != [version]):
            raise ValueError("incompatible ledger")
        db.execute("PRAGMA recursive_triggers=ON")
        if readonly:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
        yield db
    finally:
        db.close()


def scan(db, roots):
    snapshots = list(discover(roots))
    scope = roots.scope_id
    captured = now().isoformat()
    with db:
        db.execute("DELETE FROM inventory WHERE scope_id=?", (scope,))
        for snap in snapshots:
            fields = dict(snap.fields, scope_id=scope, captured_at=captured)
            prior = db.execute("""SELECT id,bundle_sha256,issues_json FROM skill_snapshots
                WHERE scope_id=? AND skill_key=? ORDER BY id DESC LIMIT 1""", (scope, fields["skill_key"])).fetchone()
            if prior and all(fields[k] == prior[k] for k in ("bundle_sha256", "issues_json")):
                sid = prior["id"]
            else:
                columns = ",".join(fields)
                params = ",".join(":"+k for k in fields)
                sid = db.execute(f"INSERT INTO skill_snapshots({columns}) VALUES({params})", fields).lastrowid
            db.execute("INSERT INTO inventory VALUES(?,?,?,?)", (scope, fields["skill_key"], sid, snap.enabled))
        stats = observe(db, roots, snapshots)
    return {"snapshots": len(snapshots), "logs": stats, "scannedAt": captured}


def mode(db, scope):
    row = db.execute("SELECT * FROM evolution_mode_config WHERE scope_id=?", (scope,)).fetchone()
    return {"mode": row["mode"] if row else MODES[0], "maxCalls": row["max_calls"] if row else 0,
            "maxTokens": row["max_tokens"] if row else 0, "maxCostMicros": row["max_cost_micros"] if row else 0,
            "executionEnabled": bool(row and row["mode"] in MODES[2:] and row["max_calls"] and row["max_tokens"]),
            "executionRequires": "EXPLICIT_CLI", "reserved": [], "metaRsiPhase": 3, "legacyModeMap": LEGACY}


def set_mode(db, scope, config):
    if (not config.keys() <= {"mode", *CAPS} or config.get("mode") not in MODES or
            any(type(config.get(k, 0)) is not int or not 0 <= config.get(k, 0) <= cap for k, cap in CAPS.items())):
        raise ValueError("invalid mode or budget")
    with db:
        db.execute("INSERT OR REPLACE INTO evolution_mode_config VALUES(?,?,?,?,?)",
                   (scope, config["mode"], *(config.get(k, 0) for k in CAPS)))
    return mode(db, scope)


def profiles(db, scope, profile=None):
    result = []
    for row in db.execute("SELECT * FROM skill_profiles WHERE scope_id=? ORDER BY profile", (scope,)):
        if profile is None or profile == row["profile"]:
            result.append({"profile": row["profile"], "enable": json.loads(row["enabled_json"]),
                           "disable": json.loads(row["disabled_json"])})
    if profile is not None and not result:
        raise ValueError("unknown profile")
    return {"profiles": result, "applied": False}


def save_profile(db, scope, name, enable, disable):
    known = {r[0] for r in db.execute("SELECT skill_key FROM inventory WHERE scope_id=?", (scope,))}
    if not identifier(name) or set(enable) & set(disable) or not set(enable+disable) <= known:
        raise ValueError("invalid profile")
    with db:
        db.execute("""INSERT INTO skill_profiles VALUES(?,?,?,?) ON CONFLICT(scope_id,profile)
                   DO UPDATE SET enabled_json=excluded.enabled_json,disabled_json=excluded.disabled_json""",
                   (scope, name, json.dumps(sorted(set(enable))), json.dumps(sorted(set(disable)))))
    return profiles(db, scope, name)


def proposals(db, scope, *, pending=True):
    return {"items": [dict(r) for r in db.execute("""SELECT id,proposal_type AS proposalType,
        target_skill_key AS skillKey,base_bundle_sha256 AS baseBundleSha256,rationale,status,created_at AS createdAt
        FROM skill_proposals WHERE scope_id=? AND (NOT ? OR status='PENDING') ORDER BY id DESC""", (scope, pending))]}


def propose(db, scope, skillKey, proposalType, baseBundleSha256, rationale="MANUAL_REVIEW"):
    if proposalType not in TYPES or rationale not in REASONS:
        raise ValueError("invalid proposal")
    with db:
        db.execute("BEGIN IMMEDIATE")
        exists = db.execute("""SELECT 1 FROM inventory i JOIN skill_snapshots s ON s.id=i.snapshot_id
            WHERE i.scope_id=? AND i.skill_key=? AND s.bundle_sha256=? AND s.issues_json='[]'""",
                            (scope, skillKey, baseBundleSha256)).fetchone()
        if not exists:
            raise ValueError("missing or stale version")
        key = (scope, proposalType, skillKey, baseBundleSha256)
        db.execute("""INSERT OR IGNORE INTO skill_proposals(scope_id,proposal_type,target_skill_key,
            base_bundle_sha256,rationale,created_at) VALUES(?,?,?,?,?,?)""", (*key, rationale, now().isoformat()))
        pid = db.execute("""SELECT id FROM skill_proposals WHERE scope_id=? AND proposal_type=?
            AND target_skill_key=? AND base_bundle_sha256=? AND status='PENDING'""", key).fetchone()[0]
    return {"id": pid, "status": "PENDING", "applied": False}


def decide(db, scope, proposal_id, decision):
    with db:
        db.execute("BEGIN IMMEDIATE")
        result = db.execute("""INSERT INTO proposal_decisions
            SELECT id,scope_id,target_skill_key,base_bundle_sha256,?,? FROM skill_proposals
            WHERE id=? AND scope_id=? AND status='PENDING'""",
                            (decision, now().isoformat(), proposal_id, scope))
        if result.rowcount != 1:
            raise ValueError("missing pending proposal")
    return {"id": proposal_id, "status": decision}
