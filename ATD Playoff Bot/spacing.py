"""Outside coverage, stretch spacing and season-bounded playmaking (engine 1.7).

Coverage coefficients and scouting values are model estimates, not measured
head-to-head percentages. No opponent can guarantee a shooter's game result.
"""
import math
import historical
import matchups
import modern

_SCOUTING = {
    'bamadebayo': (2019, 2025, .90, 'https://www.nba.com/heat/everything-everywhere-bam-adebayo-defensive-player-year'),
    'draymondgreen': (2014, 2024, .95, 'https://www.nba.com/warriors/news/draymond-greens-versatility-illuminates-all-star-case-as-heart-and-soul-of-warriors-20250109'),
}


def attach(players):
    for player in players:
        profile = player['profile']
        if 'switch_defense' in profile or 'perimeter_defense' in profile:
            continue
        record = _SCOUTING.get(historical.normalized(player['name']))
        try:
            year = int(historical.season(player['year'])[:4])
        except ValueError:
            continue
        if record and record[0] <= year <= record[1]:
            profile.update(switch_defense=record[2], switch_defense_source=record[3],
                           switch_defense_estimated=True)
    return players


def outside_quality(player):
    p = player['profile']
    if 'switch_defense' in p or 'perimeter_defense' in p:
        return matchups.clamp(p.get('switch_defense',p.get('perimeter_defense')),0,1.2)
    if player['position'] not in ('PF','C'):
        return modern.defensive_quality(player)
    # Interior honors/blocks do not imply guard-like lateral coverage. Use a
    # conservative mobility proxy; explicit scouting overrides take precedence.
    steals = max(0,matchups.per36(player,'stl',.8)-.5)
    honor = .05 if player['position']=='C' else .15
    base = .05 if player['position']=='C' else .10
    return matchups.clamp(base+.5*steals+(honor if p.get('defensive_honor') else 0),.05,.85)


def coverage(player, defenders, minutes):
    primary = {'PG':0,'SG':1,'SF':2,'PF':3,'C':4}[player['position']]
    # A reserve inherits its slot's defensive assignment. Limited minutes
    # reduce both primary coverage and help; names alone cannot supply 48 mins.
    indices = (primary,primary+5)
    direct = sum(outside_quality(defenders[j])*matchups.impact(defenders[j])*minutes[j]/48 for j in indices)
    helpers = sum(outside_quality(defenders[j])*minutes[j]/48 for j in (0,1,2)
                  if j != primary)/max(1,3-(primary<3))
    resistance = matchups.clamp(.75*direct+.25*helpers,0,1.2)
    three_delta = -.055*resistance
    volume,pct = modern.shooting(player)
    if primary in (3,4) and volume >= 3 and pct >= .30:
        # A stretch big can exploit slow closeouts; a mobile big/help unit can
        # still contest. These are bounded expectation changes, not guarantees.
        covered = min(1,sum(minutes[j] for j in indices)/48)
        three_delta = matchups.clamp(.07*(.55*covered-direct)-.015*helpers,-.065,.035)
    return resistance,three_delta


def stretched_interior(defenders, minutes, attackers, attacking_minutes, shooting=None):
    base = matchups.interior_defense(defenders,minutes)
    draw = 0
    for i in (3,4):
        stretch_minutes = 0
        for j in (i,i+5):
            attempts,pct = (shooting or modern.shooting)(attackers[j])
            if attempts >= 3 and pct >= .30:
                stretch_minutes += attacking_minutes[j]*min(1,attempts/5)
        # Only the actual on-court overlap can draw a rim protector away.
        overlap = min(minutes[i]+minutes[i+5],stretch_minutes)/48
        draw += .25*overlap
    return base*(1-matchups.clamp(draw,0,.45))


def _poisson(rng,mean):
    limit=math.exp(-max(0,min(30,mean)));product=1.;count=0
    while product>limit:
        product*=rng.random();count+=1
    return max(0,count-1)


def shooting_plan(rng,players,minutes,usage,score,adjustments,shooting=None,volume_multipliers=None):
    """Draw perimeter makes before dividing the remaining scoring budget.

    Successful threes must not be erased because an unrelated point draw was
    too small. Subtract expected three-point scoring from remaining weights so
    shooters do not also receive a second full scoring allocation.
    """
    expected_points=[score*w/max(.001,sum(usage)) for w in usage]
    attempts=[];pcts=[];expected_three=[]
    for i,p in enumerate(players):
        volume,pct=(shooting or modern.shooting)(p)
        if volume_multipliers is not None:
            volume*=volume_multipliers[i]
        pct=matchups.clamp(pct+adjustments[i],.10,.50)
        mean=volume*minutes[i]/36
        # Bound unrealistic custom profiles that request more shooting than
        # the player's whole scoring role can support.
        mean=min(mean,.75*expected_points[i]/(3*pct))
        attempts.append(_poisson(rng,mean));pcts.append(pct)
        expected_three.append(3*mean*pct)
    makes=[sum(rng.random()<pct for _ in range(n)) for n,pct in zip(attempts,pcts)]
    # The final score is commissioned upstream. An extreme random draw must
    # still fit it; randomly remove surplus makes without adding any points.
    while 3*sum(makes)>score:
        eligible=[i for i,n in enumerate(makes) if n]
        makes[rng.choices(eligible,weights=[makes[i] for i in eligible])[0]]-=1
    residual=[max(0,points-three) for points,three in zip(expected_points,expected_three)]
    return list(zip(makes,attempts,pcts)),residual


def assists(rng,players,box,perimeter):
    """Use season expectations, bounded tails and actual teammate field goals.

    Unclaimed field goals stay unassisted. Do not force a random team total
    onto supporting passers just because somebody must receive those assists.
    """
    made=[row['fgm'] for row in box]
    expected_made=[matchups.per36(p,'fgm',7)*row['min']/36 for p,row in zip(players,box)]
    events=[]
    for i,(p,row) in enumerate(zip(players,box)):
        mean=matchups.per36(p,'ast',3)*row['min']/36*matchups.impact(p)
        teammate_conversion=(sum(made)-made[i])/max(1,sum(expected_made)-expected_made[i])
        mean*=matchups.clamp(teammate_conversion,.8,1.15)
        mean*=1-.15*perimeter[i]
        # Keep low-creation players' tails narrow without imposing a low ceiling
        # on genuine high-assist creators. Selected season and minutes matter.
        ceiling=math.ceil(mean+1.25*math.sqrt(mean)) if mean>0 else 0
        events.extend([i]*min(ceiling,_poisson(rng,mean)))
    rng.shuffle(events)
    result=[0]*len(players)
    for creator in events:
        targets=[j for j,n in enumerate(made) if j!=creator and n>0]
        if not targets:
            continue
        scorer=rng.choices(targets,weights=[made[j] for j in targets])[0]
        result[creator]+=1;made[scorer]-=1
    return result
