"""Contest actual missed shots using season OREB/DREB rates and minutes."""
import math
import matchups


def _weights(rng,players,box,field):
    out=[]
    for p,row in zip(players,box):
        fallback=matchups.per36(p,'reb',6)*(.25 if field=='oreb' else .75)
        rate=matchups.per36(p,field,fallback)
        out.append(max(0,rate)**1.12*row['min']/36*matchups.impact(p)*rng.uniform(.85,1.15))
    return out


def balanced(rng,count,weights):
    """Keep meaningful form variation without repeatedly redrawing each board."""
    if not sum(weights):weights=[1]*len(weights)
    expected=[count*w/sum(weights) for w in weights]
    result=[math.floor(x) for x in expected]
    fractions=[x-n for x,n in zip(expected,result)]
    for _ in range(count-sum(result)):
        i=rng.choices(range(len(weights)),weights=fractions)[0]
        result[i]+=1;fractions[i]=0
    return result


def resolve(rng,boxes,players):
    for side in (0,1):
        own,opponent=boxes[side],boxes[1-side]
        offensive=_weights(rng,players[side],own,'oreb')
        defensive=_weights(rng,players[1-side],opponent,'dreb')
        misses=sum(row['fga']-row['fgm'] for row in own)
        live=max(0,misses-rng.randint(0,min(3,misses)))
        fraction=sum(offensive)/max(.001,sum(offensive)+sum(defensive))
        fraction=matchups.clamp(fraction,.10,.40)
        oreb=sum(rng.random()<fraction for _ in range(live))
        for row,n in zip(own,balanced(rng,oreb,offensive)):row['oreb']=n
        for row,n in zip(opponent,balanced(rng,live-oreb,defensive)):row['dreb']=n
