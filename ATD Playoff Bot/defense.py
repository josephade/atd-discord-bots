"""Engine 1.9: direct duels, role-scaled turnovers and individual stocks.

These coefficients are bounded modelling assumptions, not measured historical
head-to-head effects. Voting probabilities remain independent of these inputs.
"""
import math
import matchups
import modern
import spacing
import tendencies


def post_quality(player):
    p=player['profile']
    if 'post_defense' in p:return matchups.clamp(p['post_defense'],0,1.2)
    if player['position'] not in ('PF','C'):return .1
    blocks=matchups.clamp(matchups.per36(player,'blk',.5)/3,0,1.2)
    boards=matchups.clamp(matchups.per36(player,'dreb',5)/10,0,1.2)
    honor=1 if p.get('defensive_honor')==1 else .7 if p.get('defensive_honor')==2 else 0
    return matchups.clamp(.45*blocks+.35*honor+.20*boards,0,1.2)


def duels(players,defenders,minutes,motion_system):
    results=[]
    for i,player in enumerate(players):
        slot={'PG':0,'SG':1,'SF':2,'PF':3,'C':4}[player['position']]
        outside=sum(spacing.outside_quality(defenders[j])*minutes[j]/48 for j in (slot,slot+5))
        post=sum(post_quality(defenders[j])*minutes[j]/48 for j in (slot,slot+5)) if slot>=3 else 0
        if player['profile'].get('motion_shooter'):
            outside*=.20+.80*min(1,motion_system[i])
        rim=matchups.rim_share(player)
        volume,_=tendencies.shooting(player)
        post_exposure=matchups.clamp(rim+.25*(1-min(1,volume/6)),0,1) if slot>=3 else rim*.3
        results.append(dict(outside=matchups.clamp(outside,0,1.2),post=matchups.clamp(post,0,1.2),
                            post_exposure=post_exposure))
    return results


def post_moves(players,defenders,minutes,current):
    """Elite footwork beats size and timing; quick-footed bigs recover.

    Only the individual post duel softens. Weak-side rim protection is a
    separate input and still applies in full, whoever is scoring.
    """
    result=[]
    for player,duel in zip(players,current):
        skill=tendencies.post_skill(player)
        slot={'PG':0,'SG':1,'SF':2,'PF':3,'C':4}[player['position']]
        if skill and slot>=3:
            covered=sum(minutes[j] for j in (slot,slot+5))
            mobility=sum(matchups.clamp(spacing.outside_quality(defenders[j]),0,1)*minutes[j]
                         for j in (slot,slot+5))/max(1,covered)
            duel=dict(duel,post=duel['post']*(1-.80*skill*(1-mobility)))
        result.append(duel)
    return result


def pace_adjustment(series):
    # A conditional score effect, not a change to the odds or winning margin.
    # Ordinary defenses have no effect; two elite units can slow both scores.
    strength=0
    for key in ('high','low'):
        roster=series[key]['roster']
        rating=sum((spacing.outside_quality(p) if i<3 else post_quality(p)) for i,p in enumerate(roster[:5]))/5
        strength+=max(0,rating-.4)
    return min(10,round(8*strength))


def turnovers(rng,players,box,assists,duels):
    values=[];means=[]
    for i,(p,row) in enumerate(zip(players,box)):
        profile=p['profile']
        # A rate per approximate offensive event, not the sum of ten players'
        # old ball-dominant roles. Realized shot/pass activity shares the load.
        source_events=matchups.per36(p,'fga',14)+.44*matchups.per36(p,'fta',4)+.75*matchups.per36(p,'ast',3)
        risk=matchups.per36(p,'tov',2)/max(1,source_events)
        activity=row['fga']+.44*row['fta']+.75*assists[i]
        pressure=duels[i]['outside']*modern.handling_exposure(p)
        pressure=max(pressure,.7*duels[i]['post']*duels[i]['post_exposure'])
        mean=risk*activity*(1+.30*min(1.2,pressure))
        mean=min(8,mean)
        cap=math.ceil(mean+1.5*math.sqrt(mean)) if mean else 0
        values.append(min(cap,spacing._poisson(rng,mean)));means.append(mean)
    return values,means


def stocks(rng,players,box,opponents,other):
    misses=sum(r['fga']-r['fgm'] for r in other)
    fga=sum(r['fga'] for r in other)
    rim=matchups.rim_pressure(opponents,[r['min'] for r in other])
    opportunities=matchups.clamp(fga/90,.65,1.30)*matchups.clamp(.75+.25*rim/25,.65,1.2)
    blocks=[];steals=[]
    for p,row in zip(players,box):
        mean=matchups.per36(p,'blk',.5)*row['min']/36*opportunities
        row.update(expected_blocks=round(mean,4),block_rate_estimated='blk' not in p['profile'])
        blocks.append(spacing._poisson(rng,mean))
        steals.append(spacing._poisson(rng,matchups.per36(p,'stl',1)*row['min']/36))
    # Every block is an opponent missed shot, every steal an opponent turnover.
    for values,limit in ((blocks,misses),(steals,sum(r['tov'] for r in other))):
        while sum(values)>limit:
            eligible=[i for i,n in enumerate(values) if n]
            j=rng.choices(eligible,weights=[values[i] for i in eligible])[0];values[j]-=1
    return steals,blocks
