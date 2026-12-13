"""Offline crash demo. Only synthetic data in a fresh temporary directory is written."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import recovery_harness as harness
from axis_evo.inspector import inspect_database
from axis_evo.recovery_continuation import execute_approved_recovery
from axis_evo.recovery_manager import assess_recovery, propose_recovery, assess_and_record_recovery
from axis_evo.tools import WriteFileTool


def inspect_source(info):
    run_id = info["source_run_id"]
    report = inspect_database(info["database"], run_id)
    assert report["trace"]["consistent"]
    assert "EXECUTION_RESULT_UNKNOWN" in report["observations"]
    uri = Path(info["database"]).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        counts = dict(db.execute(
            "SELECT event_type, count(*) FROM events WHERE run_id=? GROUP BY event_type", (run_id,)
        ))
    assert (counts["TOOL_INTENT"], counts["TOOL_RESULT"]) == (2, 1)
    return report


def verify_approval(db, case, info):
    boundary = harness.boundary(info)
    assessment = assess_and_record_recovery(db, case.case_id, boundary=boundary)
    assets = Path(info["root"]) / "proposal"
    assets.mkdir()
    proposal = propose_recovery(db, case.case_id, assessment.assessment_id,
                                harness.registry(), assets, boundary=boundary)

    def submit(digest):
        return execute_approved_recovery(db, case.case_id, proposal.proposal_id,
                                         digest, harness.registry(), boundary=boundary)

    def reject(digest, reason):
        try:
            submit(digest)
        except ValueError as error:
            if reason not in str(error):
                raise
        else:
            raise AssertionError("Unexpected approval")

    entries = []
    write = WriteFileTool.execute

    def observe(tool, sandbox, arguments):
        entries.append(arguments["path"])
        return write(tool, sandbox, arguments)

    with patch.object(WriteFileTool, "execute", observe):
        reject("0" * 64, "digest approval")
        assert db.execute("SELECT count(*) FROM recovery_dispatches").fetchone()[0] == 0
        child = submit(proposal.recovery_sha256)
        reject(proposal.recovery_sha256, "already reserved")
    assert db.execute("SELECT count(*) FROM recovery_dispatches").fetchone()[0] == 1
    steps = db.execute("SELECT step_id FROM events WHERE run_id=? AND event_type='TOOL_INTENT'",
                       (child.run_id,)).fetchall()
    assert [row[0] for row in steps] == ["third"] and entries == ["done.txt"]
    assert child.status == "COMPLETED"
    assert (Path(child.workspace_path) / "done.txt").read_bytes() == harness.DONE_BYTES
    print("approval      wrong=REJECTED  exact=COMPLETED  duplicate=REJECTED")
    print("child         dispatch=1  tool_entries=1  write_file(done.txt)")


def main():
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    with TemporaryDirectory(prefix="axis-core-") as temp:
        for mode, label, expected in (
            ("before", "before_effect", "HALTED_UNKNOWN"),
            ("crash_b", "after_effect", "AWAITING_APPROVAL"),
        ):
            info = harness.build_source(Path(temp) / mode, source_mode=mode)
            facts = harness.source_facts(info)
            files = harness.inspect_physical_state(info["source_workspace"])
            report = inspect_source(info)
            db, case = harness.prepare_recovery(info)
            with closing(db):
                state = assess_recovery(db, case.case_id, boundary=harness.boundary(info))["state"]
                assert state == expected
                print(f"{label:13} exit={info['source_exit_code']}  Intent=2  Result=1  UNKNOWN  {state}")
                if state == "AWAITING_APPROVAL":
                    verify_approval(db, case, info)
                else:
                    assert db.execute("SELECT count(*) FROM recovery_dispatches").fetchone()[0] == 0
            assert inspect_source(info) == report
            assert harness.source_facts(info) == facts
            assert harness.inspect_physical_state(info["source_workspace"]) == files
    print("PASS          source facts and workspace unchanged")


if __name__ == "__main__":
    main()
