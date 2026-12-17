"""Sealed case inputs, fresh per-arm seeds, independent verification and paired metrics."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from .auditor import keywords, tokens
from .managed import require
from .paths import checked, digest, identifier
from .providers import BudgetStop, Unverified, Usage
from .scanner import frontmatter
from .schema_v2 import EVIDENCE, TRACKS

ARMS = ("NO_SKILL", "BASELINE", "CANDIDATE")
SPLITS = ("TRAIN", "HOLDOUT")
COMMANDS = {
    "read": "import pathlib,sys;sys.stdout.buffer.write(pathlib.Path(sys.argv[1]).read_bytes())",
    "json": "import json,pathlib,sys;print(json.dumps(json.loads(pathlib.Path(sys.argv[1]).read_bytes()),sort_keys=True))",
}


def relative(name):
    require(type(name) is str and len(name) <= 256 and
            all(identifier(p) and not p.endswith(".") and not Path(p).is_reserved() for p in name.split("/")))
    return name


def _unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def unwrap(text, languages):
    """Only accept a whole response or a single, unambiguous outer fence."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.splitlines(keepends=True)
    fence = re.fullmatch(r"(`{3,})[ \t]*(\w*)", lines[0].strip())
    require(fence and fence[2].lower() in languages and len(lines) >= 3
            and lines[-1].strip() == fence[1])
    require(not any(line.strip().startswith(fence[1]) for line in lines[1:-1]))
    return "".join(lines[1:-1])


def extract_json(text):
    value = json.loads(unwrap(text, ("", "json")), object_pairs_hook=_unique_fields)
    require(type(value) is dict)
    return value


def visible_seed(case):
    tests = {c["path"] for c in case.get("checks", []) if "unittest" in c}
    return {p: text for p, text in case.get("seed", {}).items() if p not in tests}


def load_suite(path):
    with checked(path).open("rb") as source:
        raw = source.read((2 << 20) + 1)
    require(len(raw) <= 2 << 20)
    suite = json.loads(raw, object_pairs_hook=_unique_fields)
    require(isinstance(suite, dict) and suite.keys() == {"track", "cases"} and suite["track"] in TRACKS)
    route = suite["track"] == TRACKS[0]
    cases = suite["cases"]
    require(type(cases) is list and 2 <= len(cases) <= 1000)
    identities, inputs = set(), set()
    for case in cases:
        require(type(case) is dict and {"id", "split", "prompt"} <= case.keys())
        require(type(case["id"]) is str and identifier(case["id"]) and case["id"] not in identities
                and case["split"] in SPLITS and isinstance(case["prompt"], str) and case["prompt"].strip())
        identities.add(case["id"])
        if route:
            require(case.keys() <= {"id", "split", "prompt", "shouldTrigger", "expectedRoute"}
                    and type(case.get("shouldTrigger")) is bool)
            if "expectedRoute" in case:
                require(case["shouldTrigger"] and relative(case["expectedRoute"]))
        else:
            require(case.keys() == {"id", "split", "prompt", "seed", "checks"} and type(case["seed"]) is dict
                    and type(case["checks"]) is list and case["checks"])
            require(len(case["seed"]) <= 128 and len({p.casefold() for p in case["seed"]}) == len(case["seed"]))
            for name, value in case["seed"].items():
                require(relative(name) and type(value) is str)
            for check in case["checks"]:
                require(type(check) is dict and "path" in check and relative(check["path"]))
                fields = check.keys()-{"path"}
                if fields in ({"ast_syntax"}, {"unittest"}):
                    require(check[next(iter(fields))] is True and check["path"].endswith(".py"))
                    if "unittest" in fields:
                        require(check["path"] in case["seed"])
                elif fields == {"regex"}:
                    require(type(check["regex"]) is str)
                    re.compile(check["regex"])
                elif fields == {"jsonField", "equals"}:
                    require(type(check["jsonField"]) is str and check["jsonField"])
                elif fields == {"command", "exitCode", "stdout"}:
                    require(type(check["command"]) is str and check["command"] in COMMANDS
                            and type(check["stdout"]) is str and type(check["exitCode"]) is int)
                else:
                    require(fields == {"exists"} and type(check["exists"]) is bool)
        # Hidden tests cannot turn a repeated model input into a fresh holdout.
        fingerprint = (" ".join(case["prompt"].lower().split()), json.dumps(visible_seed(case), sort_keys=True))
        require(fingerprint not in inputs)
        inputs.add(fingerprint)
    for split in SPLITS:
        group = [c for c in cases if c["split"] == split]
        require(group and (not route or {c["shouldTrigger"] for c in group} == {False, True}))
    suite["sha256"] = sha256(raw).hexdigest()
    return suite


def _write(work, files):
    require(type(files) is dict and len(files) <= 128)
    for name, text in files.items():
        require(type(text) is str)
        target = checked(work / relative(name))
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(text.encode())


def _program(work, script, path, stdin=b""):
    args = [str(script)] if isinstance(script, Path) else ["-c", script]
    return subprocess.run([sys.executable, "-I", "-S", "-B", *args, path],
                          cwd=work, env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
                          input=stdin, capture_output=True, timeout=5, check=False)


def verify(work, check, seed=None):
    target = checked(work / relative(check["path"]))
    if "exists" in check:
        return target.is_file() == check["exists"]
    if not target.is_file():
        return False
    if "ast_syntax" in check:
        script = ("import ast,pathlib,sys; source=pathlib.Path(sys.argv[1]).read_bytes();"
                  "compile(ast.parse(source),'<exercise>','exec')")
        result = _program(work, script, check["path"])
        require(result.returncode in (0, 1))
        return result.returncode == 0
    if "unittest" in check:
        require(seed is not None and check["path"] in seed
                and target.read_bytes() == seed[check["path"]].encode())
        sources = {check["path"]: seed[check["path"]]}
        for file in work.glob("*.py"):
            if file.is_file():
                sources[file.name] = checked(file).read_text(encoding="utf8")
        result = _program(work, Path(__file__).with_name("code_check.py"), check["path"],
                          json.dumps(sources).encode())
        require(result.returncode in (0, 1))
        return result.returncode == 0
    if "command" in check:
        # Fixed programs only, never a shell.
        result = _program(work, COMMANDS[check["command"]], check["path"])
        return result.returncode == check["exitCode"] and result.stdout.decode().replace("\r\n", "\n") == check["stdout"]
    if "regex" in check:
        # Isolate pathological backtracking under the same deadline as command checks.
        script = ("import pathlib,re,sys; pattern=sys.stdin.buffer.read().decode();"
                  "text=pathlib.Path(sys.argv[1]).read_text(encoding='utf8');"
                  "print(int(bool(re.search(pattern,text))))")
        result = _program(work, script, check["path"], check["regex"].encode())
        require(result.returncode == 0 and result.stdout.strip() in (b"0", b"1"))
        return result.stdout.strip() == b"1"
    try:
        value = json.loads(target.read_bytes())
        for key in check["jsonField"].split("."):
            value = value[key]
        return type(value) is type(check["equals"]) and value == check["equals"]
    except (ValueError, KeyError, TypeError):
        return False


def prompt_for(track, case, skill):
    # Never expose split, expected labels, validation program, or even the case ID.
    task = {"question": case["prompt"], "skill": skill}
    if track == TRACKS[0]:
        instruction = 'Return JSON {"trigger":bool,"route":string|null}. No skill means no trigger.'
    else:
        task["files"] = visible_seed(case)
        instruction = 'Return JSON {"files":{relative_filename:complete_utf8_text}} for changes only.'
    return instruction + "\n" + json.dumps(task, ensure_ascii=False, sort_keys=True)


def simulate(track, case, skill):
    """Transparent offline model. It cannot see the checks or read an answer key."""
    if track == TRACKS[0]:
        _, desc, body, _ = frontmatter(skill)
        terms = set(keywords(case["prompt"]))
        triggered = bool(terms.intersection(keywords(desc)))
        routes = []
        for line in body.splitlines():
            for path in re.findall(r"references/[\w./-]+\.md", line):
                routes.append((len(terms.intersection(keywords(line.replace(path, "")))), path))
        score, path = max(routes, default=(0, None))
        return json.dumps({"trigger": triggered, "route": path if triggered and score else None})
    # Simple deterministic transformations make edits observable without interpreting code.
    operations = {"upper": str.upper, "lower": str.lower, "strip": str.strip,
                  "sort": lambda s: "\n".join(sorted(s.splitlines()))}
    files = dict(case["seed"])
    for source in (case["prompt"], skill):
        for op, name in re.findall(r"(?m)^axis:(\w+) ([\w./-]+)$", source):
            if op not in operations or name not in files:
                raise Unverified
            files[name] = operations[op](files[name])
    return json.dumps({"files": files}, ensure_ascii=False)


def execute(runner, track, case, arm, text, bound, seed):
    start = time.monotonic()
    spent, passed, unknown, triggered, routed = Usage(0, 0), False, False, None, None
    prompt = prompt_for(track, case, text)
    response = ""
    failure = "UNVERIFIED"
    try:
        with tempfile.TemporaryDirectory() as fresh:
            work = Path(fresh)/"work"
            shutil.copytree(seed, work)
            task = {"prompt": case["prompt"], "seed": visible_seed(case)}
            response, spent = runner.call(prompt, lambda: simulate(track, task, text))
            failure = "PARSE_ERROR"
            output = extract_json(response)
            if track == TRACKS[0]:
                require(output.keys() == {"trigger", "route"} and type(output["trigger"]) is bool)
                triggered, route = output["trigger"], output["route"]
                require(route is None or triggered and relative(route))
                require(arm != "NO_SKILL" or not triggered)
                if case.get("expectedRoute"):
                    routed = triggered and route == case["expectedRoute"]
                passed = triggered == case["shouldTrigger"] and routed is not False
            else:
                require(output.keys() == {"files"} and type(output["files"]) is dict)
                locked = {c["path"].casefold() for c in case["checks"] if "unittest" in c}
                require(all(p.casefold() not in locked for p in output["files"]))
                _write(work, output["files"])
                failure = "UNVERIFIED"
                passed = all([verify(work, check, case["seed"]) for check in case["checks"]])
                require(work.is_dir())
    except BudgetStop as stop:
        if stop.spent is None:
            raise
        spent, unknown = stop.spent, True
    except (OSError, Unverified, subprocess.SubprocessError, ValueError, RecursionError):
        unknown, passed = True, False
    row = dict(arm=arm, case_id=case["id"], split=case["split"], bound_bundle_sha256=bound,
               passed=int(passed), unknown_flag=int(unknown), turns=1, all_tokens=spent.total,
               uncached_tokens=spent.uncached, wall_ms=int(1000*(time.monotonic()-start)),
               evidence_level=EVIDENCE[0 if unknown else 1])
    row["receipt_sha256"] = digest(json.dumps([row, digest(prompt), digest(response), triggered, routed], sort_keys=True))
    if unknown:
        row["failure"] = failure
    return row, triggered, routed


def evaluate_arm(suite, runner, split, arm, text, bound, rows, failures=None):
    """Measure one split once. Keep case identities and oracle details out of diagnostics."""
    samples = []
    positives = false_positives = routes = 0
    hit = wrong = 0
    for case in suite["cases"]:
        if case["split"] != split:
            continue
        with tempfile.TemporaryDirectory() as fresh:
            seed = Path(fresh)
            _write(seed, case.get("seed", {}))
            row, triggered, routed = execute(runner, suite["track"], case, arm, text, bound, seed)
        rows.append(row)
        samples.append(row)
        runner.reserve(0, 0)
        symptom = None
        if row["unknown_flag"]:
            symptom = row.pop("failure")
        elif suite["track"] == TRACKS[0]:
            if case["shouldTrigger"]:
                positives += 1
                hit += int(triggered)
                if not triggered:
                    symptom = "MISSED_TRIGGER"
                elif routed is False:
                    symptom = "WRONG_ROUTE"
                if "expectedRoute" in case:
                    routes += 1
                    wrong += int(not routed)
            elif triggered:
                false_positives += 1
                symptom = "FALSE_POSITIVE"
        elif not row["passed"]:
            symptom = "CHECK_FAILED"
        if symptom and failures is not None:
            failures[symptom] = failures.get(symptom, 0) + 1
        if runner.used["usageUnknown"]:
            raise Unverified
    name, desc, _, _ = frontmatter(text)
    passed = sum(r["passed"] for r in samples)
    result = {"metadataTokens": tokens(name+" "+desc), "count": len(samples),
              "passed": passed, "passRate": passed/len(samples),
              "unknown": sum(r["unknown_flag"] for r in samples),
              "allTokens": sum(r["all_tokens"] for r in samples),
              "uncachedTokens": sum(r["uncached_tokens"] for r in samples),
              "turns": sum(r["turns"] for r in samples)}
    if suite["track"] == TRACKS[0]:
        # Do not turn an unparseable response into a measured false negative.
        negatives = len(samples) - positives
        result.update(recall=hit/positives if not result["unknown"] else None,
                      falsePositiveRate=false_positives/negatives if not result["unknown"] else None,
                      routeAccuracy=(routes-wrong)/routes if routes and not result["unknown"] else None)
    return result


def quality(item):
    if "recall" in item:
        return (item["recall"], -item["falsePositiveRate"], item["routeAccuracy"] or 0, item["passRate"])
    return (item["passRate"],)


def regresses(candidate, base):
    return any(x < y for x, y in zip(quality(candidate), quality(base)))


def gate(track, metrics, rows):
    if not metrics or any(r["unknown_flag"] for r in rows):
        return "REJECT_UNKNOWN_UNRESOLVED"
    for row in rows:
        row["evidence_level"] = EVIDENCE[2]
    route = track == TRACKS[0]

    def gain(group):
        return regresses(group["BASELINE"], group["CANDIDATE"])

    hold = metrics["HOLDOUT"]
    zero, base, candidate = (hold[key] for key in ARMS)
    if not route and zero["passRate"] >= max(base["passRate"], candidate["passRate"]) and all(
            zero[k] <= base[k] for k in ("allTokens", "uncachedTokens", "turns")):
        return "RETIRE_RECOMMENDED"
    if regresses(candidate, base):
        return "REJECT_OVERFIT" if gain(metrics["TRAIN"]) else "REJECT_REGRESSION"
    if route and candidate["recall"] == 0:
        return "REJECT_NO_GAIN"
    if gain(hold) or route and candidate["metadataTokens"] < base["metadataTokens"]:
        return "PROMOTE_READY"
    return "REJECT_NO_GAIN"
