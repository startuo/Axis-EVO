"""Conversation-only process boundary. No Core database or workspace descriptor."""
from pathlib import Path
import sys

from .conversation_replies import _canonical, produce_reply, MAX_FACT_BYTES
from .agent_model_worker_authority import CONFIG_FIELDS, worker_config
from .provider_store import ProviderStore
from .schemas import no_redirected_parents, strict_json


def run_reply_worker(descriptor_path, request_id, worker_id):
    from .conversation_store import identity
    identity(request_id, 'chat')
    identity(worker_id, 'replyworker')
    path = Path(descriptor_path).absolute()
    no_redirected_parents(path)
    with path.open('rb') as stream:
        value = strict_json(stream.read(64 * 1024 + 1))
    if value.keys() != CONFIG_FIELDS | {'schema_version'} or type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise ValueError('Invalid reply worker descriptor')
    config = worker_config(value)
    if path.parent != config.data_dir or path.name != request_id + '-reply-worker.json':
        raise ValueError('Unbound reply worker descriptor')
    def emit_candidate(value):
        raw = _canonical(value).encode('utf-8')
        if len(raw) > MAX_FACT_BYTES + 1024:
            raise ValueError('Reply candidate exceeds its pipe budget')
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
    produce_reply(ProviderStore(config, initialize=False), request_id, worker_id, candidate_sink=emit_candidate)


if __name__ == '__main__':
    run_reply_worker(*sys.argv[1:])
