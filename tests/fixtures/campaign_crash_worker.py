"""A real process exits at the existing production promotion commit boundary."""
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.evolution_support import CrashConnection
from axis_evo.skill_evolution import promote_evaluated_skill


if __name__ == '__main__':
    root, fault = Path(sys.argv[1]), sys.argv[2]
    data = json.loads((root / 'input.json').read_text('utf-8'))
    c = sqlite3.connect(data['database'], isolation_level=None,
                        factory=sqlite3.Connection if data.get('action') == 'evaluate' else CrashConnection)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA synchronous=FULL')
    c.execute('PRAGMA busy_timeout=5000')
    if data.get('action') == 'evaluate':
        from axis_evo.evaluation_campaign import execute_evaluation_campaign
        from axis_evo.evaluation_campaign_adapter import bind_campaign_adapter
        profile = data['profile']
        class Adapter:
            adapter_name, model_id = profile['adapter_name'], profile['model_id']
            campaign_transport = profile['transport']
            def plan(self, request):
                assert not c.in_transaction
                (root / 'model-boundary.json').write_text(json.dumps({'phase': 'LOCAL_ADAPTER_ENTRY',
                    'inTransaction': c.in_transaction, 'exitCode': 70}), encoding='utf-8')
                os._exit(70)
        execute_evaluation_campaign(c, data['campaign_id'], bind_campaign_adapter(Adapter(), profile))
        raise AssertionError('Evaluation hard-exit boundary was not reached')
    c.arm(root, fault)
    promote_evaluated_skill(c, data['proposal_id'], data['proposal_sha256'])
    raise AssertionError('Hard-exit boundary was not reached')
