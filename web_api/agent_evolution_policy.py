"""Read the effective Skill policy from its durable authority."""

POLICY_ID = 'agent-skill-product-gate-v4'
MODES = ('OFF', 'OBSERVE', 'AUTO')
POLICY_FIELDS = ('mode', 'revisionProfileId', 'revisionProfileRevision',
                 'reviewerProfileId', 'reviewerProfileRevision')


def read_policy(store, workspace_id, *, workspace=None):
    policies = store.records('evolution_policy', workspace_id=workspace_id, limit=1)
    if policies:
        record = policies[0]
        return {**record['payload'], 'id': record['id'], 'gatePolicyId': POLICY_ID}
    if workspace is None:
        workspace = store.get(workspace_id, 'workspace')['payload']
    return {
        'mode': 'OFF' if workspace.get('internalEvaluation') else 'OBSERVE',
        'revisionProfileId': None, 'revisionProfileRevision': None,
        'reviewerProfileId': None, 'reviewerProfileRevision': None,
        'id': None, 'gatePolicyId': POLICY_ID,
    }
