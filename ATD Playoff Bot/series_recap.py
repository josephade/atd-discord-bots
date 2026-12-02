"""Deterministic series notes from saved results, never an invented play log."""
from collections import Counter
import tendencies


def _key(name):return name.strip().casefold()


def notes(series,games):
    n=len(games)
    if not n:return []
    teams=[series['high'],series['low']]
    wins=[sum(g['winner']==s for g in games) for s in (0,1)]
    scores=[sum(g['scores'][s] for g in games)/n for s in (0,1)]
    leader=0 if wins[0]>=wins[1] else 1
    outcome=(f"{teams[leader]['name']} {'won' if max(wins)>=4 else 'leads'} {max(wins)}-{min(wins)}."
             if wins[0]!=wins[1] else f'Series tied {wins[0]}-{wins[1]}.')
    turnovers=[sum(sum(r['tov'] for r in g['boxes'][s]) for g in games)/n for s in (0,1)]
    result=[('Series story',f"{outcome} Average score: {teams[0]['name']} {scores[0]:.1f}, {teams[1]['name']} {scores[1]:.1f}. Turnovers/game: {turnovers[0]:.1f} / {turnovers[1]:.1f}.")]
    records=[{},{}]
    for g in games:
        for side in (0,1):
            roster=(g.get('rosters') or [teams[0]['roster'],teams[1]['roster']])[side]
            index={_key(p['name']):p for p in roster}
            for row in g['boxes'][side]:
                entry=records[side].setdefault(_key(row['name']),dict(player=index.get(_key(row['name'])),rows=[]))
                entry['rows'].append(row)
    def avg(entry,field):return sum(r[field] for r in entry['rows'])/n
    # Prefer the motion shooter the user wants explained; otherwise the most
    # active perimeter shooter. Do not equate a low realized % with a clamp.
    choices=[]
    for side in (0,1):
        for entry in records[side].values():
            p=entry['player']
            if not p:continue
            probe=dict(p,profile=dict(p['profile']));tendencies.attach([probe])
            attempts=sum(r['tpa'] for r in entry['rows'])
            if attempts:choices.append((bool(probe['profile'].get('motion_shooter')),attempts,side,entry))
    if choices:
        _,attempts,side,entry=max(choices,key=lambda x:(x[0],x[1]))
        p=entry['player'];made=sum(r['tpm'] for r in entry['rows']);pct=100*made/attempts
        slot={'PG':0,'SG':1,'SF':2,'PF':3,'C':4}.get(p['position'],1)
        opponents=[]
        for g in games:
            roster=(g.get('rosters') or [teams[0]['roster'],teams[1]['roster']])[1-side]
            opponents.append(roster[slot]['name'])
        opponent=Counter(opponents).most_common(1)[0][0]
        body=f"{p['name']} shot {made}/{attempts} from three ({pct:.1f}%)."
        expected=[(r['matchup_three_pct'],r['tpa']) for r in entry['rows'] if 'matchup_three_pct' in r and r['tpa']]
        if expected:
            target=100*sum(pct*a for pct,a in expected)/sum(a for _,a in expected)
            body+=f' Model shot-quality expectation: {target:.1f}%.'
        elif p['profile'].get('three_pct'):
            body+=f" Selected-season baseline: {100*p['profile']['three_pct']:.1f}%."
        systems=[r['motion_defense_system'] for r in entry['rows'] if r.get('motion_shooter') and 'motion_defense_system' in r]
        if systems:body+=' Coordinated motion coverage '+('was strong.' if sum(systems)/len(systems)>=.65 else 'was limited; movement reduced the direct matchup penalty.')
        result.append((f"{p['name']} vs {opponent} (lineup matchup)",body))
    centers=[]
    for side in (0,1):
        center=teams[side]['roster'][4]
        entry=records[side].get(_key(center['name']))
        if entry:centers.append((side,entry))
    if len(centers)==2:
        pieces=[]
        for side,entry in centers:
            p=entry['player']
            expected=p['profile']['reb']*avg(entry,'min')/max(1,p['profile'].get('min') or 36)
            line=f"{p['name']}: {avg(entry,'reb'):.1f} REB, {avg(entry,'blk'):.1f} BLK in {avg(entry,'min'):.1f} MIN (season rate at those minutes: {expected:.1f} REB)"
            two=[r['matchup_two_pct'] for r in entry['rows'] if 'matchup_two_pct' in r]
            if two:line+=f'; model 2PT shot quality: {100*sum(two)/len(two):.1f}%'
            pieces.append(line)
        misses=[sum(sum(r['fga']-r['fgm'] for r in g['boxes'][1-s]) for g in games)/n for s in (0,1)]
        body='; '.join(pieces)+f'. Opponent FG misses/game: {misses[0]:.1f} / {misses[1]:.1f}. Minutes and shared boards affect totals.'
        result.append(('Interior matchup & rebounding',body))
    all_entries=[e for group in records for e in group.values()]
    foul_entry=max(all_entries,key=lambda e:avg(e,'pf'))
    if avg(foul_entry,'pf')>=4:
        p=foul_entry['player'];outs=sum(r.get('fouled_out',r['pf']>=6) for r in foul_entry['rows'])
        body=f"{p['name']} averaged {avg(foul_entry,'pf'):.1f} fouls and {avg(foul_entry,'min'):.1f} minutes."
        if outs:body+=f' Fouled out in {outs} of {n} games.'
        result.append(('Foul pressure',body))
    else:
        e=max(all_entries,key=lambda e:avg(e,'pts'));p=e['player']
        result.append(('Offensive focal point',f"{p['name']} led this series at {avg(e,'pts'):.1f} PTS and {avg(e,'ast'):.1f} AST per game."))
    physical=[]
    for entry in all_entries:
        rows=[r for r in entry['rows'] if 'physical_matchup' in r and 'tactical_opportunity' in r]
        if not rows:continue
        bonus=sum(r['physical_matchup']['two_bonus'] for r in rows)/len(rows)
        if bonus>.008:
            height=sum(r['physical_matchup']['height_edge'] for r in rows)/len(rows)
            strength=sum(r['physical_matchup']['strength_edge'] for r in rows)/len(rows)
            reason='listed frame-strength advantage inside' if strength>.08 else 'higher listed shooting release'
            physical.append((bonus,f"{entry['player']['name']}: {reason}; {avg(entry,'fga'):.1f} FGA/game."))
    if physical:
        lines=[line for _,line in sorted(physical,reverse=True)[:2]]
        result.append(('Physical matchups & shot priorities',' '.join(lines)+' Attempts are allocated before makes; defense, help and shooting variance still apply. Size/strength effects are estimates.'))
    return result
