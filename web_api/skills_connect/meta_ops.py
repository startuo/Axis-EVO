"""Explicit CLI only. Meta holdouts compare two pinned recipes, never stage a skill."""
from collections import Counter
import json
from pathlib import Path
import re

from . import evaluator, evolver, ledger, meta_rsi, schema_v5
from .auditor import tokens as estimate_tokens
from .managed import new_id, require
from .paths import checked, identifier
from .providers import BudgetStop, Runner, Unverified
from .schema_v2 import EVIDENCE, TRACKS

UNKNOWN = "REJECT_UNKNOWN_UNRESOLVED"
STOP = "STOPPED_BUDGET"
WIN = "PROMOTE_READY"
LOSSES = (*meta_rsi.BAD, "REJECT_OVERFIT_LINT", "REJECT_BLOAT")


def find(db, scope, identity):
    for recipe in meta_rsi.strategies(db, scope):
        if recipe["strategy_id"] == identity:
            return recipe
    raise ValueError("invalid strategy")


def configured(db, scope, kind, options):
    mode = ledger.mode(db, scope)
    require(mode["executionEnabled"] and mode["mode"] == "META_RSI")
    return Runner(kind, {k: mode[k] for k in ledger.CAPS}, **options)


def generated(db, scope, runner, parent):
    prior = meta_rsi.history(db, scope, [parent], meta_rsi.bucket(runner.kind))[parent["strategy_id"]]
    counts = Counter(row["symptom"] for row in prior if row["symptom"] in meta_rsi.SYMPTOMS)
    counts.update(row["verdict"] for row in prior if row["verdict"] in LOSSES)
    prompt = ("Return only one short general instruction for revising a skill, at most 2048 UTF-8 bytes. "
              "No examples, identifiers, benchmark terms, code or paths. Aggregate counts: "
              + json.dumps(counts, sort_keys=True))
    fallback = "Remove filler from descriptions. Keep precise activation conditions and preserve relevant routes."
    runner.reserve(1, runner.estimate(prompt) + (estimate_tokens(fallback) if runner.kind == "mock" else 0))
    return runner.call(prompt, lambda: fallback)[0]


def propose(db, scope, family, parent, track="ALL", instruction_file=None, runner_kind=None, **options):
    require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", family) and identifier(family))
    require(track in ("ALL", *TRACKS) and (instruction_file is None) != (runner_kind is None))
    base = find(db, scope, parent)
    require(base["state"] == "TRUSTED" and base["track_scope"] in ("ALL", track))
    runner = None
    if instruction_file is not None:
        with checked(instruction_file).open("rb") as source:
            raw = source.read(2049)
        require(len(raw) <= 2048)
        text = raw.decode("utf-8-sig")
    else:
        runner = configured(db, scope, runner_kind, options)
        require(not base["mock_only"] or runner.kind == "mock")
        try:
            text = generated(db, scope, runner, base)
        except (BudgetStop, Unverified) as exc:
            return {"status": STOP if isinstance(exc, BudgetStop) else UNKNOWN, "budgetUsed": runner.used}
    text = text.strip()
    require(0 < len(text.encode()) <= 2048 and not evolver.lint(text, {"cases": []}))
    require(not re.search(r"(?i)\b(?:train|holdout|case)[_-]?\d+\b|(?:TRAIN|HOLDOUT)[_-]\w+|"
                          r"\b(?:assert|regex|stdout|equals|case_id|expectedRoute|shouldTrigger)\b"
                          r"|[^\S\n\t ]|[\x00-\x08\x0b-\x1f]|://|(?:^|\s)/\S|[\\]", text))
    words = set(re.findall(r"[\w.-]+", text.casefold()))
    require(not any(row[0].casefold() in words for row in db.execute("""
        SELECT DISTINCT e.case_id FROM eval_executions e JOIN evolution_runs r USING(run_id)
        WHERE r.scope_id=?""", (scope,))))
    with db:
        db.execute("BEGIN IMMEDIATE")
        require(find(db, scope, parent)["state"] == "TRUSTED")
        identity, sha, version = schema_v5.insert(db, scope, family, parent, text, track, ledger.now().isoformat())
    return dict(strategyId=identity, strategySha256=sha, family=family, version=version,
                state="CANDIDATE", instruction=text, budgetUsed=runner.used if runner else None)


def freeze(db, roots, path, recipes):
    path = checked(path)
    with path.open("rb") as source:
        raw = source.read(65537)
    require(len(raw) <= 65536)
    manifest = json.loads(raw, object_pairs_hook=evaluator._unique_fields)
    require(type(manifest) is dict and manifest.keys() == {"pairs"} and type(manifest["pairs"]) is list
            and 2 <= len(manifest["pairs"]) <= 32)
    keys, suites, inputs, pairs = set(), set(), set(), []
    for item in manifest["pairs"]:
        require(type(item) is dict and item.keys() == {"skillKey", "suitePath"})
        key = item["skillKey"]
        require(type(key) is str and key not in keys and type(item["suitePath"]) is str)
        suite = evaluator.load_suite(path.parent / Path(item["suitePath"]))
        require(suite["sha256"] not in suites)
        keys.add(key)
        suites.add(suite["sha256"])
        for case in suite["cases"]:
            signature = (" ".join(case["prompt"].casefold().split()),
                         json.dumps(evaluator.visible_seed(case), sort_keys=True))
            require(signature not in inputs)
            inputs.add(signature)
        for s in recipes:
            require(s["track_scope"] in ("ALL", suite["track"]))
            evolver.validate_recipe(s, suite)
        # Do not synthesize approvals on behalf of the operator.
        row = db.execute("""SELECT p.id FROM skill_proposals p JOIN inventory i ON i.scope_id=p.scope_id
            AND i.skill_key=p.target_skill_key JOIN skill_snapshots s ON s.id=i.snapshot_id
            WHERE p.scope_id=? AND p.target_skill_key=? AND p.base_bundle_sha256=s.bundle_sha256
            AND p.status='APPROVED' AND p.proposal_type IN ('PRUNE','EVOLVE_HYPOTHESIS')
            ORDER BY p.id DESC LIMIT 1""", (roots.scope_id, key)).fetchone()
        require(row is not None)
        base = evolver.baseline(db, roots, row[0])
        evolver.validate_source(base[2], suite)
        require(not evolver.lint(base[3], suite))
        pairs.append((row[0], base, suite))
    return pairs


def compare(index, key, suite, a, b):
    left, right = a["gateVerdict"], b["gateVerdict"]
    unknown = any(v in (STOP, UNKNOWN) for v in (left, right))
    holds = [r["metrics"].get("HOLDOUT") for r in (a, b)]
    passed = tokens = None
    if all(holds) and not unknown:
        old, new = (h["CANDIDATE"] for h in holds)
        passed = new["passRate"] - old["passRate"]
        tokens = new["metadataTokens"] - old["metadataTokens"]
    return dict(pairIndex=index, skillKey=key, suiteSha256=suite["sha256"], baselineRunId=a["runId"],
                candidateRunId=b["runId"], baselineVerdict=left, candidateVerdict=right,
                holdoutPassDelta=passed, metadataTokenDelta=tokens,
                evidenceLevel=EVIDENCE[0 if unknown else 2 if all(holds) else 1], unknownFlag=unknown)


def gate(items, planned):
    metrics = {"planned": planned, "paired": len(items)}
    for role in ("baseline", "candidate"):
        counts = Counter(i[role+"Verdict"] for i in items)
        metrics[role] = {"wins": counts[WIN], "bad": sum(counts[v] for v in LOSSES), "verdicts": dict(counts)}
    if any(STOP in (i["baselineVerdict"], i["candidateVerdict"]) for i in items):
        return STOP, metrics
    if len(items) != planned or any(i["unknownFlag"] or UNKNOWN in (i["baselineVerdict"], i["candidateVerdict"])
                                    for i in items):
        return UNKNOWN, metrics
    old, new = metrics["baseline"], metrics["candidate"]
    if new["bad"] > old["bad"]:
        return "REJECT_REGRESSION", metrics
    if new["wins"] > old["wins"]:
        return WIN, metrics
    if new["wins"] == old["wins"] and not new["bad"] and all(
            i["holdoutPassDelta"] is not None and i["holdoutPassDelta"] >= 0 and i["metadataTokenDelta"] <= 0
            for i in items) and any(i["holdoutPassDelta"] > 0 or i["metadataTokenDelta"] < 0 for i in items):
        return WIN, metrics
    return "REJECT_NO_GAIN", metrics


def evaluate(db, roots, strategy, manifest, runner_kind, **options):
    scope = roots.scope_id
    runner = configured(db, scope, runner_kind, options)
    candidate = find(db, scope, strategy)
    require(candidate["state"] in ("CANDIDATE", "DEGRADED", "RETIRED") or
            candidate["mock_only"] and runner_kind != "mock")
    parent = candidate["parent_strategy_id"]
    if parent:
        base = find(db, scope, parent)
        require(base["state"] == "TRUSTED" and (not base["mock_only"] or runner_kind == "mock"))
    else:  # Revalidate a degraded builtin against a surviving real fallback.
        require(runner_kind != "mock")
        base = meta_rsi.pool(db, scope, runner_kind, "ALL", False)[0]
    recipes = (base, candidate)
    pairs = freeze(db, roots, manifest, recipes)
    sha = schema_v5.digest([[b[0], b[1], s["sha256"]] for _, b, s in pairs])
    identity, stamp = new_id(), ledger.now().isoformat()
    items, child_ids = [], []
    try:
        calls = tokens = 0
        for _, b, suite in pairs:
            for s in recipes:
                _, n, cost = evolver.preflight(suite, runner, b[3], [s])
                calls += n
                tokens += cost
        runner.reserve(calls, tokens)
        for i, (proposal, b, suite) in enumerate(pairs):
            results = []
            for s in recipes:
                result = evolver.execute(db, roots, proposal, b, suite, runner, [s], "meta_eval")
                child_ids.append(result["runId"])
                results.append(result)
                if result["gateVerdict"] == STOP:
                    raise BudgetStop
                if result["gateVerdict"] == UNKNOWN:
                    break
            if len(results) == 2:
                items.append(compare(i, b[0], suite, *results))
            if result["gateVerdict"] == UNKNOWN:
                break
        verdict, metrics = gate(items, len(pairs))
    except BudgetStop:
        verdict, metrics = STOP, gate(items, len(pairs))[1]
    metrics["childRunIds"] = child_ids
    status = STOP if verdict == STOP else "FINISHED"
    with db:
        db.execute("BEGIN IMMEDIATE")
        if verdict == WIN and any(find(db, scope, s["strategy_id"])["decided"] != s["decided"] for s in recipes):
            # Concurrent rollback or automatic degradation invalidates a pinned comparison.
            verdict = UNKNOWN
        db.execute("INSERT INTO meta_eval_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (identity, scope, strategy, base["strategy_id"], runner_kind, sha, json.dumps(runner.caps),
                    json.dumps(runner.used), status, verdict, json.dumps(metrics), stamp, ledger.now().isoformat()))
        for item in items:
            db.execute("""INSERT INTO meta_eval_items VALUES(:id,:run,:pairIndex,:skillKey,:suiteSha256,
                :baselineRunId,:candidateRunId,:baselineVerdict,:candidateVerdict,:holdoutPassDelta,
                :metadataTokenDelta,:evidenceLevel,:unknownFlag)""", dict(item, id=new_id(), run=identity))
    return dict(metaRunId=identity, status=status, gateVerdict=verdict, metrics=metrics, items=items,
                budgetUsed=runner.used, manifestSha256=sha, strategySha256=candidate["strategy_sha256"])


def approve(db, scope, identity, sha, allow_mock=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        s = find(db, scope, identity)
        require(s["strategy_sha256"] == sha and (s["state"] != "TRUSTED" or s["mock_only"]))
        receipt = db.execute("""SELECT * FROM meta_eval_runs WHERE scope_id=? AND candidate_strategy_id=?
            AND (runner_kind!='mock' OR ?) ORDER BY rowid DESC LIMIT 1""", (scope, identity, allow_mock)).fetchone()
        require(receipt and receipt["gate_verdict"] == WIN and receipt["status"] == "FINISHED"
                and receipt["created_at"] > (s["decided"] or "")
                and (receipt["runner_kind"] != "mock" or s["origin"] == "PROPOSED"))
        require(schema_v5.digest([s["family"], s["version"], s["parent_strategy_id"], s["instruction"]]) == sha)
        base = find(db, scope, receipt["baseline_strategy_id"])
        require(base["state"] == "TRUSTED" and base["decided"] < receipt["created_at"]
                and (not base["mock_only"] or receipt["runner_kind"] == "mock"))
        return meta_rsi.disposition(db, s, "TRUSTED", "META_EVAL_APPROVED", receipt["meta_run_id"])


def rollback(db, scope, identity):
    with db:
        db.execute("BEGIN IMMEDIATE")
        s = find(db, scope, identity)
        require(s["origin"] == "PROPOSED" and s["state"] in ("TRUSTED", "DEGRADED"))
        parent = find(db, scope, s["parent_strategy_id"])
        require(parent["state"] == "TRUSTED" and (s["mock_only"] or not parent["mock_only"]))
        result = meta_rsi.disposition(db, s, "RETIRED", "MANUAL_ROLLBACK")
        return dict(result, fallbackStrategyId=parent["strategy_id"])
