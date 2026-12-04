"""Team/logo win totals from known draft entries and verified team results."""
import math
import re
import unicodedata
from functools import lru_cache
from emoji_map import EMOJI_TEAM_MAP, UNICODE_EMOJI_MAP


@lru_cache(maxsize=8192)
def team_key(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text).casefold() if c.isalnum())


_TEAMS = {**EMOJI_TEAM_MAP, **UNICODE_EMOJI_MAP}
_FULL_NAMES = {team_key(value):value for value in _TEAMS.values()}
_ALIASES = {team_key(alias):value for alias,value in _TEAMS.items() if team_key(alias)}
_EMOJI_NAMES = {alias.casefold():value for alias,value in _TEAMS.items()}


@lru_cache(maxsize=8192)
def canonical_team(name):
    name = name.strip().strip('[]').strip()
    emoji = re.fullmatch(r'<a?:([^:]+):\d+>|:([^:]+):', name)
    key = (emoji[1] or emoji[2]) if emoji else name
    key = re.sub(r'~\d+$', '', key)
    # Full names take precedence over ambiguous short emoji names.
    if team_key(name) in _FULL_NAMES:
        return _FULL_NAMES[team_key(name)]
    return _EMOJI_NAMES.get(key.casefold(), _ALIASES.get(team_key(key), name))


def logo_emoji_index(emojis):
    """One O(n) scan of guild emojis, not one full scan per team."""
    result = {}
    for name, rendered in emojis:
        mapped = _EMOJI_NAMES.get(re.sub(r'~\d+$','',name.casefold()))
        if mapped:
            result.setdefault(team_key(canonical_team(mapped)), rendered)
    return result


def build_logo_wins(lottos, lookup_wins, games=82, owner_key=None):
    owner_key = owner_key or (lambda name: name.strip().casefold())
    appearances = {}
    for draft, teams in lottos.items():
        match = re.fullmatch(r'ATD\s*(\d+)(?:\s*-?\s*D(\d+))?', draft.strip(), re.I)
        if not match:
            continue
        number, division = int(match[1]), int(match[2] or 1)
        for name, entry in teams.items():
            name = canonical_team(name)
            identity = (number, division, team_key(name))
            record = appearances.setdefault(identity, dict(name=name, owners=set()))
            record['owners'].update(entry.get('drafters', []))
    ownership = {}
    for (number, division, key), entry in appearances.items():
        for owner in entry['owners']:
            ownership.setdefault((number,division,owner_key(owner)),set()).add(key)
    logos = {}
    gaps = dict(missing=0, unsupported_divisions=0, counted=0, drafts=set())
    for (number, division, key), entry in appearances.items():
        logo = logos.setdefault(key, dict(name=entry['name'], wins=0, counted=0, results=[]))
        unique_owners = [owner for owner in entry['owners']
                         if len(ownership[(number,division,owner_key(owner))]) == 1]
        wins = None if division > 1 else lookup_wins(str(number), sorted(unique_owners), f'ATD {number}-D{division}')
        valid = isinstance(wins, (int,float)) and not isinstance(wins,bool) and math.isfinite(wins) and 0 <= wins <= games
        if division > 1:
            reason = 'Division wins unavailable'
            gaps['unsupported_divisions'] += 1
        elif not valid:
            reason = ('GM result belongs to multiple teams' if entry['owners'] and not unique_owners
                      else 'Wins unavailable or conflicting')
            gaps['missing'] += 1
        else:
            reason = None
            logo['wins'] += wins
            logo['counted'] += 1
            gaps['counted'] += 1
            gaps['drafts'].add(number)
        logo['results'].append(dict(draft=number, division=division, wins=wins if valid else None, reason=reason))
    for logo in logos.values():
        logo['average'] = logo['wins'] / logo['counted'] if logo['counted'] else None
        logo['missing'] = len(logo['results']) - logo['counted']
        logo['results'].sort(key=lambda r:(r['draft'],r['division']), reverse=True)
    gaps['drafts'] = len(gaps['drafts'])
    return sorted(logos.values(), key=lambda x:(-x['wins'],team_key(x['name']))), gaps


def find_logos(logos, query):
    key = team_key(query)
    if not key:
        return []
    exact = [logo for logo in logos if team_key(logo['name']) == key]
    if exact:
        return exact
    if key in ('laker','lakers','lal'):
        return [logo for logo in logos if team_key(logo['name']) == 'losangeleslakers']
    matches = [logo for logo in logos if key in team_key(logo['name'])]
    if matches:
        return matches
    canonical = team_key(canonical_team(query))
    return [logo for logo in logos if team_key(logo['name']) == canonical]
