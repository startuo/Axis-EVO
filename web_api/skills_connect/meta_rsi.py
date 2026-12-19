"""Deterministic cross-run scheduling from resolved, version-bound receipts only."""
from collections import defaultdict
import json
from math import log, sqrt
from statistics import fmean

from . import ledger
from .managed import new_id, require
from .schema_v5 import STRATEGIES

BAD = ("REJECT_REGRESSION", "REJECT_OVERFIT")
SYMPTOMS = ("MISSED_TRIGGER", "FALSE_POSITIVE", "WRONG_ROUTE", "CHECK_FAILED", "PARSE_ERROR", "UNVERIFIED")


def bucket(kind):
    return "mock" if kind == "mock" else "real"


def symptom(failures):
    return max((s for s in SYMPTOMS if failures.get(s)), key=failures.get, default="NONE")


def strategies(db, scope):
    return [dict(row) for row in db.execute("""
        SELECT s.*, coalesce(d.state,'CANDIDATE') AS state,d.reason_code,d.created_at AS decided,
          (SELECT max(t.created_at) FROM meta_dispositions t WHERE t.strategy_id=s.strategy_id
           AND t.state='TRUSTED') AS trusted_at, m.runner_kind='mock' AS mock_only
        FROM meta_strategies s LEFT JOIN meta_dispositions d ON d.rowid=(
          SELECT max(h.rowid) FROM meta_dispositions h WHERE h.strategy_id=s.strategy_id)
        LEFT JOIN meta_eval_runs m ON m.meta_run_id=d.evidence_run_id
        WHERE s.scope_id=? ORDER BY s.rowid""", (scope,))]


def pool(db, scope, kind, track, adaptive):
    result = [s for s in strategies(db, scope)
              if s["state"] == "TRUSTED" and s["track_scope"] in ("ALL", track)
              and (adaptive or s["origin"] == "BUILTIN")
              and (kind == "mock" or not s["mock_only"])]
    require(result)
    return result


def history(db, scope, recipes, group):
    """Use candidate-level evidence, never attribute a winner's holdout to its siblings."""
    rows = defaultdict(list)
    ids = {s["strategy_id"]: s["strategy_sha256"] for s in recipes}
    builtins = {s["family"]: s["strategy_id"] for s in recipes if s["origin"] == "BUILTIN"}
    for r in db.execute("""SELECT r.run_id,r.finished_at,r.track,r.skill_key,r.metrics_json,c.hypothesis_json,
          c.status, (SELECT max(e.evidence_level) FROM eval_executions e
                     WHERE e.run_id=r.run_id AND e.candidate_id=c.candidate_id) AS evidence
        FROM evolution_runs r JOIN evolution_candidates c USING(run_id)
        WHERE r.scope_id=? AND (r.runner_kind='mock')=? AND r.dry_run=0 AND r.status='FINISHED'
          AND r.gate_verdict<>'REJECT_UNKNOWN_UNRESOLVED'
          AND NOT json_extract(r.budget_used_json,'$.usageUnknown')
          AND NOT EXISTS(SELECT 1 FROM eval_executions e WHERE e.run_id=r.run_id AND e.unknown_flag)
          AND EXISTS(SELECT 1 FROM eval_executions e WHERE e.run_id=r.run_id AND e.arm='BASELINE')
        ORDER BY r.finished_at,c.rowid""", (scope, group == "mock")):
        h = json.loads(r["hypothesis_json"])
        snap = h.get("policySnapshot")
        if snap:
            identity = snap["strategyId"]
            if ids.get(identity) != snap["strategySha256"] or snap["runnerBucket"] != group:
                continue
        else:  # v3/v4 fixed policies only
            identity = builtins.get(h.get("strategy"))
        if not identity or h.get("source") == "file":
            continue
        # Bloat is a static rejection after a verified control. Count it separately, never as a trial.
        if not r["evidence"] and r["status"] != "REJECT_BLOAT":
            continue
        hold = json.loads(r["metrics_json"]).get("HOLDOUT") if h.get("selected") else None
        delta = hold["CANDIDATE"]["passRate"] - hold["BASELINE"]["passRate"] if hold else None
        rows[identity].append(dict(run=r["run_id"], time=r["finished_at"], track=r["track"],
                                   skill=r["skill_key"], symptom=symptom(h.get("diagnostics", {})),
                                   verdict=r["status"], evidence=r["evidence"], gain=delta,
                                   tokens=h["delta"]["metadataTokenDelta"],
                                   metaEval=bool(snap and snap.get("policyMode") == "meta_eval")))
    return rows


def streak(recipe, rows):
    n = 0
    for row in rows:
        if row.get("metaEval") or not recipe["trusted_at"] or row["time"] <= recipe["trusted_at"]:
            continue
        if row["verdict"] in BAD:
            n += 1
        elif row["evidence"] == "E5_CONTROLLED_EVAL":
            n = 0
    return n


def summarize(rows):
    trials = [x for x in rows if x["evidence"]]
    gains = [x["gain"] for x in trials if x["gain"] is not None]
    wins = sum(x["verdict"] == "PROMOTE_READY" for x in trials)
    return dict(trials=len(trials), wins=wins, winRate=wins/len(trials) if trials else None,
                holdoutTrials=len(gains), meanHoldoutPassDelta=fmean(gains) if gains else None,
                meanMetadataTokenDelta=fmean(x["tokens"] for x in trials) if trials else None,
                rejections={code: sum(x["verdict"] == code for x in rows) for code in (*BAD, "REJECT_BLOAT")})


def select(db, scope, runner, track, failures, recipes, count, mode):
    group, key = bucket(runner.kind), symptom(failures)
    adaptive = mode == "adaptive"
    prior = history(db, scope, recipes, group) if adaptive else {}
    scores = []
    for s in recipes:
        rows = [r for r in prior.get(s["strategy_id"], ()) if r["track"] == track and r["evidence"]]
        exact = [r for r in rows if r["symptom"] == key]
        stats = summarize(exact if len(exact) >= 2 else rows)
        n = stats["trials"]
        penalty = sum(stats["rejections"][k] for k in BAD)/(n+1)
        reward = (stats["wins"] + 1)/(n+2) + (stats["meanHoldoutPassDelta"] or 0)
        scores.append(dict(strategyId=s["strategy_id"], strategySha256=s["strategy_sha256"],
                           priorKey=key if len(exact) >= 2 else "*", trials=n,
                           ucbScore=reward-penalty if adaptive else None))
    if adaptive:
        total = sum(row["trials"] for row in scores)
        for row in scores:
            row["ucbScore"] += sqrt(2*log(total+1)/(row["trials"]+1))
        scores.sort(key=lambda row: -row["ucbScore"])  # ties retain immutable insertion order
    by_id = {s["strategy_id"]: s for s in recipes}
    return [(by_id[row["strategyId"]], dict(row, policyMode=mode, runnerBucket=group, track=track,
             symptomKey=key, rank=i+1, ranking=scores)) for i, row in enumerate(scores[:count])]


def disposition(db, s, state, reason, evidence=None):
    actor = "SYSTEM" if state == "DEGRADED" else "HUMAN"
    db.execute("INSERT INTO meta_dispositions VALUES(?,?,?,?,?,?,?,?,?)",
               (new_id(), s["scope_id"], s["strategy_id"], s["strategy_sha256"], state,
                reason, actor, evidence, ledger.now().isoformat()))
    return {"strategyId": s["strategy_id"], "state": state, "reasonCode": reason, "evidenceRunId": evidence}


def auto_degrade(db, scope, run_id):
    # Called inside the same writer transaction as the terminal run receipt.
    trusted = [s for s in strategies(db, scope) if s["state"] == "TRUSTED" and not s["mock_only"]]
    remaining = sum(s["origin"] == "BUILTIN" for s in trusted)
    prior = history(db, scope, trusted, "real")
    for s in trusted:
        rows = prior[s["strategy_id"]]
        if not any(r["run"] == run_id and r["verdict"] in BAD for r in rows) or streak(s, rows) < 3:
            continue
        if s["origin"] == "BUILTIN":
            if remaining <= 1:
                continue
            remaining -= 1
        disposition(db, s, "DEGRADED", "AUTO_DEGRADED_3_STRIKES", run_id)


def queue(db, scope, prior):
    seen, failures = set(), defaultdict(set)
    for rows in prior.values():
        for r in rows:
            seen.add(r["skill"])
            if r["symptom"] != "NONE":
                failures[r["skill"]].add(r["run"])
    items = [dict(skillKey=k, name=name, metadataTokens=n, untried=k not in seen,
                  diagnosedRuns=len(failures[k])) for k, name, n in db.execute("""
        SELECT s.skill_key,s.name,s.metadata_tokens FROM inventory i JOIN skill_snapshots s ON s.id=i.snapshot_id
        WHERE i.scope_id=? AND s.category='custom' AND s.issues_json='[]' AND i.host_enabled IS NOT 0""", (scope,))]
    items.sort(key=lambda x: (-x["untried"], -x["diagnosedRuns"], -x["metadataTokens"], x["skillKey"]))
    return items[:10]


def report(db, scope, bucket="all"):
    require(bucket in ("real", "mock", "all"))
    version = db.execute("PRAGMA user_version").fetchone()[0]
    recipes = strategies(db, scope) if version == 5 else []
    groups = ("real", "mock") if bucket == "all" else (bucket,)
    priors = {g: history(db, scope, recipes, g) for g in groups}
    items, matrix = [], []
    for s in recipes:
        identity = s["strategy_id"]
        stats = {}
        for g in groups:
            rows = priors[g][identity]
            stats[g] = summarize(rows)
            stats[g]["consecutiveBadStreak"] = streak(s, rows) if g == "real" else 0
            cells = defaultdict(list)
            for r in rows:
                cells[r["track"], r["symptom"]].append(r)
            for (track, key), cell in sorted(cells.items()):
                matrix.append(dict(strategyId=identity, runnerBucket=g, track=track,
                                   symptomKey=key, **summarize(cell)))
        items.append(dict(strategyId=identity, strategySha256=s["strategy_sha256"], family=s["family"],
                          version=s["version"], state=s["state"], reasonCode=s["reason_code"],
                          parentStrategyId=s["parent_strategy_id"], trackScope=s["track_scope"],
                          mockOnly=bool(s["mock_only"]), stats=stats))
    source = groups[0]  # a combined view must not feed simulated outcomes to real recommendations
    return dict(schemaVersion=version, bucket=bucket, items=items, matrix=matrix, queueBucket=source,
                priorityQueue=queue(db, scope, priors[source]) if recipes else [])
