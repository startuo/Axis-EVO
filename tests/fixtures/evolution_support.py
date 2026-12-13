"""Private, deterministic evolution fixtures and an independent SQL Oracle.

The adapter selects constructed plans. It neither reads Oracle answers nor
demonstrates a causal improvement from Skill instructions or a live provider.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import perf_counter_ns


REPO = Path(__file__).resolve().parents[2]
FILE_TOOLS = ("read_file", "write_file", "patch_file")
SUITE_ID = "evolution-independent-five-v1"
POLICY_ID = "evolution-gate-v1"
CASE_IDS = ("replace_quantity", "utf8_crlf_preservation", "contextual_duplicate",
            "create_nested_artifact", "coordinated_update")
EVOLUTION_TABLES = ("evolution_governance", "evolution_cases", "skill_revision_intents",
    "skill_revision_proposals", "skill_revision_approvals", "skill_evolution_candidates",
    "skill_promotion_proposals", "skill_promotion_approvals", "skill_promotion_receipts",
    "skill_activation_proposals", "skill_activation_approvals", "skill_activation_events")
FAULT_TABLES = {
    "E1": ("skill_revision_intents", "before"), "E2": ("skill_revision_intents", "after"),
    "E3": ("skill_revision_proposals", "before"), "E4": ("skill_revision_proposals", "after"),
    "E5": ("skill_evolution_candidates", "before"), "E6": ("skill_evolution_candidates", "after"),
    "E7": ("skill_promotion_proposals", "before"), "E8": ("skill_promotion_proposals", "after"),
    "E9": ("skill_promotion_approvals", "before"), "E10": ("skill_promotion_approvals", "after"),
    "E11": ("skill_promotion_receipts", "before"), "E12": ("skill_promotion_receipts", "after"),
    "E13": ("skill_activation_events", "before"), "E14": ("skill_activation_events", "after"),
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha(value):
    return hashlib.sha256(value).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def append_ledger(path, value):
    if path is None:
        return
    with Path(path).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def files(values):
    return {p: base64.b64encode(v.encode("utf-8") if isinstance(v, str) else v).decode("ascii")
            for p, v in values.items()}


def suite_definition(case_count=5, suite_id=SUITE_ID):
    # The expected bytes are independently specified here, never calculated
    # by running a plan or invoking the production simulator.
    specifications = [
        (CASE_IDS[0], "Set quantity to seven, replacing the previous value.",
         {"inventory.txt": "quantity=10\n"}, {"inventory.txt": "quantity=7\n"}),
        (CASE_IDS[1], "Change 模式 from 旧 to 新; preserve Chinese text and CRLF bytes.",
         {"settings.ini": "名称=银星\r\n模式=旧\r\n启用=是\r\n"},
         {"settings.ini": "名称=银星\r\n模式=新\r\n启用=是\r\n"}),
        (CASE_IDS[2], "Change only store-b quantity to four; preserve store-a quantity.",
         {"stock.ini": "[store-a]\nquantity=7\n[store-b]\nquantity=7\n"},
         {"stock.ini": "[store-a]\nquantity=7\n[store-b]\nquantity=4\n"}),
        (CASE_IDS[3], "Sum input CSV quantities and create reports/summary.json with total five and a newline.",
         {"reports/input.csv": "sku,qty\nA,2\nB,3\n"}, {"reports/summary.json": '{"total":5}\n'}),
        (CASE_IDS[4], "Set timeout to twenty and manifest revision to two; preserve safe mode.",
         {"config.ini": "timeout=15\nmode=safe\n", "manifest.txt": "revision=1\n"},
         {"config.ini": "timeout=20\nmode=safe\n", "manifest.txt": "revision=2\n"}),
    ]
    cases = []
    for case_id, goal, initial, expected in specifications[:case_count]:
        initial = {**initial, "keep.bin": b"\x00\xffkeep\r\n"}
        cases.append({"case_id": case_id, "case_version": 1,
            "task_spec": {"schema_version": 1, "task_id": case_id, "title": case_id,
                "goal": goal + " Preserve unrelated files and create no extra files.",
                "workspace": {"seed_dir": "seed"}, "acceptance": {
                    "pytest": {"enabled": False, "args": []},
                    "file_assertions": [{"path": p, "operator": "exists", "expected": ""} for p in expected]}},
            "initial_files": files(initial), "oracle": {"expected_files": files(expected),
                "forbid_extra_files": True, "preserve_unmentioned": True}})
    return {"suite_id": suite_id, "suite_version": 1, "cases": cases}


def plan_text(case_id, outcome="pass"):
    def patch(path, old, new):
        return {"tool_name": "patch_file", "arguments": {"path": path, "old": old, "new": new}}
    plans = {
        CASE_IDS[0]: [patch("inventory.txt", "quantity=10", "quantity=7")],
        CASE_IDS[1]: [patch("settings.ini", "模式=旧", "模式=新")],
        CASE_IDS[2]: [patch("stock.ini", "[store-b]\nquantity=7", "[store-b]\nquantity=4")],
        CASE_IDS[3]: [{"tool_name": "write_file", "arguments": {"path": "reports/summary.json", "content": '{"total":5}\n'}}],
        CASE_IDS[4]: [patch("config.ini", "timeout=15", "timeout=20"), patch("manifest.txt", "revision=1", "revision=2")],
    }
    steps = plans[case_id]
    if outcome == "fail":
        # All declared public exists assertions still pass. The independent
        # exact-byte Oracle detects the intentionally wrong target content.
        target = steps[0]["arguments"]["path"]
        steps = [{"tool_name": "write_file", "arguments": {"path": target, "content": "wrong\n"}}, *steps[1:]]
    elif outcome == "unsupported":
        steps = [{"tool_name": "write_file", "arguments": {"path": "nonportable?.txt", "content": "x"}}]
    elif outcome != "pass":
        raise ValueError("Unknown constructed outcome")
    return json.dumps({"schema_version": 1, "steps": [dict(step_id="s" + str(i), **step)
        for i, step in enumerate(steps, 1)]}, ensure_ascii=False)


class PlanAdapter:
    adapter_name = "evolution_static_ledger"
    model_id = "constructed-offline-plan-v1"

    def __init__(self, case_id=None, outcome="pass", ledger=None, connection=None):
        self.case_id, self.outcome, self.ledger, self.connection = case_id, outcome, ledger, connection

    def plan(self, request_json):
        from axis_evo.planning_adapter import PlanningResponse
        request = json.loads(request_json)
        assert "oracle" not in request and "hidden_oracle" not in request
        assert self.connection is None or not self.connection.in_transaction
        append_ledger(self.ledger, {"pid": os.getpid(), "adapter": self.adapter_name,
            "model": self.model_id, "request_sha256": sha(request_json.encode("utf-8")),
            "in_transaction": bool(self.connection and self.connection.in_transaction)})
        case_id = self.case_id or request["task_spec"]["task_id"]
        return PlanningResponse(plan_text(case_id, self.outcome), self.adapter_name, self.model_id)


def setup(path, case_count=5, tools=FILE_TOOLS, governed=True):
    from axis_evo.agent_episode_storage import initialize_agent_episode_schema
    from axis_evo.checkpoint_storage import initialize_checkpoint_schema
    from axis_evo.planning_provenance import initialize_skill_planning_schema
    from axis_evo.recovery_storage import initialize_recovery_schema
    from axis_evo.shadow_evaluation import create_shadow_suite
    from axis_evo.skill_binding import initialize_skill_binding_schema
    from axis_evo.skill_evolution import initialize_skill_evolution_schema, enable_evolution_governance
    from axis_evo.skill_manager import SkillManager
    from axis_evo.skill_storage import initialize_skill_schema
    from axis_evo.skill_trust import create_trust_assessment
    from axis_evo.skill_trust_storage import initialize_skill_trust_schema
    from axis_evo.storage import connect_database

    path = Path(path).resolve()
    path.mkdir(parents=True, exist_ok=True)
    connection = connect_database(path / "facts.sqlite3")
    for initialize in (initialize_skill_schema, initialize_skill_binding_schema, initialize_skill_planning_schema,
                       initialize_agent_episode_schema, initialize_checkpoint_schema, initialize_recovery_schema,
                       initialize_skill_trust_schema, initialize_skill_evolution_schema):
        initialize(connection)
    manager = SkillManager(connection)
    reference = manager.create_version("evolution.inventory", name="Existing inventory workflow",
        description="Controlled static fixture", instructions="Perform exact configuration changes; preserve other bytes.",
        allowed_tools=list(tools))
    manager.promote(reference.skill_id, reference.skill_version, "SHADOW")
    manager.promote(reference.skill_id, reference.skill_version, "TRUSTED")
    suite = create_shadow_suite(connection, suite_definition(case_count))
    policy = {"policy_id": POLICY_ID, "suite_id": SUITE_ID, "suite_sha256": suite.fact_sha256,
              "minimum_eligible_cases": 5, "repetitions_per_case": 1}
    if governed:
        enable_evolution_governance(connection, policy)
    source_assessment = create_trust_assessment(connection, reference.ref)
    return {"connection": connection, "manager": manager, "reference": reference, "source": reference,
            "suite": suite, "policy": policy, "source_assessment": source_assessment, "root": path,
            "path": path / "facts.sqlite3"}


def draft_for(info, **overrides):
    draft = {"name": "Revised exact inventory workflow", "description": "Caller-supplied deterministic revision",
        "instructions": "Replace values exactly, use unique context, preserve UTF-8/CRLF and unrelated bytes; update all specified files.",
        "allowed_tools": list(info["reference"].allowed_tools), "change_summary": "Make exact transformations explicit.",
        "reason_codes": ["USER_REQUESTED_IMPROVEMENT"],
        "supporting_evidence_ids": [info["source_assessment"].data["assessment_id"]],
        "declared_risks": ["Static plans do not demonstrate real-model Skill causality."],
        "expected_behavior_change": "Exact requested bytes with no unrelated mutation."}
    draft.update(overrides)
    return draft


def candidate(info, shadow=True, approve=True, materialize=True, **draft_overrides):
    from axis_evo.skill_evolution import (create_evolution_case, create_revision_proposal,
        approve_skill_revision, materialize_skill_candidate)
    c = info["connection"]
    case = create_evolution_case(c, info["reference"].ref,
        {"assessment_id": info["source_assessment"].data["assessment_id"]}, "User-requested exact configuration improvement")
    revision = create_revision_proposal(c, case.data["case_id"], draft_for(info, **draft_overrides))
    result = {"case": case, "revision": revision, "approval": None, "card": None}
    if approve:
        result["approval"] = approve_skill_revision(c, revision.data["revision_id"], revision.fact_sha256)
        if materialize:
            card = materialize_skill_candidate(c, revision.data["revision_id"])
            result["card"] = card
            if shadow:
                info["manager"].promote(card.skill_id, card.skill_version, "SHADOW")
    return result


def evaluate(info, cand, outcomes=None, reference_outcomes=None):
    from axis_evo.shadow_evaluation import create_shadow_trial, reserve_shadow_trial
    from axis_evo.skill_trust import create_skill_comparison, create_trust_assessment
    c = info["connection"]
    card = cand["card"] if isinstance(cand, dict) else cand
    outcomes, reference_outcomes = outcomes or {}, reference_outcomes or {}
    pairs, reference_trials, candidate_trials = [], [], []
    for case in info["suite"].data["cases"]:
        case_id = case["case_id"]
        ids = []
        for ref, choices, reports in ((info["reference"].ref, reference_outcomes, reference_trials),
                                      (card.ref, outcomes, candidate_trials)):
            outcome = choices.get(case_id, "pass")
            if outcome == "unknown":
                intent = reserve_shadow_trial(c, SUITE_ID, case_id, ref, PlanAdapter.adapter_name,
                    PlanAdapter.model_id, planning_parameters={"temperature": 0})
                from axis_evo.skill_trust_storage import get_shadow_trial
                report = get_shadow_trial(c, intent.data["trial_id"])
            else:
                report = create_shadow_trial(c, SUITE_ID, case_id, ref,
                    PlanAdapter(case_id, outcome, info["root"] / "adapter-ledger.jsonl", c),
                    planning_parameters={"temperature": 0})
            reports.append(report)
            ids.append(report["trial_id"])
        pairs.append({"case_id": case_id, "reference_trial_id": ids[0], "candidate_trial_id": ids[1]})
    comparison = create_skill_comparison(c, info["reference"].ref, card.ref, SUITE_ID, trial_pairs=pairs)
    assessment = create_trust_assessment(c, card.ref, comparison_id=comparison.data["comparison_id"])
    return {"comparison": comparison, "assessment": assessment, "pairs": pairs,
            "reference_trials": reference_trials, "candidate_trials": candidate_trials}


def qualified(path, **setup_options):
    from axis_evo.skill_evolution import propose_skill_promotion
    info = setup(path, **setup_options)
    cand = candidate(info)
    evaluation = evaluate(info, cand)
    promotion = propose_skill_promotion(info["connection"], cand["case"].data["case_id"], cand["card"].ref,
        evaluation["assessment"].data["assessment_id"], gate_policy_id=POLICY_ID)
    return {**info, **cand, **evaluation, "candidate": cand["card"], "promotion": promotion}


def facts(connection):
    names = [r[0] for r in connection.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {name: [dict(r) for r in connection.execute('SELECT * FROM main."' + name + '" ORDER BY 1')]
            for name in names}


class IndependentSQLOracle:
    """Ground truth from raw SQLite rows; no production inspectors or hashes."""

    def __init__(self, database):
        self.connection = sqlite3.connect(database, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA query_only=ON")

    def inspect(self):
        c = self.connection
        raw = facts(c)
        errors = []
        for table, rows in raw.items():
            for row in rows:
                if "fact_json" in row:
                    data = json.loads(row["fact_json"])
                    if canonical(data).decode("utf-8") != row["fact_json"] or sha(row["fact_json"].encode("utf-8")) != row["fact_sha256"]:
                        errors.append(table + ":invalid_fact_hash")
                if "card_json" in row and sha(row["card_json"].encode("utf-8")) != row["card_sha256"]:
                    errors.append(table + ":invalid_card_hash")
        versions = raw["skill_versions"]
        by_skill = {}
        for row in versions:
            by_skill.setdefault(row["skill_id"], []).append(row["skill_version"])
        for skill, numbers in by_skill.items():
            if sorted(numbers) != list(range(1, len(numbers) + 1)):
                errors.append(skill + ":noncontiguous_versions")
        states = {}
        for row in raw["skill_state_events"]:
            states.setdefault((row["skill_id"], row["skill_version"]), []).append(row)
        for ref, rows in states.items():
            rows.sort(key=lambda r: r["transition_seq"])
            if [r["state"] for r in rows] != ["CANDIDATE", "SHADOW", "TRUSTED"][:len(rows)]:
                errors.append(str(ref) + ":invalid_lifecycle")
        def indexed(table, key):
            return {json.loads(r["fact_json"])[key]: (json.loads(r["fact_json"]), r["fact_sha256"])
                    for r in raw.get(table, [])}
        cards = {(r["skill_id"], r["skill_version"]): r for r in versions}
        revisions = indexed("skill_revision_proposals", "revision_id")
        revision_approvals = indexed("skill_revision_approvals", "revision_id")
        candidate_receipts = indexed("skill_evolution_candidates", "revision_id")
        proposals = indexed("skill_promotion_proposals", "proposal_id")
        promotion_approvals = indexed("skill_promotion_approvals", "proposal_id")
        promotion_receipts = indexed("skill_promotion_receipts", "proposal_id")
        activation_proposals = indexed("skill_activation_proposals", "activation_id")
        activation_approvals = indexed("skill_activation_approvals", "activation_id")
        activation_events = indexed("skill_activation_events", "activation_id")
        for rid, (record, _) in candidate_receipts.items():
            try:
                revision, revision_sha = revisions[rid]
                approval, approval_sha = revision_approvals[rid]
                ref = (record["skill_id"], record["skill_version"])
                card = cards[ref]
                content = json.loads(card["card_json"])
                first = states[ref][0]
                expected_source = {"kind": "DERIVED", **revision["parent_skill_ref"]}
                valid = (approval["approved_sha256"] == revision_sha == record["revision_sha256"]
                    and approval_sha == record["approval_sha256"] and card["card_sha256"] == record["card_sha256"]
                    and content["source"] == expected_source and record["parent_skill_ref"] == revision["parent_skill_ref"]
                    and record["case_id"] == revision["case_id"] and record["transition_seq"] == first["transition_seq"] == 1
                    and record["created_at"] == first["occurred_at"]
                    and all(content[k] == revision["draft"][k] for k in ("name", "description", "instructions", "allowed_tools")))
                if not valid:
                    errors.append(rid + ":candidate_approval_card_event_mismatch")
            except (KeyError, IndexError):
                errors.append(rid + ":candidate_link_missing")
        for pid, (record, _) in promotion_receipts.items():
            try:
                proposal, proposal_sha = proposals[pid]
                approval, approval_sha = promotion_approvals[pid]
                candidate_record, candidate_sha = candidate_receipts[record["revision_id"]]
                ref = (record["skill_id"], record["skill_version"])
                event = next(r for r in states[ref] if r["transition_seq"] == record["transition_seq"])
                valid = (approval["approved_sha256"] == proposal_sha == record["proposal_sha256"]
                    and approval_sha == record["approval_sha256"]
                    and proposal["candidate_skill_ref"] == {"skill_id": ref[0], "skill_version": ref[1]}
                    and proposal["candidate_sha256"] == candidate_sha
                    and proposal["revision_id"] == record["revision_id"]
                    and (candidate_record["skill_id"], candidate_record["skill_version"]) == ref
                    and record["card_sha256"] == cards[ref]["card_sha256"]
                    and record["target_state"] == event["state"] == "TRUSTED"
                    and record["transition_occurred_at"] == record["created_at"] == event["occurred_at"]
                    and record["gate_manifest_sha256"] == proposal["gate"]["manifest_sha256"]
                    and sha(canonical(proposal["gate"]["manifest"])) == proposal["gate"]["manifest_sha256"])
                if not valid:
                    errors.append(pid + ":promotion_approval_receipt_event_mismatch")
            except (KeyError, IndexError, StopIteration):
                errors.append(pid + ":promotion_link_missing")
        governed = raw.get("evolution_governance", [])
        if governed:
            governance = json.loads(governed[0]["fact_json"])
            baseline = {(a[0]["card"]["skill_id"], a[0]["card"]["skill_version"])
                        for a in governance["baseline_trusted"]}
            receipt_refs = [(r["skill_id"], r["skill_version"]) for r, _ in promotion_receipts.values()]
            for ref, history in states.items():
                if history[-1]["state"] == "TRUSTED" and ref not in baseline and receipt_refs.count(ref) != 1:
                    errors.append(str(ref) + ":governed_trusted_without_unique_receipt")
        activation_by_skill = {}
        for aid, (event, event_sha) in activation_events.items():
            activation_by_skill.setdefault(event["skill_id"], []).append((event, event_sha))
            try:
                proposal, proposal_sha = activation_proposals[aid]
                approval, approval_sha = activation_approvals[aid]
                ref = (event["skill_id"], event["skill_version"])
                valid = (approval["approved_sha256"] == proposal_sha == event["proposal_sha256"]
                    and approval_sha == event["approval_sha256"]
                    and (proposal["skill_id"], proposal["skill_version"]) == ref
                    and proposal["eligibility"]["card_sha256"] == cards[ref]["card_sha256"]
                    and states[ref][-1]["state"] == "TRUSTED"
                    and proposal["previous_activation_seq"] + 1 == event["activation_seq"]
                    and all(proposal[k] == event[k] for k in ("previous_event_id", "previous_event_sha256")))
                if not valid:
                    errors.append(aid + ":activation_approval_event_mismatch")
            except (KeyError, IndexError):
                errors.append(aid + ":activation_link_missing")
        preferred = {}
        for sid, events in activation_by_skill.items():
            events.sort(key=lambda item: item[0]["activation_seq"])
            previous_id, previous_sha = None, None
            for sequence, (event, event_sha) in enumerate(events, 1):
                if (event["activation_seq"] != sequence or event["previous_event_id"] != previous_id
                        or event["previous_event_sha256"] != previous_sha):
                    errors.append(sid + ":activation_prefix_mismatch")
                previous_id, previous_sha = event["activation_id"], event_sha
            preferred[sid] = {"skill_id": sid, "skill_version": events[-1][0]["skill_version"]}
        fixture = {case["case_id"]: case for case in suite_definition()["cases"]}
        intents = indexed("shadow_trial_intents", "trial_id")
        independent_trials = []
        for trial, (result, _) in indexed("shadow_trial_results", "trial_id").items():
            intent = intents[trial][0]
            if intent["suite_id"] != SUITE_ID:
                continue
            evaluation = result["evaluation"]
            simulation = evaluation["simulation"]
            if simulation is None:
                continue
            definition = fixture[intent["case_id"]]
            expected = {p: base64.b64decode(v) for p, v in definition["initial_files"].items()}
            expected.update({p: base64.b64decode(v) for p, v in definition["oracle"]["expected_files"].items()})
            final = {p: base64.b64decode(v) for p, v in simulation["final_files"].items()}
            passed = final == expected
            if evaluation["oracle"]["passed"] != passed:
                errors.append(trial + ":independent_file_oracle_disagrees")
            independent_trials.append({"trial_id": trial, "case_id": intent["case_id"],
                "skill_ref": {k: intent[k] for k in ("skill_id", "skill_version")},
                "exact_file_oracle_passed": passed})
        receipts = [record for record, _ in promotion_receipts.values()]
        approvals = [record for record, _ in promotion_approvals.values()]
        return {"counts": {name: len(rows) for name, rows in raw.items()}, "raw": raw,
                "version_count": len(versions), "states": {sid + ":" + str(ver): rows[-1]["state"] for (sid, ver), rows in states.items()},
                "promotion_receipts": receipts, "promotion_approvals": approvals, "preferred": preferred,
                "independent_trials": independent_trials, "integrity_errors": errors}

    def close(self):
        self.connection.close()


class CrashConnection(sqlite3.Connection):
    def arm(self, root, fault):
        self.root, self.fault, self.pending = Path(root), fault, False
        table = FAULT_TABLES.get(fault, (None, None))[0]
        def authorizer(action, first, second, database, trigger):
            if action == sqlite3.SQLITE_INSERT and first == table:
                self.pending = True
            return sqlite3.SQLITE_OK
        self.set_authorizer(authorizer)

    def die(self, phase):
        table = FAULT_TABLES[self.fault][0]
        write_json(self.root / "boundary.json", {"fault": self.fault, "table": table, "phase": phase,
            "pid": os.getpid(), "in_transaction": self.in_transaction, "exit_code": 70})
        os._exit(70)

    def commit(self):
        phase = FAULT_TABLES.get(getattr(self, "fault", None), (None, None))[1]
        if self.pending and phase == "before":
            self.die("before")
        super().commit()
        if self.pending and phase == "after":
            self.die("after")
        self.pending = False


def worker(root, fault):
    from axis_evo import skill_evolution as evo
    from axis_evo.skill_manager import SkillManager
    from axis_evo.skill_card import SkillRef
    root = Path(root)
    info = json.loads((root / "worker-input.json").read_text(encoding="utf-8"))
    c = sqlite3.connect(info["database"], isolation_level=None, factory=CrashConnection)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA synchronous=FULL")
    c.execute("PRAGMA busy_timeout=5000")
    c.arm(root, fault)
    manager = SkillManager(c)
    stage = info["stage"]
    if stage == "intent":
        evo.reserve_revision_intent(c, info["case_id"], info["draft"])
    elif stage == "revision":
        evo.record_revision_proposal(c, info["revision_id"])
    elif stage == "candidate":
        evo.materialize_skill_candidate(c, info["revision_id"])
    elif stage == "proposal":
        evo.propose_skill_promotion(c, info["case_id"], SkillRef(**info["candidate_ref"]), info["assessment_id"])
    elif stage == "approval":
        evo.approve_skill_promotion(c, info["proposal_id"], info["proposal_sha256"])
    elif stage == "promotion":
        evo.promote_evaluated_skill(c, info["proposal_id"], info["proposal_sha256"])
    elif stage == "activation":
        evo.activate_approved_skill(c, info["activation_id"], info["activation_sha256"])
    elif stage == "complete":
        # E0 begins at an approved proposal and completes real mutation APIs.
        evo.promote_evaluated_skill(c, info["proposal_id"], info["proposal_sha256"])
        proposal = evo.propose_skill_activation(c, SkillRef(**info["candidate_ref"]))
        evo.approve_skill_activation(c, proposal.data["activation_id"], proposal.fact_sha256)
        evo.activate_approved_skill(c, proposal.data["activation_id"], proposal.fact_sha256)
    else:
        raise ValueError(stage)
    if fault != "E0":
        raise AssertionError("Requested hard-exit boundary was not reached")
    c.close()


def run_fault(root, fault):
    from axis_evo import skill_evolution as evo
    root = Path(root)
    info = setup(root)
    c = info["connection"]
    case = evo.create_evolution_case(c, info["reference"].ref,
        {"assessment_id": info["source_assessment"].data["assessment_id"]}, "User-requested controlled improvement")
    payload = {"database": str(info["path"]), "case_id": case.data["case_id"], "draft": draft_for(info)}
    index = int(fault[1:])
    if index in (1, 2):
        payload["stage"] = "intent"
    else:
        intent = evo.reserve_revision_intent(c, case.data["case_id"], payload["draft"])
        payload["revision_id"] = intent.data["revision_id"]
        if index in (3, 4):
            payload["stage"] = "revision"
        else:
            revision = evo.record_revision_proposal(c, intent.data["revision_id"])
            evo.approve_skill_revision(c, revision.data["revision_id"], revision.fact_sha256)
            if index in (5, 6):
                payload["stage"] = "candidate"
            else:
                card = evo.materialize_skill_candidate(c, revision.data["revision_id"])
                info["manager"].promote(card.skill_id, card.skill_version, "SHADOW")
                payload["candidate_ref"] = card.ref.to_dict()
                evaluation = evaluate(info, card)
                payload["assessment_id"] = evaluation["assessment"].data["assessment_id"]
                if index in (7, 8):
                    payload["stage"] = "proposal"
                else:
                    proposal = evo.propose_skill_promotion(c, case.data["case_id"], card.ref, payload["assessment_id"])
                    payload.update(proposal_id=proposal.data["proposal_id"], proposal_sha256=proposal.fact_sha256)
                    if index in (9, 10):
                        payload["stage"] = "approval"
                    else:
                        evo.approve_skill_promotion(c, payload["proposal_id"], payload["proposal_sha256"])
                        if index in (11, 12):
                            payload["stage"] = "promotion"
                        elif index == 0:
                            payload["stage"] = "complete"
                        else:
                            evo.promote_evaluated_skill(c, payload["proposal_id"], payload["proposal_sha256"])
                            activation = evo.propose_skill_activation(c, card.ref)
                            evo.approve_skill_activation(c, activation.data["activation_id"], activation.fact_sha256)
                            payload.update(stage="activation", activation_id=activation.data["activation_id"], activation_sha256=activation.fact_sha256)
    before = facts(c)
    old_rows = {table: rows for table, rows in before.items() if table in ("runs", "events") or table.startswith("recovery_")}
    old_card = before["skill_versions"][0]
    c.close()
    write_json(root / "worker-input.json", payload)
    env = os.environ.copy()
    env.update(PYTHONPATH=str(REPO / "src"), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    started = perf_counter_ns()
    completed = subprocess.run([sys.executable, str(Path(__file__).resolve()), "worker", str(root), fault],
        env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    latency_ms = (perf_counter_ns() - started) / 1_000_000
    oracle = IndependentSQLOracle(payload["database"])
    result = oracle.inspect()
    oracle.close()
    replay_attempts, replay_rejected, replay_mutations = 0, 0, 0
    if index in (0, 4, 6, 10, 12, 14):
        reopened = sqlite3.connect(payload["database"], isolation_level=None)
        reopened.row_factory = sqlite3.Row
        reopened.execute("PRAGMA foreign_keys=ON")
        before_replay = facts(reopened)
        replay_attempts = 1
        try:
            if index == 4:
                evo.record_revision_proposal(reopened, payload["revision_id"])
            elif index == 6:
                evo.materialize_skill_candidate(reopened, payload["revision_id"])
            elif index == 10:
                evo.approve_skill_promotion(reopened, payload["proposal_id"], payload["proposal_sha256"])
            elif index in (0, 12):
                evo.promote_evaluated_skill(reopened, payload["proposal_id"], payload["proposal_sha256"])
            else:
                evo.activate_approved_skill(reopened, payload["activation_id"], payload["activation_sha256"])
        except (ValueError, sqlite3.IntegrityError):
            replay_rejected = 1
        replay_mutations = int(facts(reopened) != before_replay)
        reopened.close()
    result.update(fault=fault, process_exit_code=completed.returncode, stdout=completed.stdout, stderr=completed.stderr,
        boundary=json.loads((root / "boundary.json").read_text(encoding="utf-8")) if (root / "boundary.json").exists() else None,
        old_history_unchanged=all(result["raw"].get(t) == rows for t, rows in old_rows.items()),
        old_card_unchanged=result["raw"]["skill_versions"][0] == old_card,
        live_provider_calls=0, revision_model_calls=0, token_usage=None, subprocess_latency_ms=latency_ms,
        replay_attempts=replay_attempts, replay_rejected=replay_rejected, replay_mutations=replay_mutations,
        python=sys.version, sqlite=sqlite3.sqlite_version, database=payload["database"])
    write_json(root / "fault-result.json", result)
    return result


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "worker":
        worker(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit("Usage: evolution_support.py worker ROOT E0..E14")
