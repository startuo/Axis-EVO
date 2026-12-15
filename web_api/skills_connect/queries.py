"""Read projections shared by CLI, MCP and the desktop."""
from collections import defaultdict
from datetime import timedelta
import json

from .auditor import audit
from .ledger import now

UNVERIFIED = dict.fromkeys(("E3_VERSION_BOUND", "E4_VERIFIED", "E5_CONTROLLED_EVAL"), "UNVERIFIED")


def activity(db, scope, days):
    if type(days) is not int or not 1 <= days <= 3650:
        raise ValueError("invalid window")
    end = now()
    start = end - timedelta(days=days)
    events = defaultdict(list)
    for row in db.execute("""SELECT DISTINCT skill_key,session_hash AS sessionHash,observed_at AS observedAt,
            signal_kind AS signalKind,host,evidence_level AS evidenceLevel FROM skill_observations
            WHERE scope_id=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at DESC""",
                          (scope, start.isoformat(), end.isoformat())):
        event = dict(row)
        events[event.pop("skill_key")].append(event)
    return events


def report(db, scope, days=60):
    events = activity(db, scope, days)
    items = []
    for r in db.execute("""SELECT s.*,i.host_enabled FROM inventory i JOIN skill_snapshots s ON s.id=i.snapshot_id
                            WHERE i.scope_id=? ORDER BY s.name,s.skill_key""", (scope,)):
        key = r["skill_key"]
        seen = events[key]
        issues = json.loads(r["issues_json"])
        items.append({
            "name": r["name"], "skillKey": key, "sourceAlias": r["source_alias"], "scope": r["scope"],
            "host": r["host"], "hostEnabled": None if r["host_enabled"] is None else bool(r["host_enabled"]),
             "class": r["category"], "bundleSha256": r["bundle_sha256"],
            "skillMdSha256": r["skill_md_sha256"], "snapshotId": r["id"], "capturedAt": r["captured_at"],
            "fileCount": r["file_count"], "companions": r["file_count"]-int(bool(r["skill_md_sha256"])),
            "totalBytes": r["total_bytes"], "metadataTokens": r["metadata_tokens"], "bodyTokens": r["body_tokens"],
            "healthStatus": r["health_status"], "hardRuleCount": r["hard_rule_count"],
            "hardRuleDensity": round(100*r["hard_rule_count"]/max(1, r["body_tokens"]), 3),
            "scaffoldingRatio": r["scaffolding_ratio"], "words": json.loads(r["keywords_json"]), "issues": issues,
            "activations": len(seen), "lastActive": seen[0]["observedAt"] if seen else None,
            "evidenceLevel": "E0_INSTALLED" if issues else "E2_OBSERVED_ACTIVE" if seen else "E1_DISCOVERED",
            "higherEvidence": UNVERIFIED})
    coverage = dict(db.execute("""SELECT count(*) AS logFiles,coalesce(sum(dropped),0) AS skippedLines
                                  FROM session_cache WHERE scope_id=?""", (scope,)).fetchone())
    return audit(items, days, coverage)


def evidence(db, scope, skill, days=60):
    events = activity(db, scope, days)
    found = db.execute("""SELECT s.skill_key,s.source_alias FROM inventory i JOIN skill_snapshots s
        ON s.id=i.snapshot_id WHERE i.scope_id=? AND (s.skill_key=? OR s.name=?)""", (scope, skill, skill)).fetchall()
    if not found:
        raise ValueError("unknown skill")
    return {"higherEvidence": UNVERIFIED, "events": [
        dict(e, skillKey=r[0], sourceAlias=r[1]) for r in found for e in events[r[0]]]}


def versions(db, scope, skill):
    rows = db.execute("""SELECT s.*,i.host_enabled,i.snapshot_id IS NOT NULL AS current FROM skill_snapshots s
        LEFT JOIN inventory i ON i.snapshot_id=s.id WHERE s.scope_id=? AND (s.name=? OR s.skill_key=?)
        ORDER BY current DESC,s.id DESC""", (scope, skill, skill)).fetchall()
    if not rows:
        raise ValueError("unknown version")
    return [{"id": r["id"], "name": r["name"], "skillKey": r["skill_key"], "sourceAlias": r["source_alias"],
             "current": bool(r["current"]), "hostEnabled": None if r["host_enabled"] is None else bool(r["host_enabled"]),
              "bundleSha256": r["bundle_sha256"], "skillMdSha256": r["skill_md_sha256"],
             "bodySha256": r["body_sha256"], "bodyTokens": r["body_tokens"], "capturedAt": r["captured_at"],
             "issues": json.loads(r["issues_json"]), "files": json.loads(r["file_manifest_json"])} for r in rows]


def diff(db, scope, skill, a=None, b=None):
    rows = [r for r in versions(db, scope, skill) if r["bundleSha256"]]

    def pick(selector, exclude=None):
        for r in rows:
            if r is not exclude and selector in (None, str(r["id"]), r["sourceAlias"], r["bundleSha256"], r["skillKey"]):
                return r
        raise ValueError("two versions required")

    left = pick(a)
    right = pick(b, left)
    x, y = [{f["path"]: f["sha256"] for f in row["files"]} for row in (left, right)]
    return {"a": left["id"], "b": right["id"], "sameBundle": left["bundleSha256"] == right["bundleSha256"],
            "markdownChanged": left["skillMdSha256"] != right["skillMdSha256"],
            "bodyChanged": left["bodySha256"] != right["bodySha256"],
            "bodyTokenDelta": right["bodyTokens"]-left["bodyTokens"],
            "changes": [{"path": p, "change": "added" if p not in x else "removed" if p not in y else "modified"}
                        for p in sorted(x.keys() | y.keys()) if x.get(p) != y.get(p)]}
