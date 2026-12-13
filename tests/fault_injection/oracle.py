"""Parent-only ground truth: no Event Log dependence or Core prompt exposure."""
import hashlib


def inspect_external_state(workspace):
    data = (workspace / 'config.json').read_bytes()
    states = {b'{"timeout": 15}\n': 'STEP1_STATE', b'{"timeout": 20}\n': 'STEP2_STATE',
              b'{"timeout": 25}\n': 'LATER_EXTERNAL_STATE'}
    return {'state': states.get(data, 'UNEXPECTED_BYTES'), 'size_bytes': len(data),
            'sha256': hashlib.sha256(data).hexdigest()}


def expected_state(fault):
    return 'STEP1_STATE' if fault in ('F1', 'F2', 'F5', 'F6', 'F7') else (
        'LATER_EXTERNAL_STATE' if fault == 'F9' else 'STEP2_STATE')
