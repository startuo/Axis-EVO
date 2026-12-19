"""Shared training controls, bounded revisions, one sealed holdout decision."""
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import shutil

from . import evaluator, ledger, meta_rsi
from .schema_v5 import STRATEGIES as STRATEGIES
from .auditor import tokens
from .managed import asset, bundle, locate, new_id, require
from .paths import checked
from .providers import BudgetStop, Runner, Unverified
from .scanner import IncompleteBundle, MAX_MARKDOWN, frontmatter, manifest

PRIVATE = re.compile(
    r"(?i)(?:"
    r"(?<![a-z0-9_])[a-z]:[\\/]|"
    r"(?<!\\)\\\\[a-z0-9_.-]+[\\/]|"
    r"(?:^|[\s\"'=(\x60])/(?:users|home|root|etc|var|opt|tmp|mnt|volumes|library|applications|private|proc|sys|srv|usr|bin|sbin)(?:/|(?=[\s\"'\x60)\]]|$))|"
    r"(?<![a-z0-9_-])(?:sk-|gh[pousr]_|github_pat_|akia|xox[baprs]-)[\w-]{6,}|"
    r"\bbearer[ \t]+(?!<|\$\{?|your_|(?:auth|tokens?|header|scheme)\b)\S+|"
    r"(?<![a-z0-9_-])(?:api[_-]?key|password|secret|token)[ \t]*[:=][ \t]*['\"]?(?!<|\$\{?|your_|xxx|placeholder|\.\.\.|none|null|true|false)\S+|"
    r"-----BEGIN [\w ]*PRIVATE KEY-----)",
    re.M,
)


def lint(text, suite):
    flags = set()
    if any(secret and secret in text for secret in (os.environ.get("OPENAI_API_KEY"),
                                                    os.environ.get("ANTHROPIC_API_KEY"))):
        flags.add("PROVIDER_SECRET")
    if PRIVATE.search(text) or re.search(r"(?i)(?<!\w)"+re.escape(Path.home().name)+r"(?!\w)", text):
        flags.add("PRIVATE_LITERAL")
    for case in suite["cases"]:
        if case["split"] != "TRAIN":
            continue
        if re.search(r"(?<!\w)"+re.escape(case["id"])+r"(?!\w)", text, re.I):
            flags.add("TRAIN_ID")
        for check in case.get("checks", []):
            for key in ("regex", "equals", "stdout"):
                if key in check:
                    literal = str(check[key]).strip().strip("^$")
                    if literal and literal in text:
                        flags.add("ASSERTION_LITERAL")
    return sorted(flags)


def guard(old, new, suite):
    a, b = old.splitlines(), new.splitlines()
    blocks = [(i2-i1, j2-j1) for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b).get_opcodes()
              if op != "equal"]
    changes = sum(max(block) for block in blocks)
    ratio = min(1.0, changes / max(1, len(a), len(b)))
    name, desc, body, errors = frontmatter(new)
    original, old_desc, prior, _ = frontmatter(old)
    size = len(body.encode()) / max(1, len(prior.encode()))
    flags = lint(new, suite)
    if errors or original != name:
        flags.append("INVALID_ENTRY")
    verdict = ("REJECT_OVERFIT_LINT" if flags else
               "REJECT_BLOAT" if ratio > .65 or size > 2.5 or len(new.encode()) > MAX_MARKDOWN else None)
    delta = {"removedLines": sum(i for i, _ in blocks), "addedLines": sum(j for _, j in blocks),
             "metadataTokenDelta": tokens(desc)-tokens(old_desc), "bodyTokenDelta": tokens(body)-tokens(prior)}
    return ratio, size, flags, verdict, delta


def baseline(db, roots, proposal):
    row = db.execute("""SELECT p.target_skill_key,p.base_bundle_sha256 FROM skill_proposals p
        JOIN proposal_decisions d ON d.proposal_id=p.id AND d.decision='APPROVED'
        JOIN inventory i ON i.scope_id=p.scope_id AND i.skill_key=p.target_skill_key
        JOIN skill_snapshots s ON s.id=i.snapshot_id AND s.bundle_sha256=p.base_bundle_sha256
        WHERE p.scope_id=? AND p.id=? AND p.status='APPROVED' AND s.issues_json='[]'
        AND p.proposal_type IN ('PRUNE','EVOLVE_HYPOTHESIS')""", (roots.scope_id, proposal)).fetchone()
    require(row is not None)
    key, parent = row
    folder = locate(roots, [key])[key]
    sha, _, _, data = manifest(folder)
    require(sha == parent)
    return key, parent, folder, data.decode("utf-8-sig")


REASONS = {
    "MISSED_TRIGGER": "Relevant task did not activate the skill.",
    "FALSE_POSITIVE": "Unrelated task activated the skill.",
    "WRONG_ROUTE": "Activation selected an incorrect resource.",
    "CHECK_FAILED": "Output failed an independent deterministic check.",
    "PARSE_ERROR": "Response did not satisfy the output contract.",
    "UNVERIFIED": "Execution could not be verified.",
}


def _prompt(old, strategy, failures):
    # Only this fixed vocabulary can cross from evaluation to revision.
    diagnosis = [{"symptom": key, "count": failures[key], "reason": reason}
                 for key, reason in REASONS.items() if key in failures]
    return ("Return only a complete revised SKILL.md. Preserve name, avoid task-specific examples. "
            "Keep the edit small. Strategy: " + strategy["family"] + ". " + strategy["instruction"]
            + "\nBaseline diagnostics: " + json.dumps(diagnosis) + "\nCurrent skill:\n" + old)


def _mock_edit(old, strategy):
    def shorten(match):
        words = dict.fromkeys(match[2].split())
        if strategy["origin"] == "PROPOSED" and "remove filler" in strategy["instruction"].lower():
            words = [word for word in words if word.lower() not in ("please", "kindly")]
        return match[1] + " ".join(words)
    result = re.sub(r"(?m)^(description:[ \t]+)([^'\"|>\n][^\n]*)$", shorten, old)
    if strategy["family"] == "compact_generalize":
        result = re.sub(r"\n{3,}", "\n\n", result)
    return result


def preflight(suite, runner, old, strategies, supplied=None, count_limit=1):
    """Price every possible arm before the first request, without running any case."""
    train = sum(c["split"] == "TRAIN" for c in suite["cases"])
    total = len(suite["cases"])
    n = min(len(strategies), count_limit)
    calls = (n if supplied is None else 0) + (2+n)*train + 3*(total-train)
    runner.reserve(calls, 0)
    count = 0
    mock = runner.kind == "mock"
    bound = min(MAX_MARKDOWN, 4*runner.max_output)
    if supplied is None:
        worst = dict.fromkeys(REASONS, 1000)
        # The dominant symptom (and thus the actual ranking) is not known yet.
        prices = sorted((runner.estimate(_prompt(old, s, worst)) for s in strategies), reverse=True)
        count += sum(prices[:n]) + (n*tokens(old) if mock else 0)
    route_output = (max([
        tokens('{"trigger": false, "route": null}'),
        *(tokens(json.dumps({"trigger": True, "route": p}))
          for text in (old, supplied or "")
          for p in re.findall(r"references/[\w./-]+\.md", text)),
    ]) if mock and suite["track"] == "TRIGGER_ROUTE" else 0)
    for case in suite["cases"]:
        empty = evaluator.prompt_for(suite["track"], case, "")
        base = evaluator.prompt_for(suite["track"], case, old)
        copies = n if case["split"] == "TRAIN" else 1
        if supplied is not None:
            cost = runner.estimate(evaluator.prompt_for(suite["track"], case, supplied))
        elif mock:
            cost = runner.estimate(base)  # offline edits can only remove tokens
        else:
            # Bound the JSON-escaped insertion itself, not a guessed tokenizer ratio.
            cost = runner.estimate(empty) + bound
        count += runner.estimate(empty) + runner.estimate(base) + copies*cost
        if mock:
            # TRIGGER_ROUTE emits only {"trigger", "route"} for a matched reference path;
            # sandbox transforms never add files, so bound case expansion and JSON escapes.
            output = (route_output if suite["track"] == "TRIGGER_ROUTE"
                      else 32 + 6*len(json.dumps(evaluator.visible_seed(case)).encode()))
            count += (copies+2)*output
        runner.reserve(calls, count)
    return bound, calls, count


@dataclass
class Candidate:
    text: str
    sha: str
    hypothesis: dict
    ratio: float
    size: float
    flags: list
    verdict: str | None
    identity: str = field(default_factory=new_id)
    rows: list = field(default_factory=list)
    staged: str | None = None

    def rank(self):
        train = self.hypothesis["train"]
        return (train["passRate"], *evaluator.quality(train), -train["metadataTokens"], -self.ratio)


def _candidate(source, old, suite, runner, strategy, failures, supplied, bound):
    generated = supplied is None
    if generated:
        raw, _ = runner.call(_prompt(old, strategy, failures), lambda: _mock_edit(old, strategy))
        try:
            new = evaluator.unwrap(raw, ("", "md", "markdown"))
        except ValueError:
            new = raw  # invalid opening fence is rejected by the entry guard
    else:
        new = supplied
    ratio, size, flags, verdict, delta = guard(old, new, suite)
    if generated and runner.kind != "mock" and len(json.dumps(new, ensure_ascii=False).encode())-2 > bound:
        verdict = verdict or "REJECT_BLOAT"
    hypothesis = {"source": runner.kind if generated else "file", "delta": delta,
                  "target": "ROUTING_OR_METADATA" if suite["track"] == "TRIGGER_ROUTE" else "PASS_RATE",
                  "strategy": strategy["family"] if generated else "file",
                  "diagnostics": failures, "selected": False}
    proposed = manifest(source, replacement=new.encode())[0]
    return Candidate(new, proposed, hypothesis, ratio, size, flags, verdict)


def _start(db, scope, proposal, key, parent, suite, runner, dry):
    identity, stamp = new_id(), ledger.now().isoformat()
    train = sum(case["split"] == "TRAIN" for case in suite["cases"])
    empty_usage = {k: False if k == "usageUnknown" else 0 for k in runner.used}
    with db:
        db.execute("INSERT OR IGNORE INTO eval_suites VALUES(?,?,?,?,?,?)",
                   (suite["sha256"], suite["track"], suite["sha256"], train, len(suite["cases"])-train, stamp))
        db.execute("""INSERT INTO evolution_runs(run_id,scope_id,proposal_id,skill_key,base_bundle_sha256,
            track,suite_id,runner_kind,dry_run,budget_caps_json,budget_used_json,status,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'RUNNING',?)""",
                   (identity, scope, proposal, key, parent, suite["track"], suite["sha256"], runner.kind, dry,
                    json.dumps(runner.caps), json.dumps(empty_usage), stamp))
    return identity


def _stage(db, roots, source, parent, winner):
    require(bundle(source) == parent)
    target = asset(db, roots, "stage", winner.identity)
    shutil.copytree(source, target, symlinks=True)
    require(bundle(target) == parent)
    checked(target/"SKILL.md").write_bytes(winner.text.encode())
    require(bundle(target) == winner.sha and bundle(source) == parent)
    winner.staged = "stage/" + winner.identity


def _finish(db, scope, identity, parent, spent, controls, proposals, verdict, metrics, real):
    with db:
        for candidate in proposals:
            db.execute("""INSERT INTO evolution_candidates VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (candidate.identity, identity, parent, candidate.sha, json.dumps(candidate.hypothesis),
                        candidate.ratio, candidate.size, json.dumps(candidate.flags), candidate.staged,
                        candidate.verdict or verdict))
        groups = [(None, controls)] + [(c.identity, c.rows) for c in proposals]
        for candidate_id, rows in groups:
            for row in rows:
                db.execute("""INSERT INTO eval_executions VALUES(:exec_id,:run_id,:candidate_id,:arm,:case_id,
                    :split,:bound_bundle_sha256,:passed,:unknown_flag,:turns,:all_tokens,:uncached_tokens,
                    :wall_ms,:receipt_sha256,:evidence_level)""",
                           dict(row, exec_id=new_id(), run_id=identity, candidate_id=candidate_id))
        status = "STOPPED_BUDGET" if verdict == "STOPPED_BUDGET" else "FINISHED"
        db.execute("""UPDATE evolution_runs SET status=?,gate_verdict=?,budget_used_json=?,finished_at=?,
            metrics_json=? WHERE run_id=?""", (status, verdict, json.dumps(spent), ledger.now().isoformat(),
                                               json.dumps(metrics), identity))
        if real and any(c.verdict in meta_rsi.BAD for c in proposals):
            meta_rsi.auto_degrade(db, scope, identity)


def _screen(suite, runner, base, candidate):
    train = evaluator.evaluate_arm(suite, runner, "TRAIN", "CANDIDATE", candidate.text, candidate.sha,
                                   candidate.rows)
    candidate.hypothesis["train"] = train
    if train["unknown"] or base["unknown"]:
        candidate.verdict = "REJECT_UNKNOWN_UNRESOLVED"
    elif evaluator.regresses(train, base):
        candidate.verdict = "REJECT_REGRESSION"


def _judge(suite, runner, old, parent, controls, winner, metrics):
    metrics["TRAIN"]["CANDIDATE"] = winner.hypothesis["train"]
    # Freeze selection before opening HOLDOUT. A failed winner has no replacement.
    winner.hypothesis["selected"] = True
    hold = {}
    for arm, text, bound, rows in (("NO_SKILL", "", None, controls), ("BASELINE", old, parent, controls),
                                   ("CANDIDATE", winner.text, winner.sha, winner.rows)):
        hold[arm] = evaluator.evaluate_arm(suite, runner, "HOLDOUT", arm, text, bound, rows)
    metrics["HOLDOUT"] = hold
    verdict = evaluator.gate(suite["track"], metrics, controls + winner.rows)
    if verdict == "PROMOTE_READY" and winner.sha == parent:
        return "REJECT_NO_GAIN"
    return verdict


def validate_source(source, suite):
    for case in suite["cases"]:
        if case.get("expectedRoute"):
            require(checked(source / case["expectedRoute"]).is_file())


def validate_recipe(strategy, suite):
    if strategy["origin"] == "PROPOSED":
        # Also check hidden labels locally. Never send them to a recipe generator.
        require(not lint(strategy["instruction"], {"cases": [dict(c, split="TRAIN") for c in suite["cases"]]}))


def run(db, roots, proposal, suite_path, runner_kind="mock", candidate_file=None, dry_run=False,
        candidates=1, policy=None, **options):
    require(policy in (None, "adaptive"))
    require(type(candidates) is int and 1 <= candidates <= 3 and (candidate_file is None or candidates == 1))
    mode = ledger.mode(db, roots.scope_id)
    require(mode["executionEnabled"] and (not dry_run or runner_kind == "mock"))
    runner = Runner(runner_kind, {k: mode[k] for k in ledger.CAPS}, **options)
    suite = evaluator.load_suite(suite_path)
    base = baseline(db, roots, proposal)
    validate_source(base[2], suite)
    adaptive = mode["mode"] == "META_RSI" or policy == "adaptive"
    strategies = meta_rsi.pool(db, roots.scope_id, runner_kind, suite["track"], adaptive)
    if not adaptive:
        strategies = strategies[:candidates]
    supplied = None
    if candidate_file is not None:
        path = checked(candidate_file)
        require(path.stat().st_size <= MAX_MARKDOWN)
        supplied = path.read_bytes().decode("utf-8-sig")
        strategies = [None]
    return execute(db, roots, proposal, base, suite, runner, strategies, "adaptive" if adaptive else "fixed",
                   candidates, supplied, dry_run)


def execute(db, roots, proposal, base, suite, runner, strategies, policy, candidates=1, supplied=None, dry_run=False):
    key, parent, source, old = base
    before = runner.used.copy()
    identity = _start(db, roots.scope_id, proposal, key, parent, suite, runner, dry_run)
    proposals, controls, metrics, failures = [], [], {}, {}
    winner = None
    try:
        bound, _, _ = preflight(suite, runner, old, strategies, supplied, candidates)
        require(bundle(source) == parent)
        train = {}
        if supplied is None:
            # Never feed a private or benchmark-specific baseline into a revision prompt.
            require(not lint(old, suite))
            train["BASELINE"] = evaluator.evaluate_arm(suite, runner, "TRAIN", "BASELINE", old, parent,
                                                       controls, failures)
            metrics["TRAIN"] = train
            ranked = meta_rsi.select(db, roots.scope_id, runner, suite["track"], failures, strategies,
                                     candidates, policy)
        else:
            ranked = [(None, None)]
        for strategy, snapshot in ranked:
            if strategy:
                validate_recipe(strategy, suite)
            item = _candidate(source, old, suite, runner, strategy, failures, supplied, bound)
            if snapshot:
                item.hypothesis["policySnapshot"] = snapshot
            proposals.append(item)
        require(bundle(source) == parent)
        if any(c.verdict is None for c in proposals):
            if supplied is not None:
                train["BASELINE"] = evaluator.evaluate_arm(suite, runner, "TRAIN", "BASELINE", old, parent,
                                                           controls, failures)
                metrics["TRAIN"] = train
            train["NO_SKILL"] = evaluator.evaluate_arm(suite, runner, "TRAIN", "NO_SKILL", "", None, controls)
            for item in proposals:
                if not item.verdict:
                    _screen(suite, runner, train["BASELINE"], item)
                    if train["NO_SKILL"]["unknown"]:
                        item.verdict = "REJECT_UNKNOWN_UNRESOLVED"
        eligible = [c for c in proposals if not c.verdict]
        if eligible:
            winner = max(eligible, key=Candidate.rank)
            for item in eligible:
                if item is not winner:
                    item.verdict = "TRAIN_NOT_SELECTED"
            verdict = _judge(suite, runner, old, parent, controls, winner, metrics)
            if verdict == "PROMOTE_READY" and not dry_run and policy != "meta_eval":
                _stage(db, roots, source, parent, winner)
            winner.verdict = verdict
        else:
            rejected = {c.verdict for c in proposals}
            verdict = next(v for v in ("REJECT_UNKNOWN_UNRESOLVED", "REJECT_REGRESSION",
                                       "REJECT_OVERFIT_LINT", "REJECT_BLOAT") if v in rejected)
    except BudgetStop:
        verdict = "STOPPED_BUDGET"
    except (Unverified, OSError, ValueError, IncompleteBundle, RecursionError):
        verdict = "REJECT_UNKNOWN_UNRESOLVED"
    if policy == "meta_eval" and verdict != "STOPPED_BUDGET" and any(r["unknown_flag"] for r in controls):
        verdict = "REJECT_UNKNOWN_UNRESOLVED"
    # A failed baseline or generation may leave no hypothesis to carry diagnostics.
    saved = metrics if proposals else {**metrics, "diagnostics": failures}
    spent = {k: v if k == "usageUnknown" else v-before[k] for k, v in runner.used.items()}
    _finish(db, roots.scope_id, identity, parent, spent, controls, proposals, verdict, saved,
            runner.kind != "mock" and not dry_run and policy != "meta_eval")
    primary = winner or (proposals[0] if len(proposals) == 1 else None)
    return {"runId": identity, "candidateId": primary.identity if primary else None,
            "gateVerdict": verdict, "staged": bool(winner and winner.staged),
            "candidateBundleSha256": primary.sha if primary else None, "dryRun": dry_run,
            "budgetUsed": spent, "metrics": metrics, "diagnostics": failures,
            "candidates": [{"candidateId": c.identity, "strategy": c.hypothesis["strategy"],
                            "verdict": c.verdict or verdict, "selected": c is winner,
                            "train": c.hypothesis.get("train")} for c in proposals]}
