"""Allocate attempts before outcomes, then condition on game score.

2.1 couples free throws to current shot activity and concentrates usage modestly.
The original 2.0 path remains frozen for seeded replays.

Voting still selects the winner. The score constraint conditions shot makes,
never adds attempts to an individual because they missed. Physical/tactical
effects are bounded modelling assumptions, not measured head-to-head effects.
"""
import math
import matchups
import tendencies
import spacing
import defense


def distribute(rng,total,weights):
    result=[0]*len(weights)
    if total<=0:return result
    if sum(weights)<=0:raise ValueError('No eligible shooter.')
    # Low-variance allocation preserves player tendencies without inventing
    # exact shot counts. Fractional opportunities remain possible.
    raw=[total*w/sum(weights) for w in weights]
    result=[int(x) for x in raw]
    for _ in range(total-sum(result)):
        j=rng.choices(range(len(weights)),weights=[x-int(x) for x in raw])[0]
        result[j]+=1;raw[j]=int(raw[j])
    return result


def conditioned_makes(rng,events,score):
    """Independent shot priors conditioned on their points summing to score."""
    n=len(events);tables=[None]*(n+1)
    tables[n]=[1.0]+[0.0]*score
    for i in range(n-1,-1,-1):
        _,value,p=events[i];tail=tables[i+1]
        row=[(1-p)*x for x in tail]
        for s in range(value,score+1):row[s]+=p*tail[s-value]
        tables[i]=row
    if not tables[0][score]>0:raise ValueError('Shot budget cannot produce the game score.')
    made=[];remaining=score
    for i,(player,value,p) in enumerate(events):
        chance=p*tables[i+1][remaining-value]/tables[i][remaining] if remaining>=value else 0
        hit=rng.random()<chance
        made.append(hit)
        if hit:remaining-=value
    assert remaining==0
    return made


def scoring_load(player):
    """Season scoring possessions per 36 (FGA + .44 FTA) and true shooting."""
    fga=max(1,matchups.per36(player,'fga',14));fta=matchups.per36(player,'fta',4)
    load=fga+.44*fta
    return load,matchups.per36(player,'pts',0)/(2*load),fga/load


def skill_touches(player,starter):
    """Neutral FGA rate for engine 2.4, before minutes, defense and form.

    Drawn fouls are scoring possessions too, and teammates feed the efficient
    option. The superlinear load term replaces role tiers, so two similar
    scorers get similar touches instead of falling on either side of a step.
    """
    load,ts,fga_share=scoring_load(player)
    quality=matchups.clamp((ts/.55)**1.5,.75,1.25)
    # A per-36 rate earned over 41 minutes a night understates a star whose
    # minutes are capped at 37 here. Reserves' rates get no such credit.
    stamina=matchups.clamp((player['profile'].get('min') or 36)/36,1,1.2)**.60 if starter else .75
    return load*(load/17)**.75*quality*fga_share*matchups.impact(player)**2*stamina


SCORING_MINUTES=[35]*5+[13]*5
STAR_CONCENTRATION=1.4
SCORING_ENV_EXP=.4
BENCH_SHARE=.7
# Engine 3.5: tighter, minutes-true scoring (see make_box balanced>=3).
# Starter/bench floors are fractions of the player's own per-minute season
# scoring; stars lead via concentration; defense costs about 5-10%.
FLOORS_35=(.90,.45)
CEILING_35=1.03
PERSONAL_CAP_35=1.03
BENCH_SHARE_35=.7
DEFENSE_35=.4
CONCENTRATION_35=1.8


def projected_points(roster):
    """Season scoring at sim minutes; an ordinary NBA team projects about 112."""
    return sum(matchups.per36(p,'pts',15)*m/36 for p,m in zip(roster,SCORING_MINUTES))


def scoring_environment(series):
    """Engine 3.0: deeper offenses play in higher-scoring games (dampened)."""
    return sum(108*(projected_points(series[k]['roster'])/112)**SCORING_ENV_EXP for k in ('high','low'))/2


# Loaded offenses score more than the opponent (about 130-135 at the top).
SCORE_TALENT_35=1.0
TEAM_ENV_EXP_35=.9
# Engine 3.6: share of the firepower gap that lifts both teams' scoring.
LEVEL_LIFT_36=.6


def team_environment(roster):
    """Engine 3.5: one team's talent-based scoring level."""
    return 108*(projected_points(roster)/112)**TEAM_ENV_EXP_35


def _retention(season,pull,score,floors,ceiling=1.20,personal_cap=1.05,absolute=False):
    """Fractions of season scoring kept, summing (weighted) to the game score."""
    total=sum(season)
    if total<=0:return [1.0]*len(season)
    cap=max(personal_cap,score/total)  # a weak roster in a shootout may exceed it
    keep=[1.0]*len(season)
    for _ in range(12):
        c=score/max(1e-9,sum(x*k for x,k in zip(season,[p for p in pull])))
        keep=[c*p for p in pull]
        average=score/total
        if absolute:
            # 3.5: floors are fractions of the player's own season rate,
            # shrunk only if the team's score cannot cover them all.
            need=sum(x*f for x,f in zip(season,floors))
            low=[f*min(1,.97*score/max(1e-9,need)) for f in floors];top=ceiling
        else:low=[f*average for f in floors];top=ceiling*average
        keep=[min(cap,max(lo,min(top,k))) for k,lo in zip(keep,low)]
        # Rescale the unclamped players so the team total still matches.
        fixed=[k in (cap,lo,top) for k,lo in zip(keep,low)]
        rest=score-sum(x*k for x,k,f in zip(season,keep,fixed) if f)
        free=sum(x*k for x,k,f in zip(season,keep,fixed) if not f)
        if free<=0:break
        pull=[k*(rest/free if not f else 1) for k,f in zip(keep,fixed)]
    return keep


def make_box(rng,players,score,context,roles,coupled=False,dynamic=False,skill_usage=False,balanced=False):
    minutes=context['minutes'];plans=[]
    for i,p in enumerate(players):
        profile=p['profile'];duel=context['duels'][i];physical=context['physical'][i]
        fga=matchups.per36(p,'fga',14)
        volume,three=tendencies.shooting(p)
        share=matchups.clamp(volume/max(1,fga),0,.80)
        raw_two=(profile.get('fgm',fga*.48)-profile.get('tpm',0))/max(1,profile.get('fga',fga)-profile.get('tpa',0))
        rim=matchups.rim_share(p)
        drop=.07*duel['outside']*(1-rim)+.12*max(context['interior']*rim,duel['post']*duel['post_exposure'])
        form=rng.gauss(0,1) if dynamic else 0
        two=matchups.clamp(raw_two-drop+physical['two_bonus']+.018*form,.20,.85)
        three=matchups.clamp(three+context['three_adjustments'][i]+physical['three_bonus']+.025*form,.10,.65)
        # Roles guide opportunity; favorable efficiency moves touches toward
        # the better matchup. Historical FGA, rather than points, sets volume.
        efficiency=(2*two*(1-share)+3*three*share)
        reference=max(.5,2*matchups.clamp(raw_two,.2,.85)*(1-share)+3*tendencies.shooting(p)[1]*share)
        # Denials and difficult entries also reduce touches; efficiency alone
        # is insufficient, especially against an elite post defender.
        access=max(.55,1-.16*duel['outside']-.30*duel['post']*duel['post_exposure'])
        tactic=matchups.clamp(efficiency/reference,.70,1.15)*physical['opportunity']*access
        if skill_usage:
            # Shot quality and access describe the same defender. A star facing
            # an elite one still gets the ball; mostly his efficiency suffers.
            tactic=matchups.clamp(efficiency/reference,.70,1.15)**.65*access**.45*physical['opportunity']
        role=roles[i]['scoring_multiplier'] if coupled else 1+(roles[i]['scoring_multiplier']-1)*.65
        # A modest concentration preserves high-usage options in all-star rosters.
        usage=fga*(max(1,fga)/14)**.35 if coupled else fga
        weight=usage*minutes[i]/36*role*matchups.impact(p)*tactic*rng.uniform(.94,1.06)
        plans.append(dict(weight=weight,base=usage*role*matchups.impact(p),form=form,two=two,three=three,share=share,reference=reference,physical=physical['opportunity'],
                          ft=matchups.clamp(profile.get('ft_pct',.75),.35,.98),
                          fta=matchups.per36(p,'fta',4)*minutes[i]/36*context['free_throws'],tactic=tactic))
    if dynamic:
        # Explicit first-option instructions set a leading neutral touch rate,
        # before minutes, defense, fouls or nightly form affect opportunities.
        # No name-specific boosts, fixed point quotas or comeback score scripts.
        if skill_usage:
            for i,p in enumerate(players):plans[i]['base']=skill_touches(p,i<5)
            # The second option is settled first so the first still leads him.
            for priority,lead in ((2,1.05),(1,1.15)):
                for i,p in enumerate(players[:5]):
                    if p['profile'].get('scoring_priority')!=priority:continue
                    others=[x['base'] for j,x in enumerate(plans[:5]) if j!=i
                            and (priority==1 or players[j]['profile'].get('scoring_priority')!=1)]
                    plans[i]['base']=max(plans[i]['base'],lead*max(others))
        for i,p in enumerate(players[:5]):
            if not skill_usage and p['profile'].get('scoring_priority')==1:
                plans[i]['base']=max(plans[i]['base'],1.35*max(x['base'] for j,x in enumerate(plans[:5]) if j!=i))
        for i,plan in enumerate(plans):
            role=roles[i]['scoring']
            sigma=.28 if role=='Primary scorer' else .23 if role=='Secondary scorer' else .18
            usage=matchups.clamp(math.exp(rng.gauss(-sigma*sigma/2,sigma)+.08*plan['form']),.50,1.95)
            plan['usage_form']=usage
            plan['weight']=plan['base']*minutes[i]/36*plan['tactic']*usage
    if balanced:
        # Engine 3.0: a stacked roster shares the squeeze. Each player keeps a
        # fraction of his season scoring at these minutes; higher-rate scorers
        # keep somewhat more, bounded relative to the team so nobody is starved
        # or inflated past his own season. Matchups and nightly form then move
        # actual touches and efficiency around that target.
        rates=[max(1,matchups.per36(p,'pts',8)) for p in players]
        season=[r*m/36 for r,m in zip(rates,minutes)]
        mean_rate=sum(r*m for r,m in zip(rates,minutes))/max(1,sum(minutes))
        pull=[]
        for i,p in enumerate(players):
            priority=p['profile'].get('scoring_priority')
            lead=1.10 if priority==1 else 1.05 if priority==2 else 1
            if i>=5:lead*=BENCH_SHARE_35 if balanced>=3 else BENCH_SHARE
            pull.append((rates[i]/mean_rate)**((CONCENTRATION_35 if balanced>=3 else STAR_CONCENTRATION)-1)*lead)
        if balanced>=3:
            # 3.5: every player stays close to his own season scoring at his
            # minutes; bench scoring follows minutes rather than a flat cut.
            keep=_retention(season,pull,score,[FLOORS_35[0]]*5+[FLOORS_35[1]]*(len(players)-5),
                            ceiling=CEILING_35,personal_cap=PERSONAL_CAP_35,absolute=True)
        else:keep=_retention(season,pull,score,[.85]*5+[.5]*(len(players)-5))
        targets=[x*k for x,k in zip(season,keep)]
        per_shots=[]
        for p,plan in zip(players,plans):
            ratio=matchups.clamp(matchups.per36(p,'fta',4)/max(1,matchups.per36(p,'fga',14)),0,1.2)
            per_shots.append(max(.6,plan['reference']+ratio*plan['ft']))
        if balanced>=2:
            # 3.1: a GM's explicit first/second option clearly leads the other
            # starters in shots (touches), not merely in expected points.
            shots=[t/x for t,x in zip(targets,per_shots)]
            for priority,lead in ((2,1.05),(1,1.12)):
                for i,p in enumerate(players[:5]):
                    if p['profile'].get('scoring_priority')!=priority:continue
                    others=[shots[j] for j in range(5) if j!=i and (priority==1 or players[j]['profile'].get('scoring_priority')!=1)]
                    if others and shots[i]<lead*max(others):
                        shots[i]=lead*max(others);targets[i]=shots[i]*per_shots[i]
        for i,(p,plan) in enumerate(zip(players,plans)):
            per_shot=per_shots[i]
            plan['target_points']=targets[i]
            # Defense already costs efficiency; touches take only half its weight.
            # 3.1 keeps the full size/strength touch effect (half is in tactic).
            physical=plan['physical']**.5 if balanced>=2 else 1
            if balanced>=3:
                # 3.5: defense counts once. Shots are sized from the player's
                # matchup efficiency, so expected points are target*tactic**k
                # (tactic already includes access and size/strength).
                ratio=matchups.clamp(matchups.per36(p,'fta',4)/max(1,matchups.per36(p,'fga',14)),0,1.2)
                matchup_shot=max(.6,2*plan['two']*(1-plan['share'])+3*plan['three']*plan['share']+ratio*plan['ft'])
                plan['weight']=targets[i]/matchup_shot*plan['tactic']**DEFENSE_35*plan.get('usage_form',1)
            else:plan['weight']=targets[i]/per_shot*plan['tactic']**.5*physical*plan.get('usage_form',1)
    if skill_usage:
        # Fewer shots than the player's own season means better ones, and the
        # reverse. Bounded; uses expected touches, never realized outcomes.
        total=sum(x['weight'] for x in plans)
        for i,(p,plan) in enumerate(zip(players,plans)):
            normal=matchups.per36(p,'fga',14)*minutes[i]/36
            if normal<=0 or total<=0:continue
            relief=matchups.clamp(1-85*plan['weight']/total/normal,-.5,.5)
            plan['two']=matchups.clamp(plan['two']+.06*relief,.20,.85)
            plan['three']=matchups.clamp(plan['three']+.03*relief,.10,.65)
    if coupled:
        # Ten historical ball-dominant roles cannot all draw their old FTA.
        # Couple each player's free throws to their allocated shot activity,
        # preserving their selected season's FTA/FGA tendency (including bigs).
        ratios=[matchups.clamp(matchups.per36(p,'fta',4)/max(1,matchups.per36(p,'fga',14)),0,1.2)
                *matchups.clamp(context['free_throws'],.85,1.15) for p in players]
        total_weight=sum(x['weight'] for x in plans)
        point_rate=sum(x['weight']*(2*x['two']*(1-x['share'])+3*x['three']*x['share']+ratio*x['ft'])
                       for x,ratio in zip(plans,ratios))/total_weight
        attempts=max(60,min(120,round(score/max(.65,point_rate))+rng.randint(-3,3)))
        shots=distribute(rng,attempts,[x['weight'] for x in plans])
        free_weights=[n*ratio for n,ratio in zip(shots,ratios)]
        ft_count=max(0,min(60,round(sum(free_weights)*rng.uniform(.90,1.10))))
        frees=distribute(rng,ft_count,free_weights)
    else:
        ft_count=max(4,round(sum(x['fta'] for x in plans)*rng.uniform(.90,1.10)))
        ft_count=min(45,ft_count)
        ft_average=sum(x['fta']*x['ft'] for x in plans)/max(.001,sum(x['fta'] for x in plans))
        average=sum(x['weight']*(2*x['two']*(1-x['share'])+3*x['three']*x['share']) for x in plans)/sum(x['weight'] for x in plans)
        # Team pace is conditioned on the official score, not individual misses.
        attempts=round((score-ft_count*ft_average)/max(.65,average))+rng.randint(-3,3)
        attempts=max(60,min(120,attempts))
        shots=distribute(rng,attempts,[x['weight'] for x in plans])
        free_weights=[x['fta'] for x in plans]
        if not sum(free_weights):free_weights=[x['weight'] for x in plans]
        frees=distribute(rng,ft_count,free_weights)
    events=[];box=[]
    for i,(p,plan) in enumerate(zip(players,plans)):
        share=matchups.clamp(plan['share']*context['motion_volume'][i],0,.85)
        threes=min(shots[i],int(shots[i]*share)+(rng.random()<shots[i]*share%1))
        events.extend([(i,3,plan['three'])]*threes+[(i,2,plan['two'])]*(shots[i]-threes)+[(i,1,plan['ft'])]*frees[i])
        profile=p['profile'];phys=context['physical'][i]
        box.append(dict(name=p['name'],year=p['year'],position=p['position'],min=minutes[i],pts=0,
            fgm=0,fga=shots[i],tpm=0,tpa=threes,ftm=0,fta=frees[i],ast=0,tov=0,reb=0,oreb=0,dreb=0,stl=0,blk=0,
            pf=context['fouls'][i],fouled_out=context['fouls'][i]==6,
            offensive_role=roles[i]['scoring'],playmaking_role=roles[i]['creation'],
            matchup_two_pct=round(plan['two'],4),matchup_three_pct=round(plan['three'],4),
            projected_three_attempts36=round(tendencies.shooting(p)[0],3),
            motion_shooter=bool(profile.get('motion_shooter')),motion_defense_system=context['motion_system'][i],
            season_rebound_expectation=round(matchups.per36(p,'reb',6)*minutes[i]/36,3),
            direct_outside_defense=context['duels'][i]['outside'],direct_post_defense=context['duels'][i]['post'],
            physical_matchup=phys,tactical_opportunity=round(plan['tactic'],4),
            attempt_model=('role-coupled field goals and free throws before conditioned outcomes' if coupled else 'attempts allocated before conditioned shot outcomes'),modern_era_projection=True,
            foul_rate_estimated='pf' not in profile,rim_share_estimated='rim_share' not in profile,
            adp_impact=matchups.impact(p),perimeter_resistance=context['perimeter'][i],interior_resistance=context['interior']))
    for (i,value,_),hit in zip(events,conditioned_makes(rng,events,score)):
        if not hit:continue
        row=box[i];row['pts']+=value
        if value==1:row['ftm']+=1
        else:
            row['fgm']+=1
            if value==3:row['tpm']+=1
    if balanced>=3:
        for row,plan in zip(box,plans):row['scoring_target']=round(plan['target_points'],2)
    if dynamic:
        for row,plan in zip(box,plans):
            row.update(game_usage_multiplier=round(plan['usage_form'],4),game_shooting_form=round(plan['form'],4),
                       attempt_model='season scoring load, efficiency and form; coupled free throws' if skill_usage else
                                     'variable game usage and form; role-coupled field goals and free throws')
    assists=spacing.assists(rng,players,box,context['perimeter'])
    turnovers,means=defense.turnovers(rng,players,box,assists,context['duels'])
    for i,row in enumerate(box):row.update(ast=assists[i],tov=turnovers[i],expected_turnovers=round(means[i],4))
    return box
