"""Private, generated engineering data. These are not thesis holdout samples."""
import base64
from dataclasses import asdict
from pathlib import Path

from axis_evo.agent_episode_storage import seed_manifest
from axis_evo.hashing import canonical_json_bytes
from axis_evo.skill_trust_storage import digest


PROFILE = {'adapter_name': 'research-offline', 'model_id': 'deterministic-file-plan',
           'profile_id': 'engineering', 'profile_revision': 1, 'config_sha256': 'c' * 64,
           'effective_parameters': {'model': 'deterministic-file-plan', 'stream': False, 'n': 1},
           'transport': {'kind': 'injected-test', 'config_id': 'research-file-plan-v1'}}


def write_json(path, value):
    Path(path).write_bytes(canonical_json_bytes(value))


def dataset(root):
    root = Path(root)
    root.mkdir()
    cases = []
    for role, family, initial, final in (
        ('DEVELOPMENT', 'key_value', b'timeout=10\n', b'timeout=20\n'),
        ('DEVELOPMENT', 'structured_config', b'{"debug":true}\n', b'{"debug":false}\n'),
        ('GATE', 'preserve_sections', b'[net]\nport=80\n', b'[net]\nport=81\n'),
        ('GATE', 'idempotent_correction', b'ready=yes\n', b'ready=yes\n'),
        ('FINAL_HOLDOUT', 'multi_file', b'mode=a\n', b'mode=b\n'),
        ('FINAL_HOLDOUT', 'schema_sensitive', b'version=1\n', b'version=2\n'),
    ):
        cid = role.lower() + '_' + family
        case_root = root / cid
        seed = case_root / 'seed'
        seed.mkdir(parents=True)
        (seed / 'config.txt').write_bytes(initial)
        task = {'schema_version': 1, 'task_id': cid, 'title': cid, 'goal': 'Change configuration for ' + cid,
            'workspace': {'seed_dir': 'seed'}, 'acceptance': {'pytest': {'enabled': False, 'args': []},
            'file_assertions': [{'path': 'config.txt', 'operator': 'equals', 'expected': final.decode()}]}}
        oracle = {'expected_files': {'config.txt': base64.b64encode(final).decode()},
                  'forbid_extra_files': True, 'preserve_unmentioned': True}
        write_json(case_root / 'task.json', task)
        write_json(case_root / 'oracle.json', oracle)
        cases.append({'case_id': cid, 'task_family': family, 'case_role': role,
            'task_spec_path': cid + '/task.json', 'task_spec_sha256': digest(task),
            'seed_path': cid + '/seed', 'seed_manifest_sha256': seed_manifest(seed)[1],
            'oracle_path': cid + '/oracle.json', 'oracle_sha256': digest(oracle),
            'tool_policy_id': 'portable-file-simulation-v1',
            'allowed_tools': ['patch_file', 'read_file', 'write_file'], 'model_profile_identity': PROFILE,
            'execution_budget': {'model_calls': 1, 'max_response_bytes': 65536, 'max_plan_steps': 10}})
    manifest = {'schema_version': 1, 'dataset_id': 'engineering-separated-families', 'dataset_version': 1,
                'data_status': 'ENGINEERING_FIXTURE', 'created_at': '2026-10-20T00:00:00Z', 'cases': cases}
    write_json(root / 'dataset.json', {'manifest': manifest, 'dataset_manifest_sha256': digest(manifest)})
    return root, manifest
