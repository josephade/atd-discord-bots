"""Position-constrained minute allocation, using verified eligibility and ADP.

Minutes are assigned to positions first, then scheduled without double-booking.
Only future minutes are replanned when someone fouls out. Old engines are frozen.
"""
import json
import math
from collections import deque
from functools import lru_cache
from pathlib import Path

import historical
from matchups import clamp,per36,rim_share

POSITIONS=('PG','SG','SF','PF','C')


@lru_cache(maxsize=1)
def catalog():
    return json.loads(Path(__file__).with_name('position_snapshot.json').read_text(encoding='utf-8'))['players']


def eligibility(player,index):
    # The GM's assigned sheet slot is authoritative as well as the verified
    # secondary positions. Unknown players are confined to their assigned slot.
    known=player.get('eligible_positions',catalog().get(historical.normalized(player['name']),[]))
    return sorted(set(known)|{POSITIONS[index%5]},key=POSITIONS.index)


def attach(players):
    for i,player in enumerate(players):
        # Refresh the catalog on a fresh sheet read; save the exact eligibility
        # on the roster snapshot so later catalog changes cannot alter a replay.
        known=catalog().get(historical.normalized(player['name']),[])
        player['eligible_positions']=sorted(set(known)|{POSITIONS[i%5]},key=POSITIONS.index)
    return players


def bench_quality(players):
    ranks=[]
    for p in players[5:]:
        value=p['profile'].get('adp')
        ranks.append(float(value) if isinstance(value,(int,float)) and math.isfinite(value) and value>0 else None)
    known=[r for r in ranks if r is not None]
    if not known or max(known)==min(known):return [.5]*5
    lo,hi=min(known),max(known)
    return [(hi-r)/(hi-lo) if r is not None else .5 for r in ranks]


DEEP_RESERVE_ADP=300


def deep_reserve(player):
    value=player['profile'].get('adp')
    return isinstance(value,(int,float)) and math.isfinite(value) and value>=DEEP_RESERVE_ADP


def adjacent(positions):
    """Positions one step from an eligible spot (PG-SG-SF-PF-C), not already eligible."""
    mine={POSITIONS.index(x) for x in positions}
    return sorted({n for x in mine for n in (x-1,x+1) if 0<=n<5}-mine)


def bench_order(players):
    """Engine 3.0: 6th to 10th man by ADP; unknown ADP after known, sheet order breaks ties."""
    def key(i):
        value=players[i]['profile'].get('adp')
        known=isinstance(value,(int,float)) and math.isfinite(value) and value>0
        return (0,value,i) if known else (1,0,i)
    order=sorted(range(5,10),key=key)
    return {i:rank for rank,i in enumerate(order)}


def allocation(players,allowed,played,remaining,caps,excluded,bench_targets=None,pecking=False):
    """Small min-cost flow: player capacities -> five position minute budgets."""
    graph=[[] for _ in range(17)];source=15;sink=16;edges={}
    def edge(a,b,capacity,cost):
        forward=[b,len(graph[b]),capacity,cost]
        backward=[a,len(graph[a]),0,-cost]
        graph[a].append(forward);graph[b].append(backward)
        return forward
    quality=bench_quality(players)
    ranks=bench_order(players) if bench_targets else None
    if pecking and pecking>=3:
        # 3.3: every sub under ADP 300 is graded by rank among the non-deep
        # bench; 300+ reserves rank after them and play only when needed.
        eligible=[i for i in sorted(ranks,key=ranks.get) if not deep_reserve(players[i])]
        ranks={i:r for r,i in enumerate(eligible)}
    overtime_allowance=5 if remaining+sum(played)//5>48 else 0
    for i in range(10):
        cap=0 if i in excluded else min(remaining,max(0,caps[i]-played[i]))
        for extra in range(1,cap+1):
            total=played[i]+extra
            if i<5:
                # Overtime adds five playable minutes to each starter's target.
                baseline=(35 if bench_targets else 34)+overtime_allowance
                # 3.0: a starter's last capped minute outranks the 9th/10th man.
                if pecking and pecking>=4:
                    # 3.4: a starter's target follows his draft round; past it he
                    # plays only after the bench targets, before any 300+ reserve.
                    target=min(40,starter_target(players[i])+overtime_allowance)
                    cost=-5000 if total<=target else 2000+200*(total-target)
                else:cost=-5000 if total<=baseline else ((-3600 if pecking else -100) if total<=baseline+1 else 100*(total-baseline-1))
            elif bench_targets and pecking and pecking>=3:
                if deep_reserve(players[i]):
                    # 3.3: a 300+ ADP backup still plays his own position before
                    # anyone is moved out of position (adjacent cover costs 15000).
                    cost=8000+10*total
                else:
                    # Every eligible sub's first 8 minutes (or his whole target)
                    # come before a higher-ranked sub's later minutes.
                    rank=ranks[i];target=bench_targets[rank];floor=min(target,8)
                    cost=-4500-10*(5-rank) if total<=floor else -4000-10*(5-rank) if total<=target else 150*(total-target)+20*rank
            elif bench_targets and pecking:
                # 3.1 pecking order: a position's backup minutes go to the
                # highest-ranked eligible sub (up to his cap) before anyone
                # deeper plays; 9th/10th men cover only what nobody above can.
                rank=ranks[i];cap=bench_targets[rank]
                cost=-4000+150*rank if total<=cap else 300*(total-cap)+150*rank
                if deep_reserve(players[i]):
                    # ADP 300+: plays only when no one else can legally cover.
                    cost=20000+100*total
            elif bench_targets:
                # 3.0: each bench rank has a minute target; position need can
                # push a player past it, preferring the higher-ranked man.
                rank=ranks[i];target=bench_targets[rank]
                cost=-4000-10*(5-rank) if total<=target else 150*(total-target)+20*rank
            else:
                cost=-5000 if total<=13 else (int(100-400*quality[i-5]) if total<=14 else 1000+100*total)
            edge(source,i,1,cost)
        for position in allowed[i]:
            pos=POSITIONS.index(position)
            if bench_targets and i>=5:
                # A sub prefers his most natural (first-listed) spot, so an
                # eligible starter slides over: Walton sits -> AD to C, sub at PF.
                slide=0 if position==allowed[i][0] else 2
            else:
                slide=0 if pos==i%5 else 1
            edges[i,pos]=edge(i,10+pos,remaining,slide)
        if pecking and i>=5 and not deep_reserve(players[i]):
            # Rather than play a 300+ ADP reserve (or bring back a fouled-out
            # player), a sub may cover one position over. 3.2 prices this above
            # any eligible sub's overtime minutes, so it is a true last resort.
            for pos in adjacent(allowed[i]):
                edges[i,pos]=edge(i,10+pos,remaining,15000 if pecking>=2 else 3000)
    for pos in range(5):edge(10+pos,sink,remaining,0)
    flow=0
    while flow<5*remaining:
        distance=[float('inf')]*17;distance[source]=0;previous=[None]*17
        queue=deque([source]);queued={source}
        while queue:
            a=queue.popleft();queued.discard(a)
            for j,e in enumerate(graph[a]):
                b,_,capacity,cost=e
                if capacity and distance[b]>distance[a]+cost:
                    distance[b]=distance[a]+cost;previous[b]=(a,j)
                    if b not in queued:queue.append(b);queued.add(b)
        if previous[sink] is None:return None
        b=sink;amount=5*remaining-flow
        while b!=source:
            a,j=previous[b];amount=min(amount,graph[a][j][2]);b=a
        b=sink
        while b!=source:
            a,j=previous[b];e=graph[a][j];e[2]-=amount;graph[b][e[1]][2]+=amount;b=a
        flow+=amount
    return [[graph[e[0]][e[1]][2] if (e:=edges.get((i,pos))) else 0 for pos in range(5)] for i in range(10)]


def choose(allocation,remaining,played,sit_until,minute,previous):
    """A matching must include every player needing all remaining minutes."""
    # Reserve the closing five minutes for the starters when the planned
    # position counts permit it. Foul-out replans naturally remove this reserve.
    if remaining>5 and all(allocation[i][i]>=5 for i in range(5)):
        candidate=[row.copy() for row in allocation]
        for i in range(5):candidate[i][i]-=5
        if all(sum(row)<=remaining-5 for row in candidate):
            allocation=candidate;remaining-=5
    mandatory=sum(1<<i for i in range(10) if sum(allocation[i])==remaining)
    @lru_cache(maxsize=None)
    def match(pos,mask):
        if pos==5:return (0,()) if mask&mandatory==mandatory else (-float('inf'),())
        best=(-float('inf'),())
        for i in range(10):
            if mask>>i&1 or allocation[i][pos]<=0:continue
            score,tail=match(pos+1,mask|1<<i)
            priority=sum(allocation[i])/remaining+(.18 if i in previous else 0)+(.6 if i<5 and (minute<6 or remaining<=5) else 0)-(12 if sit_until[i]>minute else 0)
            candidate=(score+priority,(i,)+tail)
            if candidate[0]>best[0]:best=candidate
        return best
    score,active=match(0,0)
    if not math.isfinite(score):raise ValueError('The remaining position minutes cannot form a five-player lineup.')
    return list(active)


def reconstruct(box,duration):
    counts=[[row['position_minutes'].get(p,0) for p in POSITIONS] for row in box]
    if any(sum(row)!=box[i]['min'] for i,row in enumerate(counts)) or any(sum(row[pos] for row in counts)!=duration for pos in range(5)):
        raise ValueError('Saved position minutes do not cover the full game.')
    result=[];played=[0]*10;previous=[]
    for minute in range(duration):
        active=choose(counts,duration-minute,played,[0]*10,minute,previous)
        for pos,i in enumerate(active):counts[i][pos]-=1;played[i]+=1
        result.append(active);previous=active
    return result


def starter_target(player):
    """Engine 3.4: regulation minutes by draft round (30 teams): R1-3 36, R4-5 34, R6+ 32."""
    value=player['profile'].get('adp')
    known=isinstance(value,(int,float)) and math.isfinite(value) and value>0
    return 36 if known and value<=90 else 34 if known and value<=150 else 32


def is_star(player,star_adp):
    value=player['profile'].get('adp')
    return bool(star_adp) and isinstance(value,(int,float)) and math.isfinite(value) and 0<value<=star_adp


def rotation(rng,players,planned,opponent_pressure,ot,minute_cap=37,hard_cap=False,ot_star_cap=None,star_adp=None,bench_targets=None,pecking=False):
    """hard_cap (engine 2.8+): starters never pass their cap; the bench absorbs OT and foul-outs.
    ot_star_cap (engine 2.9+): in OT, starters with ADP <= star_adp may play up to ot_star_cap."""
    starter_caps=[ot_star_cap if ot and ot_star_cap and is_star(p,star_adp) else minute_cap for p in players[:5]]
    if pecking and pecking>=4 and ot and ot_star_cap:
        # 3.4: in overtime every starter may play up to ot_star_cap.
        starter_caps=[ot_star_cap]*5
    duration=53 if ot else 48
    played=[0]*10;fouls=[0]*10;sit_until=[0]*10
    allowed=[eligibility(p,i) for i,p in enumerate(players)]
    counts=[[0]*5 for _ in players];schedule=[];exceptions=[];plan=None;previous=[]
    pressure=clamp(opponent_pressure/24,.65,1.65)
    excluded=set()
    for minute in range(duration):
        remaining=duration-minute
        if plan is None:
            # The normal limit is 14 per reserve, including multi-position time.
            overtime_allowance=0 if hard_cap else 5 if ot else 0
            bench_cap=max(bench_targets)+(4 if pecking in (1,2) else 8) if bench_targets else 14
            caps=(starter_caps if hard_cap else [minute_cap+overtime_allowance]*5)+[bench_cap]*5
            plan=allocation(players,allowed,played,remaining,caps,excluded,bench_targets,pecking)
            extra=0
            while plan is None and extra<duration:
                extra+=1
                caps=(starter_caps if hard_cap else [min(duration,minute_cap+overtime_allowance+extra)]*5)+[bench_cap+extra]*5
                plan=allocation(players,allowed,played,remaining,caps,excluded,bench_targets,pecking)
            if plan is None and hard_cap:
                # Fouled-out cover at the hard cap before any starter goes past it.
                plan=allocation(players,allowed,played,remaining,caps,set(),bench_targets,pecking)
                if plan is not None:exceptions.append({'minute':minute,'reason':'no eligible unfouled position cover'})
                over=0
                while plan is None and over<duration:
                    over+=1;caps=[min(duration,c+over) for c in starter_caps]+[duration]*5
                    plan=allocation(players,allowed,played,remaining,caps,set(),bench_targets,pecking)
                if over:exceptions.append({'minute':minute,'reason':'starter cap breached: no legal lineup otherwise','starter_cap':max(caps[:5])})
            if plan is None:
                # Preserve five legal positions when all eligible substitutes
                # at a position have fouled out: record the emergency explicitly.
                plan=allocation(players,allowed,played,remaining,caps,set(),bench_targets,pecking)
                exceptions.append({'minute':minute,'reason':'no eligible unfouled position cover'})
            if plan is None:raise ValueError('The roster cannot fill all five positions within the starter minute limit.')
            if extra:exceptions.append({'minute':minute,'reason':'overtime or foul-out coverage','bench_cap':bench_cap+extra,'starter_cap':max(starter_caps) if hard_cap else min(duration,minute_cap+overtime_allowance+extra)})
        active=choose(plan,remaining,played,sit_until,minute,previous)
        changed=False
        for pos,i in enumerate(active):
            plan[i][pos]-=1;played[i]+=1;counts[i][pos]+=1
            susceptibility=1.0 if pos>=3 else .55+rim_share(players[i])*.3
            chance=per36(players[i],'pf',2.8)/36*(1+(pressure-1)*susceptibility)
            if rng.random()<clamp(chance,0,.35):
                fouls[i]=min(6,fouls[i]+1)
                if fouls[i]==6 and i not in excluded:excluded.add(i);changed=True
                if fouls[i]>=5 and minute<40:sit_until[i]=min(42,minute+7)
                elif fouls[i]>=4 and minute<36:sit_until[i]=min(36,minute+6)
                elif fouls[i]>=3 and minute<24:sit_until[i]=min(24,minute+5)
                elif fouls[i]>=2 and minute<12:sit_until[i]=12
        schedule.append(active);previous=active
        if changed:plan=None
    if pecking:
        for i in range(5,10):
            for pos,position in enumerate(POSITIONS):
                if counts[i][pos] and position not in allowed[i]:
                    exceptions.append({'reason':'adjacent-position cover: no eligible player left' if pecking>=3 else 'adjacent-position cover instead of a 300+ ADP reserve','player':players[i]['name'],'position':position,'minutes':counts[i][pos]})
    return played,fouls,schedule,[{p:counts[i][pos] for pos,p in enumerate(POSITIONS) if counts[i][pos]} for i in range(10)],exceptions
