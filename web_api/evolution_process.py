"""Supervise bounded Skill evolution subprocesses and their observed exits."""
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

from axis_evo.process_limits import managed_popen, terminate_tree, close_process_job
from .process_environment import child_environment
from .schemas import ApiError


class EvolutionSupervisor:
    def __init__(self, service):
        self.service = service
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='axis-evolution-supervisor')
        self.slots = threading.BoundedSemaphore(8)
        self.active = {}
        self.lock = threading.Lock()
        self.closed = False

    def running(self, identity):
        with self.lock:
            process = self.active.get(identity)
        return bool(process and process.poll() is None)

    def submit(self, project, record_intent, phase='generation'):
        """Admit a worker before recording an intent, then require commit before launch."""
        committed = Future()
        with self.lock:
            if self.closed or not self.slots.acquire(blocking=False):
                raise ApiError('EVOLUTION_BUSY', 'The bounded evolution worker queue is unavailable.', 429)
            try:
                queued = self.pool.submit(self._watch_committed, project, committed, phase)
            except BaseException as error:
                committed.cancel()
                self.slots.release()
                if isinstance(error, RuntimeError):
                    raise ApiError('EVOLUTION_BUSY', 'The bounded evolution worker queue is unavailable.', 429) from error
                raise
            queued.add_done_callback(lambda _: self.slots.release())
            try:
                intent = record_intent()
                committed.set_result(intent['id'])
            except BaseException:
                committed.cancel()
                raise
            return intent

    def _watch_committed(self, project, committed, phase):
        try:
            identity = committed.result()
        except CancelledError:
            return
        self._watch(project, identity, phase)

    def _watch(self, project, identity, phase):
        service, process = self.service, None
        worker = 'evolution-worker-' + uuid4().hex
        try:
            fact = service._load(project, identity)
            profile = fact['body']['provider']
            runtime = service.runtime
            if runtime._supervisor is None:
                raise ValueError('Process-isolated runtime is required')
            env = child_environment()
            name = runtime.config.credentials[profile['credentialRef']]
            value = os.environ.get(name)
            if value:
                env[name] = value
            root = Path(__file__).resolve().parent.parent
            env['PYTHONPATH'] = str(root / 'src') + os.pathsep + str(root)
            command = [sys.executable, '-m', 'web_api.evolution_worker',
                       str(runtime._supervisor.descriptor), project, identity, phase]
            with self.lock:
                if self.closed:
                    return
                process = managed_popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name != 'nt')
                self.active[identity] = process
            service._insert(project, 'PROCESS_OBSERVATION', {'event': 'START_OBSERVED', 'pid': process.pid,
                'worker': worker, 'phase': phase}, parent=identity, slot=worker + '-start')
            # A five-case paired Shadow request can require ten bounded calls.
            deadline = time.monotonic() + (profile['timeout'] + 10) * (10 if phase == 'evaluation' else 1)
            while process.poll() is None:
                if self.closed or time.monotonic() >= deadline:
                    terminate_tree(process)
                    break
                time.sleep(0.05)
            process.wait(timeout=5)
            service._insert(project, 'PROCESS_OBSERVATION', {'event': 'EXIT_OBSERVED',
                'exitCode': process.returncode, 'worker': worker, 'phase': phase},
                parent=identity, slot=worker + '-exit')
        except Exception:
            # No error body or environment snapshot; absence of a result remains UNKNOWN.
            if process is not None and process.poll() is None:
                terminate_tree(process)
        finally:
            try:
                if process is not None:
                    close_process_job(process)
            finally:
                with self.lock:
                    self.active.pop(identity, None)

    def close(self):
        with self.lock:
            self.closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)
