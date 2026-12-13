"""Real controller death: preserve UNKNOWN, reconcile committed Result, never replay."""
from pathlib import Path
import subprocess
import sys

import pytest

from test_research_runner import prepared, Adapter
from axis_evo.process_limits import child_environment
from axis_evo.research_runner import execute_research_experiment, inspect_research_experiment


@pytest.mark.parametrize('fault', ['after_claim', 'after_core_result'])
def test_research_hard_exit_resumes_only_unsubmitted_slots(prepared, fault):
    info, dataset, protocol, out, before = prepared
    repo = Path(__file__).resolve().parents[2]
    env = child_environment()
    env['PYTHONPATH'] = str(repo / 'src')
    env['PYTHONIOENCODING'] = 'utf-8'
    child = subprocess.run([sys.executable, str(repo / 'tests/fixtures/research_crash_worker.py'),
        str(out), dataset.root, protocol.fact_sha256, fault], cwd=repo, env=env,
        capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert child.returncode == 70, child.stderr
    initial = inspect_research_experiment(out)
    assert initial['modelDispatchReservations'] == 1
    assert initial['unknownAttempts'] == (1 if fault == 'after_claim' else 0)
    adapter = Adapter()
    final = execute_research_experiment(out, dataset, adapter, protocol.fact_sha256)
    assert len(adapter.calls) == 3
    assert final['modelDispatchReservations'] == 4
    assert final['unknownAttempts'] == (1 if fault == 'after_claim' else 0)
    from fixtures.evolution_support import facts
    assert facts(info['connection']) == before
