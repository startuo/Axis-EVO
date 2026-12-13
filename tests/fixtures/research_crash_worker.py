"""Hard exit after a claimed call or after its real Core Result commit."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.research_support import PROFILE
from axis_evo.planning_adapter import PlanningResponse
from axis_evo.research_dataset import load_research_dataset
from axis_evo import research_runner


class Adapter:
    adapter_name, model_id = PROFILE['adapter_name'], PROFILE['model_id']
    campaign_transport = PROFILE['transport']

    def plan(self, request):
        if sys.argv[4] == 'after_claim':
            os._exit(70)
        assertion = json.loads(request)['task_spec']['acceptance']['file_assertions'][0]
        plan = {'schema_version': 1, 'steps': [{'step_id': 'write-config', 'tool_name': 'write_file',
            'arguments': {'path': assertion['path'], 'content': assertion['expected']}}]}
        return PlanningResponse(json.dumps(plan), self.adapter_name, self.model_id)


if __name__ == '__main__':
    directory, data, sha, fault = sys.argv[1:]
    if fault == 'after_core_result':
        research_runner._observe = lambda *_: os._exit(70)
    research_runner.execute_research_experiment(directory, load_research_dataset(data, 'dataset.json'), Adapter(), sha)
    raise AssertionError('Hard-exit boundary was not reached')
