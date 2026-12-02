"""Team ownership belongs to a specific spreadsheet/tab, never a reused channel."""
from budget_rules import draft_key


def normalize(data):
    if data.get('version') == 2 and isinstance(data.get('drafts'), dict):
        return data
    # Old mappings have no reliable draft identity. Retain them for recovery,
    # but never silently reuse them for a different draft.
    return dict(version=2, drafts={}, legacy_unscoped=dict(data))


def for_draft(data, entry):
    key = draft_key(entry)
    if key is None:
        return {}
    return data['drafts'].setdefault(key, {})
