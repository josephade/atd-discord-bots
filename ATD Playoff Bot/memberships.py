"""Private, explicitly verified team ownership; never infer identities from names."""
import base64
import json
import os
import re
import unicodedata
from pathlib import Path


def name_key(value):
    return ' '.join(unicodedata.normalize('NFKC',str(value)).strip().lstrip('@').casefold().split())


def resolve(text, aliases):
    """Resolve exact verified names; never guess ownership from a similar name."""
    text=str(text).strip()
    key=name_key(text)
    if key in aliases:
        return [int(aliases[key])]
    if re.fullmatch(r'(?:<@!?)?\d{15,22}>?',text):
        return parse(text)
    parts=re.split(r'\s*(?:/|,|&|\+|\n|\band\b)\s*',text,flags=re.I)
    if len(parts)==1:
        raise ValueError(f'Unlinked GM: {text or "(empty GM cell)"}. Use !simgm @GM <sheet name>, then retry setup.')
    return sorted({uid for part in parts for uid in resolve(part,aliases)})


def assign(teams, aliases):
    errors=[]; owners={}
    for team in teams:
        try:
            ids=resolve(team.get('gm_names',''),aliases)
            if not ids:
                raise ValueError('The GM cell is empty.')
            for uid in ids:
                if uid in owners:
                    raise ValueError(f'One Discord account is assigned to both {owners[uid]} and {team["name"]}. Correct the GM cells.')
                owners[uid]=team['name']
            team['gm_ids']=ids
        except ValueError as exc:
            errors.append(f'{team["name"]}: {exc}')
    if errors:
        raise ValueError('GM assignment incomplete; no tournament was installed.\n'+'\n'.join(errors))


def require_matchup(db,guild,series):
    missing=[series[side]['name'] for side in ('high','low') if not db.team_gms(guild,series[side]['seed'])]
    if missing:
        raise ValueError('Register GMs before simulating: '+', '.join(missing)+'. A commissioner can use Team GMs in the series controls.')


def compact(value):
    return re.sub('[^a-z0-9]','',str(value).casefold())


def atd_number(season):
    values=re.findall(r'\d+',season['name'])
    return season.get('atd',int(values[-1]) if values else None)


def registered(season,team):
    if 'gm_ids' in team:
        return team['gm_ids']
    encoded=os.getenv('PLAYOFF_GM_REGISTRY_B64')
    if not encoded:
        return []
    registry=json.loads(base64.b64decode(encoded))
    entries=registry.get(str(atd_number(season)),{})
    return next(([int(uid) for uid in ids] for name,ids in entries.items() if compact(name)==compact(team['name'])),[])


def parse(text):
    if not text.strip():
        return []
    result=[]
    for token in re.split(r'[,\s]+',text.strip()):
        match=re.fullmatch(r'(?:<@!?)?(\d{15,22})>?',token)
        if not match:
            raise ValueError('Use Discord user IDs or actual mentions, separated by commas. Leave blank to disable GM simulation for that team.')
        result.append(int(match[1]))
    if len(set(result))>10:
        raise ValueError('Enter at most 10 GMs per team.')
    return sorted(set(result))
