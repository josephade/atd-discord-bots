"""Listed NBA size, with bounded physical matchup estimates (not tracking data)."""
import json
from pathlib import Path
import re
import unicodedata
import matchups


def key(name):
    return re.sub(r'[^a-z0-9]', '', unicodedata.normalize('NFKD', name).encode('ascii','ignore').decode().lower())


DATA=json.loads(Path(__file__).with_name('physical_bios.json').read_text(encoding='utf-8'))
BIOS={key(n):v for n,v in DATA['players'].items()}
VARIANTS={key(n):v for n,v in DATA.get('variants',{}).items()}
ALIASES={'ronartest':'mettaworldpeace','nenehilario':'nene','fatlever':'lafayettelever',
         'tinyarchibald':'natearchibald'}


def attach(players):
    for player in players:
        k=key(player['name']);k=ALIASES.get(k,k)
        candidates=VARIANTS.get(k,[])
        bio=BIOS.get(k)
        if candidates:
            # NBA's display names can omit Jr./Sr. Resolve the season first;
            # a dictionary's last matching name is not an identity decision.
            import historical
            try:start=int(historical.season(player['year'])[:4])
            except (ValueError,TypeError,KeyError):start=None
            matches=[x for x in candidates if start is not None and x['from_year']<=start<=x['to_year']]
            bio=matches[0] if len(matches)==1 else None
            p=player['profile']
            if str(p.get('physical_source','')).startswith('NBA Stats PlayerIndex'):
                # Repair old automatic measurements, preserving per-field
                # manual values that differ from every source candidate.
                for field in ('height_inches','weight_lbs'):
                    if field in p and any(p[field]==x[field] for x in candidates):
                        p.pop(field,None)
        if bio:
            p=player['profile']
            for field in ('height_inches','weight_lbs'):
                if bio.get(field) is not None:p.setdefault(field,bio[field])
            p.setdefault('physical_source',DATA['source']+'; '+DATA['retrieved'])
            p['physical_nba_id']=bio['nba_id']
        elif candidates:
            player['profile'].pop('physical_nba_id',None)


def size(player):
    p=player['profile']
    h,w=p.get('height_inches'),p.get('weight_lbs')
    if not isinstance(h,(int,float)) or not isinstance(w,(int,float)) or not 60<h<100 or not 100<w<450:
        return None
    # Mass relative to frame is only a strength proxy. Manual scouting can
    # override it; reach, technique and team help remain separate inputs.
    return h,p.get('strength_proxy',w/(h*h))


def matchup(player, defenders, minutes, interior):
    own=size(player)
    if own is None:return dict(height_edge=0,strength_edge=0,two_bonus=0,three_bonus=0,opportunity=1,estimated=True)
    slot={'PG':0,'SG':1,'SF':2,'PF':3,'C':4}[player['position']]
    height=strength=0
    for j in (slot,slot+5):
        other=size(defenders[j])
        if other is None:continue
        weight=minutes[j]/max(48,sum(minutes[k] for k in (slot,slot+5)))
        height+=(own[0]-other[0])*weight
        strength+=(own[1]/other[1]-1)*weight
    height=matchups.clamp(height,-8,8)
    strength=matchups.clamp(strength,-.35,.35)
    rim=matchups.rim_share(player)
    # Taller release helps jump shots; compact, heavier frames help interior
    # attacks. Neither erases elite defenders or weak-side rim protection.
    jump=max(0,height)*.006*(1-rim)
    post=strength*.36*rim
    help=1-.60*min(1,interior)
    bonus=matchups.clamp((jump+post)*help,-.05,.08)
    three=matchups.clamp(height*.003,-.015,.018)
    return dict(height_edge=round(height,3),strength_edge=round(strength,4),
                two_bonus=bonus,three_bonus=three,
                opportunity=matchups.clamp(1+3*bonus,.85,1.24),estimated=True)
