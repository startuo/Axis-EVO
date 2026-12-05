"""Carry one authorized Provider credential into a model-only process."""
import os
from pathlib import Path

from axis_evo.planning_adapter import PlanningTransportError

from .runtime_config import RuntimeConfig, parse_local_gateways, parse_provider_routes


CONFIG_FIELDS = frozenset({
    'data_dir', 'credentials', 'endpoints', 'local_gateways', 'provider_routes', 'flexible_providers',
})


def worker_authority(providers, profile, attempt_id):
    config = providers.config
    credential_env = providers.adapter(profile, attempt_id).credential_env
    env = {}
    credentials = {}
    if credential_env:
        secret = os.environ.get(credential_env)
        if not secret:
            raise PlanningTransportError('credentials')
        credentials[profile['credentialRef']] = credential_env
        env[credential_env] = secret
    descriptor = {
        'data_dir': str(config.data_dir),
        'credentials': credentials,
        'endpoints': list(config.endpoints),
        'local_gateways': [
            {'endpoint': gateway.endpoint, 'model_ids': list(gateway.model_ids)}
            for gateway in config.local_gateways
        ],
        'provider_routes': [route.to_dict() for route in config.provider_routes],
        'flexible_providers': config.flexible_providers,
    }
    return descriptor, env


def worker_config(descriptor):
    endpoints = tuple(descriptor['endpoints'])
    return RuntimeConfig(
        Path(descriptor['data_dir']), (), descriptor['credentials'], endpoints,
        parse_local_gateways(descriptor['local_gateways']),
        parse_provider_routes(descriptor['provider_routes'], endpoints),
        flexible_providers=descriptor['flexible_providers'],
    )
