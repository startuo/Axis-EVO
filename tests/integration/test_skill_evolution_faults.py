"""Actual hard-exit evolution matrix, verified by a separate SQL reader."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.evolution_support import run_fault


@pytest.mark.parametrize("fault", ["E" + str(i) for i in range(15)])
def test_real_evolution_commit_fault_matrix(tmp_path, fault):
    result = run_fault(tmp_path / fault, fault)
    assert result["process_exit_code"] == (0 if fault == "E0" else 70), result["stderr"]
    assert not result["integrity_errors"]
    assert result["old_history_unchanged"] and result["old_card_unchanged"]
    assert result["live_provider_calls"] == result["revision_model_calls"] == 0
    assert result["token_usage"] is None
    assert result["replay_attempts"] == result["replay_rejected"]
    assert result["replay_mutations"] == 0
    counts, index = result["counts"], int(fault[1:])
    if index:
        boundary = result["boundary"]
        assert boundary["fault"] == fault and boundary["exit_code"] == 70
        assert boundary["phase"] == ("before" if index % 2 else "after")
        assert boundary["in_transaction"] is bool(index % 2)
    assert counts["skill_revision_intents"] == (0 if index == 1 else 1)
    assert counts["skill_revision_proposals"] == (0 if index in (1, 2, 3) else 1)
    expected_versions = 1 if index in (1, 2, 3, 4, 5) else 2
    assert result["version_count"] == expected_versions
    assert counts["skill_evolution_candidates"] == expected_versions - 1
    assert counts["skill_promotion_proposals"] == (1 if index == 0 or index >= 8 else 0)
    assert counts["skill_promotion_approvals"] == (1 if index == 0 or index >= 10 else 0)
    assert counts["skill_promotion_receipts"] == (1 if index == 0 or index >= 12 else 0)
    assert counts["skill_activation_events"] == (1 if index in (0, 14) else 0)
    if index in (0, 14):
        assert result["preferred"]["evolution.inventory"]["skill_version"] == 2
    else:
        assert result["preferred"] == {}
    if expected_versions == 2:
        expected_state = "CANDIDATE" if index == 6 else "TRUSTED" if index == 0 or index >= 12 else "SHADOW"
        assert result["states"]["evolution.inventory:2"] == expected_state
    # Approval is append-only: consumption is proved by the unique receipt,
    # rather than an update to the historical approval row.
    assert len(result["promotion_receipts"]) <= len(result["promotion_approvals"]) <= 1
