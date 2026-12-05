"""Worker entrypoint for one committed Skill evolution call."""
import re
import sys


def main(descriptor, project, identity, phase):
    if (not re.fullmatch(r'(generation|evo)_[0-9a-f]{32}', identity)
            or phase not in ('generation', 'evaluation')):
        raise ValueError('Invalid evolution worker identity')
    from .runtime_worker import load_service
    from .evolution_service import EvolutionService
    runtime = load_service(descriptor)
    service = EvolutionService(runtime, worker_mode=True)
    try:
        if phase == 'generation':
            service.generate_once(project, identity)
        else:
            service.evaluate_once(project, identity)
    finally:
        service.close()
        runtime.close()


if __name__ == '__main__':
    main(*sys.argv[1:])
