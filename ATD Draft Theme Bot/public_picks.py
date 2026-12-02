"""Resolve public Thanos picks by their configured selection channel."""
import re

import db

# Same single-line shape Timer Bot reads: "14. :logo: Player $10 2013".
NUMBERED_PICK_RE=re.compile(r'\d+\s*[.:](?!\d)\s*[^\n]*[^\W\d_][^\n]*')


def resolve(guild_id,channel_id,user_id):
    matches=[d for d in db.list_drafts(guild_id=guild_id)
             if d['theme']=='thanos' and d['status'] in ('active','paused')
             and d['state'].get('timer_channel_id')==channel_id]
    if not matches:return None
    if len(matches)!=1:raise ValueError('More than one Thanos draft uses this channel. Ask the commissioner to correct its channel link.')
    draft=matches[0];drafter=db.get_drafter_by_user(draft['id'],user_id)
    if not drafter:raise ValueError('You are not registered on a team in this draft.')
    return draft,drafter
