"""Rank recorded pick times, without substituting a timer's maximum length."""
import math


def rank_stallers(history, channel_id=None, draft_started=None):
    totals = {}
    for entry in history:
        if channel_id is not None and (entry.get('channel_id') != channel_id
                                      or entry.get('draft_started') != draft_started):
            continue
        try:
            seconds = float(entry['elapsed_seconds'])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(seconds) or seconds < 0:
            continue
        for uid in set(entry.get('user_ids', [])):
            row = totals.setdefault(uid, dict(user_id=uid, total=0.0, picks=0, longest=0.0))
            row['total'] += seconds
            row['picks'] += 1
            row['longest'] = max(row['longest'], seconds)
    for row in totals.values():
        row['average'] = row['total'] / row['picks']
    return sorted(totals.values(), key=lambda r: (-r['average'], -r['total'], r['user_id']))
