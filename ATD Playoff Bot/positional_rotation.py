"""One starter/backup pair per roster position, for every minute of the game."""
from matchups import clamp,per36,rim_share

POSITIONS=('PG','SG','SF','PF','C')


def rotation(rng,players,planned,opponent_pressure,ot,minute_cap=37):
    duration=53 if ot else 48
    played=[0]*10;fouls=[0]*10;sit_until=[0]*10
    pressure=clamp(opponent_pressure/24,.65,1.65)
    # Bench order is backup PG, SG, SF, PF, C. Each pair covers a full game.
    targets=[min(minute_cap,planned[i]) for i in range(5)]
    targets += [duration-target for target in targets]
    for minute in range(duration):
        for pos in range(5):
            pair=(pos,pos+5)
            eligible=[i for i in pair if played[i]<minute_cap and fouls[i]<6]
            if not eligible:
                # Last available player exception, confined to this position.
                eligible=[i for i in pair if played[i]<minute_cap]
            if not eligible:
                raise ValueError('This position cannot be covered within the player minute limit.')
            def priority(i):
                return (fouls[i]<6,sit_until[i]<=minute,targets[i]*(minute+1)/duration-played[i])
            i=max(eligible,key=priority)
            played[i]+=1
            susceptibility=1.0 if pos in (3,4) else .55+rim_share(players[i])*.3
            chance=per36(players[i],'pf',2.8)/36*(1+(pressure-1)*susceptibility)
            if rng.random()<clamp(chance,0,.35):
                fouls[i]=min(6,fouls[i]+1)
                if fouls[i]>=5 and minute<40:sit_until[i]=min(42,minute+7)
                elif fouls[i]>=4 and minute<36:sit_until[i]=min(36,minute+6)
                elif fouls[i]>=3 and minute<24:sit_until[i]=min(24,minute+5)
                elif fouls[i]>=2 and minute<12:sit_until[i]=12
    return played,fouls
