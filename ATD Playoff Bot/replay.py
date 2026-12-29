"""Rebuild a watchable play-by-play from a saved game. Never changes a result.

The box score has no possession order, so the sequence here is an illustration:
one ordering, fixed by the game's seed, in which every made shot, attempt and
turnover belongs to its box-score player and every quarter ends on its saved
score. Assists, rebounds, steals and blocks are named only while that player
has some left in the box score.
"""
import hashlib
import random


def lineups(rng,box,duration,close=True):
    """Five players a minute, using exactly each player's saved minutes."""
    left=[r['min'] for r in box]
    if sum(left)!=5*duration or max(left)>duration:
        raise ValueError('This saved game has no complete set of minutes, so it cannot be shown.')
    if all(row.get('rotation_model')=='multi_position' for row in box):
        import multi_position_rotation
        return multi_position_rotation.reconstruct(box,duration)
    if all('position_minutes' in row for row in box):
        # New games explicitly fill all five positions. Reconstruct each pair,
        # rather than permitting two centres and no point guard on the court.
        finish=(5 if duration==48 else 8) if close else 0
        closers=[max((pos,pos+5),key=lambda i:left[i]) for pos in range(5)]
        if any(left[i]<finish or left[i]-finish>duration-finish for i in closers):finish=0
        for i in closers:left[i]-=finish
        result=[];current=set()
        for minute in range(duration-finish):
            remaining=duration-finish-minute
            active=[]
            for pos in range(5):
                pair=(pos,pos+5)
                if sum(left[i] for i in pair)!=remaining:
                    raise ValueError('Saved position minutes do not cover the full game.')
                choices=[i for i in pair if left[i]>0]
                def priority(i):
                    return (left[i]==remaining,left[i]/remaining+(.18 if i in current else 0)+(.6 if i<5 and minute<6 else 0)+rng.random()*.05)
                active.append(max(choices,key=priority))
            current=set(active)
            for i in active:left[i]-=1
            result.append(sorted(active))
        return result+[sorted(closers) for _ in range(finish)]
    # A close game finishes with the five who played most, as a coach would.
    finish=(5 if duration==48 else 8) if close else 0
    closers=sorted(sorted(range(10),key=lambda i:-left[i])[:5])
    if min(left[i] for i in closers)<2*finish or any(left[i]-(finish if i in closers else 0)>duration-finish for i in range(10)):finish=0
    for i in closers:left[i]-=finish
    result=[];current=set()
    for minute in range(duration-finish):
        remaining=duration-finish-minute
        def priority(i):
            return (left[i]==remaining,left[i]/remaining+(.18 if i in current else 0)
                    +(.6 if i<5 and minute<6 else 0)+rng.random()*.05)
        # Anyone needing every remaining minute must play; at most five can.
        current=set(sorted((i for i in range(10) if left[i]),key=priority,reverse=True)[:5])
        for i in current:left[i]-=1
        result.append(sorted(current))
    return result+[list(closers) for _ in range(finish)]


def match(slots,items,allowed,preference):
    """Assign each slot a distinct allowed item; unmatched slots are left out."""
    owner={}
    options=[sorted((j for j in range(len(items)) if allowed(s,items[j])),
                    key=lambda j:preference(s,items[j])) for s in slots]
    def place(i,seen):
        for j in options[i]:
            if j in seen:continue
            seen.add(j)
            if j not in owner or place(owner[j],seen):
                owner[j]=i
                return True
        return False
    for i in range(len(slots)):place(i,set())
    return {i:j for j,i in owner.items()}


def split_scoring(rng,totals,quarters):
    """Counts of (threes, twos, free throws) per quarter summing to its score."""
    def solve(k,left):
        if k==len(quarters)-1:return [left]
        q=quarters[k];share=q/max(1,sum(quarters[k:]));choices=[]
        for a in range(min(left[0],q//3)+1):
            for b in range(min(left[1],(q-3*a)//2)+1):
                c=q-3*a-2*b
                if c<=left[2]:
                    gap=sum(w*abs(x-y*share) for w,x,y in zip((3,2,1),(a,b,c),left))
                    choices.append((gap+rng.random()*6,(a,b,c)))
        for _,pick in sorted(choices):
            rest=solve(k+1,tuple(x-y for x,y in zip(left,pick)))
            if rest is not None:return [pick]+rest
        return None
    return solve(0,totals)


def is_miss(event):
    return event['kind']=='shot' and not event['made']


def is_make(event):
    return event['kind']=='shot' and event['made']


def team_events(rng,box,quarters,court,starts):
    """Shots, free throws and turnovers per quarter for one team."""
    n=len(quarters)
    counts=split_scoring(rng,(sum(r['tpm'] for r in box),sum(r['fgm']-r['tpm'] for r in box),
                              sum(r['ftm'] for r in box)),quarters)
    if counts is None:raise ValueError('This saved game cannot be rebuilt as a play-by-play.')
    played=[[sum(i in court[m] for m in range(starts[q],starts[q+1])) for q in range(n)] for i in range(10)]
    liking={}
    def preference(q,unit):
        # Free throws in the same pair share one order, so trips stay together.
        if unit not in liking:
            liking[unit]=[rng.random()**(1/max(.01,played[unit[0]][k])) for k in range(n)]
        return -liking[unit][q]
    def scatter(kind,units):
        slots=[q for q in range(n) for _ in range(counts[q][kind])]
        rng.shuffle(slots)
        chosen=match(slots,units,lambda q,u:played[u[0]][q]>0,preference)
        spare=[j for j in range(len(units)) if j not in chosen.values()]
        return [(q,units[chosen[i] if i in chosen else spare.pop()][0]) for i,q in enumerate(slots)]
    def sometime(i):
        return rng.choices(range(n),weights=played[i] if sum(played[i]) else None)[0]
    result=[[] for _ in quarters]
    for value,kind,units in ((3,0,[(i,'3',k) for i,r in enumerate(box) for k in range(r['tpm'])]),
                             (2,1,[(i,'2',k) for i,r in enumerate(box) for k in range(r['fgm']-r['tpm'])])):
        for q,i in scatter(kind,units):result[q].append(dict(kind='shot',player=i,value=value,made=True))
    free=scatter(2,[(i,'1',k//2) for i,r in enumerate(box) for k in range(r['ftm'])])
    for i,r in enumerate(box):
        for value,count in ((3,r['tpa']-r['tpm']),(2,r['fga']-r['tpa']-r['fgm']+r['tpm'])):
            for _ in range(count):result[sometime(i)].append(dict(kind='shot',player=i,value=value,made=False))
        for _ in range(r['tov']):result[sometime(i)].append(dict(kind='turnover',player=i))
        shots=[[True]*free.count((q,i)) for q in range(n)]
        for _ in range(r['fta']-r['ftm']):
            odd=[q for q in range(n) if len(shots[q])%2]
            shots[rng.choice(odd) if odd else sometime(i)].append(False)
        for q,row in enumerate(shots):
            rng.shuffle(row)
            while len(row)>1:result[q].append(dict(kind='free',player=i,shots=[row.pop(),row.pop()]))
            if row:
                # A lone free throw completes a three-point play when possible.
                finish=next((e for e in result[q] if is_make(e) and e['player']==i and 'bonus' not in e),None)
                if finish:finish['bonus']=row[0]
                else:result[q].append(dict(kind='free',player=i,shots=row))
    return result


def possessions(rng,counts,offensive):
    """Alternating trips as (side, step, steps); extra steps follow misses."""
    trips=max(1,min(*counts,round((sum(counts)-sum(offensive))/2)))
    sizes=[]
    for n in counts:
        row=[1 if n else 0]*trips
        for _ in range(n-trips):row[rng.randrange(trips)]+=1
        sizes.append(row)
    first=rng.randrange(2)
    return [(side,k,sizes[side][t]) for t in range(trips) for side in (first,1-first) for k in range(sizes[side][t])]


def build(game):
    rng=random.Random(hashlib.sha256(('replay:'+game['seed']).encode()).digest())
    boxes,quarters=game['boxes'],game['quarters']
    lengths=[12]*4+[5]*(len(quarters[0])-4)
    starts=[sum(lengths[:q]) for q in range(len(lengths)+1)]
    close=abs(game['scores'][0]-game['scores'][1])<18
    if 'rotation_lineups' in game:
        courts=game['rotation_lineups']
        if len(courts)!=2 or any(len(court)!=starts[-1] for court in courts):
            raise ValueError('Saved rotation lineups do not cover the full game.')
        for side,court in enumerate(courts):
            if any(len(on)!=5 or len(set(on))!=5 or any(i not in range(10) for i in on) for on in court):
                raise ValueError('A saved rotation has an invalid five-player lineup.')
            if [sum(i in on for on in court) for i in range(10)]!=[row['min'] for row in boxes[side]]:
                raise ValueError('Saved rotation minutes do not match the box score.')
    else:
        courts=[lineups(rng,box,starts[-1],close) for box in boxes]
    teams=[team_events(rng,boxes[s],quarters[s],courts[s],starts) for s in (0,1)]
    left=[[dict(r) for r in box] for box in boxes]
    # How many of each event are still to come, to spread credits over the game.
    ahead=[{f.__name__:sum(f(e) for row in team for e in row) for f in (is_make,is_miss)} for team in teams]
    for s in (0,1):ahead[s]['turnover']=sum(e['kind']=='turnover' for row in teams[s] for e in row)
    score=[0,0];points=[[0]*10,[0]*10];result=[]
    for q,length in enumerate(lengths):
        events=[teams[0][q],teams[1][q]]
        for row in events:rng.shuffle(row)
        order=possessions(rng,[len(row) for row in events],[sum(r['oreb'] for r in box)/len(lengths) for box in boxes])
        gaps=[rng.uniform(.6,1.4) if k==0 else rng.uniform(.2,.5) for _,k,_ in order]
        total=sum(gaps)+.4;clock=0;times=[]
        for gap in gaps:
            clock+=gap;times.append(length*60*clock/total)
        minutes=[min(starts[q+1]-1,starts[q]+int(t//60)) for t in times]
        def needs_miss(i):return order[i][1]<order[i][2]-1
        chosen=[None]*len(order)
        for side in (0,1):
            # Fill the spots before an offensive rebound with misses first.
            # Visit spots in random order so makes and misses do not bunch up.
            slots=[i for i,row in enumerate(order) if row[0]==side]
            rng.shuffle(slots);slots.sort(key=lambda i:not needs_miss(i))
            found=match(slots,events[side],lambda i,e:e['player'] in courts[side][minutes[i]],
                        lambda i,e:needs_miss(i) and not is_miss(e))
            spare=[j for j in range(len(events[side])) if j not in found.values()]
            for n,i in enumerate(slots):chosen[i]=events[side][found[n] if n in found else spare.pop()]
            # Matching may have displaced a miss; trade it back where both fit.
            def fits(i,e):return e['player'] in courts[side][minutes[i]]
            for i in slots:
                if not needs_miss(i) or is_miss(chosen[i]):continue
                other=next((j for j in slots if not needs_miss(j) and is_miss(chosen[j])
                            and fits(i,chosen[j]) and fits(j,chosen[i])),None)
                if other is not None:chosen[i],chosen[other]=chosen[other],chosen[i]
        for i,(side,_,_) in enumerate(order):
            e=dict(chosen[i]);on=[list(courts[s][minutes[i]]) for s in (0,1)]
            if e['player'] not in on[side]:
                if 'rotation_lineups' in game:
                    # A brief illustrated substitution must preserve positions,
                    # even when matching scoring events to minute windows fails.
                    positions=('PG','SG','SF','PF','C')
                    slots=[pos for pos,p in enumerate(positions) if boxes[side][e['player']]['position_minutes'].get(p,0)>0]
                    if not slots:raise ValueError('A scoring event has no eligible rotation position.')
                    on[side][rng.choice(slots)]=e['player']
                else:
                    on[side][rng.randrange(5)]=e['player']  # legacy quick substitution
            def credit(team,stat,chance=1,exclude=None):
                options=[p for p in on[team] if p!=exclude and left[team][p][stat]>0]
                if not options or rng.random()>chance:return None
                p=rng.choices(options,weights=[left[team][x][stat] for x in options])[0]
                left[team][p][stat]-=1
                return p
            def rate(team,stat,kind):return 1.15*sum(r[stat] for r in left[team])/max(1,ahead[side][kind])
            e.update(quarter=q,left=max(0,length*60-times[i]),side=side,on=on,points=0,motion=rng.random())
            if is_make(e):
                e['points']=e['value']+bool(e.get('bonus'))
                e['assist']=credit(side,'ast',rate(side,'ast','is_make'),e['player'])
                ahead[side]['is_make']-=1
            elif is_miss(e):
                e['block']=credit(1-side,'blk',rate(1-side,'blk','is_miss')*(1.4 if e['value']==2 else .3))
                e['kept']=i+1<len(order) and order[i+1][0]==side
                e['rebound']=credit(side if e['kept'] else 1-side,'oreb' if e['kept'] else 'dreb')
                ahead[side]['is_miss']-=1
            elif e['kind']=='turnover':
                e['steal']=credit(1-side,'stl',rate(1-side,'stl','turnover'))
                ahead[side]['turnover']-=1
            else:e['points']=sum(e['shots'])
            score[side]+=e['points'];points[side][e['player']]+=e['points']
            e.update(score=score.copy(),totals=[row.copy() for row in points])
            result.append(e)
        if score!=[sum(quarters[s][:q+1]) for s in (0,1)]:
            raise ValueError('The play-by-play did not match the saved score, so it was not shown.')
    return result


def short(name):
    if name.casefold()=='yao ming':return 'Yao'  # family name comes first
    parts=name.split()
    if len(parts)>2 and parts[-1].casefold().strip('.') in ('jr','sr','ii','iii','iv'):return ' '.join(parts[-2:])
    return ' '.join(parts[1:]) if len(parts)>1 else name


def describe(event,boxes):
    side=event['side']
    def who(team,i):return short(boxes[team][i]['name'])
    p=who(side,event['player'])
    if event['kind']=='turnover':
        return f"{who(1-side,event['steal'])} steals it from {p}" if event['steal'] is not None else f'{p} turns it over'
    if event['kind']=='free':
        n=len(event['shots'])
        return f"{p} hits {sum(event['shots'])} of {n} free throw{'s' if n>1 else ''}"
    shot='three' if event['value']==3 else 'two'
    if event['made']:
        line=f'{p} scores a {shot}'
        if event['assist'] is not None:line+=f", assist {who(side,event['assist'])}"
        if 'bonus' in event:line+=' + foul shot' if event['bonus'] else ' + foul, misses the free throw'
        return line
    line=f"{who(1-side,event['block'])} blocks {p}" if event['block'] is not None else f'{p} misses a {shot}'
    if event['rebound'] is not None:
        line+=f", {'offensive ' if event['kept'] else ''}rebound {who(side if event['kept'] else 1-side,event['rebound'])}"
    return line
