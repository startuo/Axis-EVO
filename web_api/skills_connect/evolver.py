"""One approved hypothesis, one bounded edit, one independent holdout decision."""
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import evaluator, ledger
from .auditor import tokens
from .managed import asset, bundle, locate, new_id, require
from .paths import checked
from .providers import BudgetStop, Runner, Unverified
from .scanner import IncompleteBundle, MAX_MARKDOWN, frontmatter, manifest

PRIVATE = re.compile(r"(?i)(?:[a-z]:[\\/]|\\\\|(?:^|[\s\"'=(\x60])/(?!/)[^\s/]+|"
                     r"(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)[\w-]{6,}|"
                     r"bearer\s+\S+|(?:api[_-]?key|password|secret|token)\s*[:=]\s*\S+|"
                     r"-----BEGIN [\w ]*PRIVATE KEY-----)", re.M)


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


def _generate(old, suite, runner):
    train = [case["prompt"] for case in suite["cases"] if case["split"] == "TRAIN"]
    prompt = ("Return only a complete revised SKILL.md. Preserve name, generalize and simplify. "
              "Keep the edit small. Training requests:\n" + json.dumps(train, ensure_ascii=False) + "\n" + old)

    def compact():
        # Offline proposal: eliminate repeated description words and excess whitespace.
        def shorten(match):
            return match[1] + " ".join(dict.fromkeys(match[2].split()))
        return re.sub(r"(?m)^(description:[ \t]+)([^'\"|>\n][^\n]*)$", shorten, old)
    calls = 1+3*len(suite["cases"])
    runner.reserve(calls, runner.estimate(prompt))
    runner.reserve(calls, runner.estimate(prompt)+_estimate(suite, runner, old, old))
    return runner.call(prompt, compact)[0]


def _estimate(suite, runner, old, new):
    count = 0
    runner.reserve(3*len(suite["cases"]), 0)
    for case in suite["cases"]:
        for skill in ("", old, new):
            count += runner.estimate(evaluator.prompt_for(suite["track"], case, skill))
            runner.reserve(0, count)
    return count


def _start(db, scope, proposal, key, parent, suite, runner, dry):
    identity, stamp = new_id(), ledger.now().isoformat()
    train = sum(case["split"] == "TRAIN" for case in suite["cases"])
    with db:
        db.execute("INSERT OR IGNORE INTO eval_suites VALUES(?,?,?,?,?,?)",
                   (suite["sha256"], suite["track"], suite["sha256"], train, len(suite["cases"])-train, stamp))
        db.execute("""INSERT INTO evolution_runs(run_id,scope_id,proposal_id,skill_key,base_bundle_sha256,
            track,suite_id,runner_kind,dry_run,budget_caps_json,budget_used_json,status,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'RUNNING',?)""",
                   (identity, scope, proposal, key, parent, suite["track"], suite["sha256"], runner.kind, dry,
                    json.dumps(runner.caps), json.dumps(runner.used), stamp))
    return identity


def run(db, roots, proposal, suite_path, runner_kind="mock", candidate_file=None, dry_run=False, **options):
    mode = ledger.mode(db, roots.scope_id)
    require(mode["executionEnabled"] and (not dry_run or runner_kind == "mock"))
    runner = Runner(runner_kind, {k: mode[k] for k in ledger.CAPS}, **options)
    suite = evaluator.load_suite(suite_path)
    key, parent, source, old = baseline(db, roots, proposal)
    for case in suite["cases"]:
        if case.get("expectedRoute"):
            require(checked(source / case["expectedRoute"]).is_file())
    supplied = None
    if candidate_file is not None:
        path = checked(candidate_file)
        require(path.stat().st_size <= MAX_MARKDOWN)
        supplied = path.read_bytes().decode("utf-8-sig")
    identity = _start(db, roots.scope_id, proposal, key, parent, suite, runner, dry_run)
    rows, metrics, candidate, staged = [], {}, None, None
    try:
        new = supplied if supplied is not None else _generate(old, suite, runner)
        ratio, size, flags, verdict, delta = guard(old, new, suite)
        hypothesis = {"source": "file" if supplied is not None else runner.kind, "delta": delta,
                      "target": "ROUTING_OR_METADATA" if suite["track"] == "TRIGGER_ROUTE" else "PASS_RATE"}
        with tempfile.TemporaryDirectory() as fresh:
            folder = Path(fresh)/"bundle"
            shutil.copytree(source, folder, symlinks=True)
            require(bundle(folder) == parent)
            if verdict:
                # Compute a candidate hash without writing a rejected literal to staging.
                proposed = manifest(folder, replacement=new.encode())[0]
            else:
                (folder/"SKILL.md").write_bytes(new.encode())
                proposed = bundle(folder)
            candidate = new_id()
            if not verdict:
                runner.reserve(3*len(suite["cases"]), _estimate(suite, runner, old, new))
                versions = {"NO_SKILL": ("", None), "BASELINE": (old, parent), "CANDIDATE": (new, proposed)}
                metrics = evaluator.evaluate(suite, runner, versions, rows)
                verdict = evaluator.gate(suite["track"], metrics, rows)
                if verdict == "PROMOTE_READY" and proposed == parent:
                    verdict = "REJECT_NO_GAIN"
            if verdict == "PROMOTE_READY" and not dry_run:
                require(bundle(source) == parent and bundle(folder) == proposed)
                target = asset(db, roots, "stage", candidate)
                shutil.copytree(folder, target, symlinks=True)
                require(bundle(target) == proposed)
                staged = "stage/" + candidate
    except BudgetStop:
        verdict = "STOPPED_BUDGET"
    except (Unverified, OSError, ValueError, IncompleteBundle, RecursionError):
        verdict = "REJECT_UNKNOWN_UNRESOLVED"
    with db:
        if candidate:
            db.execute("""INSERT INTO evolution_candidates VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (candidate, identity, parent, proposed, json.dumps(hypothesis), ratio, size,
                        json.dumps(flags), staged, verdict))
        for row in rows:
            db.execute("""INSERT INTO eval_executions VALUES(:exec_id,:run_id,:candidate_id,:arm,:case_id,
                :split,:bound_bundle_sha256,:passed,:unknown_flag,:turns,:all_tokens,:uncached_tokens,
                :wall_ms,:receipt_sha256,:evidence_level)""",
                       dict(row, exec_id=new_id(), run_id=identity, candidate_id=candidate))
        status = "STOPPED_BUDGET" if verdict == "STOPPED_BUDGET" else "FINISHED"
        db.execute("""UPDATE evolution_runs SET status=?,gate_verdict=?,budget_used_json=?,finished_at=?,
            metrics_json=? WHERE run_id=?""", (status, verdict, json.dumps(runner.used), ledger.now().isoformat(),
                                               json.dumps(metrics), identity))
    return {"runId": identity, "candidateId": candidate, "gateVerdict": verdict, "staged": bool(staged),
            "candidateBundleSha256": proposed if candidate else None, "dryRun": dry_run,
            "budgetUsed": runner.used, "metrics": metrics}
