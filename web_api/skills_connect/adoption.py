"""Adopt one entry-point change. Never swap or move the host directory."""
import json
import shutil

from . import ledger
from .managed import asset, bundle, locate, new_id, require, transaction
from .scanner import manifest


def candidate(db, scope, identity):
    row = db.execute("""SELECT c.*, r.skill_key,r.dry_run FROM evolution_candidates c
        JOIN evolution_runs r ON r.run_id=c.run_id WHERE r.scope_id=? AND c.candidate_id=?""",
                     (scope, identity)).fetchone()
    require(row is not None)
    return row


def diff(db, scope, identity):
    row = candidate(db, scope, identity)
    return {"candidateId": identity, "skillKey": row["skill_key"], "parentBundleSha256": row["parent_bundle_sha256"],
            "candidateBundleSha256": row["candidate_bundle_sha256"], "status": row["status"],
            "textChangeRatio": row["text_change_ratio"], "bodySizeRatio": row["size_ratio"],
            "hypothesis": json.loads(row["hypothesis_json"]),
            "lint": json.loads(row["gso_lint_json"]), "staged": bool(row["staged_rel_path"]),
            "changes": [] if row["parent_bundle_sha256"] == row["candidate_bundle_sha256"]
            else [{"path": "SKILL.md", "change": "modified"}]}


def _swap(commit, target, source, before, after):
    original, replacement = manifest(target), manifest(source)
    require(original[0] == before and replacement[0] == after)
    # The candidate may change SKILL.md only. The predicted complete bundle must match.
    require(manifest(target, replacement=replacement[3])[0] == after)
    commit(target/"SKILL.md", original[3], replacement[3], lambda: require(bundle(target) == before))
    require(bundle(target) == after)


def apply(db, roots, identity, approval):
    with transaction(db) as commit:
        row = candidate(db, roots.scope_id, identity)
        require(row["status"] == "PROMOTE_READY" and row["staged_rel_path"] and not row["dry_run"]
                and row["candidate_bundle_sha256"] == approval)
        key, parent = row["skill_key"], row["parent_bundle_sha256"]
        target = locate(roots, [key])[key]
        stage = asset(db, roots, "stage", identity)
        require(bundle(target) == parent and bundle(stage) == approval)
        apply_id = new_id()
        backup = asset(db, roots, "backups", apply_id)
        shutil.copytree(target, backup, symlinks=True)
        require(bundle(backup) == parent)
        db.execute("""INSERT INTO evolve_applies VALUES(?,?,?,?,?,?,'APPLIED',?,NULL)""",
                   (apply_id, identity, key, parent, approval, "backups/"+apply_id, ledger.now().isoformat()))
        _swap(commit, target, stage, parent, approval)
    return {"applyId": apply_id, "status": "APPLIED", "bundleSha256": approval}


def rollback(db, roots, apply_id):
    with transaction(db) as commit:
        row = db.execute("""SELECT a.* FROM evolve_applies a JOIN evolution_candidates c USING(candidate_id)
            JOIN evolution_runs r USING(run_id) WHERE a.apply_id=? AND a.status='APPLIED' AND r.scope_id=?""",
                         (apply_id, roots.scope_id)).fetchone()
        require(row is not None)
        key, before, after = row["skill_key"], row["before_bundle_sha256"], row["after_bundle_sha256"]
        backup = asset(db, roots, "backups", apply_id)
        target = locate(roots, [key])[key]
        db.execute("""INSERT INTO evolve_applies VALUES(?,?,?,?,?,?,'ROLLED_BACK',?,?)""",
                   (new_id(), row["candidate_id"], key, before, after, row["backup_rel_path"],
                    ledger.now().isoformat(), apply_id))
        _swap(commit, target, backup, after, before)
    return {"applyId": apply_id, "status": "ROLLED_BACK", "bundleSha256": before}
