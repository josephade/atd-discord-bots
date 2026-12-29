"""Odds decide the winner; synthetic basketball statistics explain the result.

No ratings alter the commissioned probabilities. All randomness derives from
one saved cryptographic seed, so a game can be independently reproduced.
"""
import hashlib
import math
import random
import matchups
import modern
import spacing
import tendencies
import rebounding
import defense
import physical
import offense
import positional_rotation
import multi_position_rotation
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

VERSION = '3.6'
HOME_HIGH = (True, True, False, False, True, False, True)
POSITIONS = ('PG', 'SG', 'SF', 'PF', 'C') * 2
ROTATION = [34, 34, 34, 34, 34, 18, 16, 14, 12, 10]
PLAYOFF_ROTATION = [36, 38, 38, 36, 38, 14, 12, 10, 10, 8]
PLAYOFF_BENCH_MINUTES = (28, 26, 24, 16, 12)  # 3.1: 6th..10th man caps, filled in rank order
BENCH_TARGETS_30 = (20, 16, 12, 8, 6)  # 3.0 (frozen): per-rank minute targets


def percentage(value):
    try:
        value = Decimal(str(value))
        if not value.is_finite() or not 0 <= value <= 100:
            raise ValueError
        return int((value * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        raise ValueError('Enter a percentage from 0 to 100, for example 47 or 47.5.') from None


def probability(base, number, penalty_high=0, penalty_low=0, hca=1000):
    if number not in range(1, 8):
        raise ValueError('Game number must be between 1 and 7.')
    value = base + (hca if HOME_HIGH[number-1] else -hca) - penalty_high + penalty_low
    return max(0, min(10000, value))


def series_winner_path(series,winner,seed):
    """Sample an odds-weighted remaining path conditioned on the chosen champion."""
    from functools import lru_cache
    rng=random.Random(hashlib.sha256(('series-path:'+seed).encode()).digest())
    def chance(a,b):
        # An explicit override can select a team with otherwise impossible odds.
        return max(.001,min(.999,probability(series['base'],a+b+1,
                   series['penalty_high'],series['penalty_low'],series['hca'])/10000))
    @lru_cache(None)
    def finish(a,b):
        if a==4:return float(winner==0)
        if b==4:return float(winner==1)
        p=chance(a,b)
        return p*finish(a+1,b)+(1-p)*finish(a,b+1)
    a,b=series['wins'];path=[]
    while max(a,b)<4:
        p=chance(a,b)
        high=p*finish(a+1,b)
        low=(1-p)*finish(a,b+1)
        result=0 if rng.random() < high/(high+low) else 1
        path.append(result)
        a+=result==0;b+=result==1
    return path


def default_profile(position):
    if position in ('PG', 'SG'):
        return dict(pts=20, reb=4, ast=6, source='estimated positional baseline')
    if position == 'SF':
        return dict(pts=20, reb=6, ast=4, source='estimated positional baseline')
    return dict(pts=20, reb=10, ast=3, source='estimated positional baseline')


def validate_roster(players):
    if len(players) != 10:
        raise ValueError('Provide exactly 10 players: PG, SG, SF, PF, C, then Bench 1-5.')
    seen = set()
    for i, p in enumerate(players):
        name = str(p.get('name', '')).strip()
        if not name or len(name) > 70 or name.casefold() in seen:
            raise ValueError('Each roster needs 10 distinct player names (maximum 70 characters each).')
        seen.add(name.casefold())
        p['name'] = name
        p['year'] = str(p.get('year', '')).strip()[:12]
        p['position'] = p.get('position', POSITIONS[i])
        profile = p.setdefault('profile', default_profile(p['position']))
        for key in ('pts', 'reb', 'ast'):
            try:
                n = float(profile[key])
            except (TypeError, ValueError, KeyError):
                raise ValueError('Player baselines must contain numeric pts, reb and ast.') from None
            if not math.isfinite(n) or not 0 <= n <= 80:
                raise ValueError('Player baseline values must be between 0 and 80.')
            profile[key] = n
        profile.setdefault('source', 'commissioner-entered baseline')
        if 'three_share' in profile:
            share=float(profile['three_share'])
            if not math.isfinite(share) or not 0<=share<=1:
                raise ValueError('Three-point share must be between 0 and 1.')
    return players


def allocate(rng, count, weights):
    result = [0] * len(weights)
    weights=[max(0,w) for w in weights]
    for i in rng.choices(range(len(weights)), weights=weights if sum(weights)>0 else [1]*len(weights), k=count):
        result[i] += 1
    return result


def quarter_scores(rng, total):
    # Keep quarters within basketball-like ranges; distribute all remaining points.
    parts = [max(12, round(total / 4 + rng.gauss(0, 4))) for _ in range(3)]
    while sum(parts) > total-12:
        parts[parts.index(max(parts))] -= 1
    return parts + [total-sum(parts)]


def make_box_legacy(rng, players, score, ot):
    minutes = ROTATION.copy()
    for _ in range(15):
        a, b = rng.sample(range(10), 2)
        if minutes[a] > 6 and minutes[b] < 42:
            minutes[a] -= 1
            minutes[b] += 1
    if ot:
        for i in range(5):
            minutes[i] += 5
    usage = [max(1, p['profile']['pts']) * minutes[i] * rng.uniform(.75, 1.25) for i,p in enumerate(players)]
    arc = [usage[i] * p['profile'].get('three_share',.2 if p['position'] in ('PF', 'C') else 1) for i,p in enumerate(players)]
    ft = rng.randint(10, 24)
    three = rng.randint(7, 17) if sum(arc)>0 else 0
    if (score-ft-3*three) % 2:
        ft += 1
    two = (score-ft-3*three)//2
    two_m, three_m, ft_m = (allocate(rng,n,w) for n,w in ((two,usage),(three,arc),(ft,usage)))
    two_x, three_x, ft_x = (allocate(rng,n,w) for n,w in ((rng.randint(15,26),usage),(rng.randint(10,24) if sum(arc)>0 else 0,arc),(rng.randint(2,8),usage)))
    ast = allocate(rng, rng.randint(max(1,(two+three)//2), max(1,two+three-2)),
                   [max(1,p['profile']['ast'])*minutes[i] for i,p in enumerate(players)])
    turnovers = allocate(rng, rng.randint(10,17), usage)
    # A single player's assists cannot exceed teammates' made field goals.
    for i in range(10):
        ast[i] = min(ast[i],two+three-two_m[i]-three_m[i])
    box = []
    for i,p in enumerate(players):
        box.append(dict(name=p['name'],year=p['year'],position=p['position'],min=minutes[i],
            pts=2*two_m[i]+3*three_m[i]+ft_m[i],fgm=two_m[i]+three_m[i],fga=two_m[i]+three_m[i]+two_x[i]+three_x[i],
            tpm=three_m[i],tpa=three_m[i]+three_x[i],ftm=ft_m[i],fta=ft_m[i]+ft_x[i],
            ast=ast[i],tov=turnovers[i],reb=0,oreb=0,dreb=0,stl=0,blk=0,pf=0))
    return box


def offensive_roles(players, use_priorities=True):
    """Infer separate scoring and creation duties from the selected seasons.

    Lineup slots control playing time; neither reputation nor a PG/C label
    determines the first option or the primary playmaker.
    """
    scoring = [max(0, p['profile']['pts']) * 36 / max(1, p['profile'].get('min') or 36)
               for p in players]
    creation = [max(0, p['profile']['ast']) * 36 / max(1, p['profile'].get('min') or 36)
                for p in players]
    starters = list(range(min(5, len(players))))
    ranked = sorted(starters, key=lambda i: -scoring[i])
    lead_creation = max((creation[i] for i in starters), default=0)
    levels = sorted(set(scoring[i] for i in ranked), reverse=True)
    priorities = {}
    for i in starters:
        priority = players[i]['profile'].get('scoring_priority') if use_priorities else None
        if priority in (1, 2):
            if priority in priorities:
                raise ValueError('Two starters have the same explicit scoring priority. Ask the commissioner to correct it.')
            priorities[priority] = i
    explicit_ranks = {}
    if priorities:
        remaining = [i for i in ranked if i not in priorities.values()]
        for rank in range(2):
            chosen = priorities.get(rank + 1)
            if chosen is None:
                chosen = remaining.pop(0)
            explicit_ranks[chosen] = rank
        remaining_levels = sorted({scoring[i] for i in remaining}, reverse=True)
        explicit_ranks.update({i: 2 + remaining_levels.index(scoring[i]) for i in remaining})
    result = []
    for i in range(len(players)):
        if i < 5:
            rank = explicit_ranks[i] if priorities else levels.index(scoring[i])
            scoring_role = ('Primary scorer' if rank == 0 else 'Secondary scorer' if rank == 1
                            else 'Complementary scorer' if rank == 2 else 'Supporting scorer')
            multiplier = (1.22, 1.10, .98, .90)[min(rank, 3)]
        else:
            scoring_role = 'Bench scorer' if scoring[i] >= 20 else 'Bench support'
            multiplier = .95 if scoring[i] >= 20 else .85
        # Tied scorers retain equal treatment; creators can also be scorers.
        lead = i < 5 and creation[i] > 0 and creation[i] == lead_creation
        result.append(dict(scoring=scoring_role, scoring_multiplier=multiplier,
                           creation='Primary playmaker' if lead else 'Supporting creator',
                           creation_multiplier=1.20 if lead else 1.0))
    return result


def poisson(rng, mean):
    """Sample a small attempt count without rounding fractional rates to zero."""
    limit=math.exp(-max(0,min(30,mean)))
    count,product=0,1.0
    while product>limit:
        count+=1
        product*=rng.random()
    return max(0,count-1)


def make_box(rng, players, score, ot, use_roles=True, use_priorities=True, shot_tendencies=True, matchup=None, modern_era=False, spacing_era=False, scouting_era=False, defensive_era=False):
    minutes = PLAYOFF_ROTATION.copy()
    for _ in range(15):
        a, b = rng.sample(range(10), 2)
        if minutes[a] > 6 and minutes[b] < 42:
            minutes[a] -= 1
            minutes[b] += 1
    if ot:
        for i in range(5):
            minutes[i] += 5
    if matchup is not None:
        minutes = matchup['minutes']
    # First allocate the entire scoring budget. Shot style then explains each
    # player's points; it must never grant shooters a second scoring budget.
    rates = [max(0, p['profile']['pts']) / max(1, p['profile'].get('min') or 36)
             for p in players]
    roles = offensive_roles(players, use_priorities=use_priorities) if use_roles else None
    usage = [rate * minute * (roles[i]['scoring_multiplier'] if roles else 1)
             * rng.uniform(.85, 1.15) for i, (rate, minute) in enumerate(zip(rates, minutes))]
    if matchup is not None:
        if defensive_era:
            usage=[w*matchups.impact(p)*max(.50,1-.30*matchup['duels'][i]['outside']
                   -.22*matchup['duels'][i]['post']*matchup['duels'][i]['post_exposure'])
                   for i,(w,p) in enumerate(zip(usage,players))]
        else:
            usage = [w * matchups.impact(p) * (1 - .30 * matchups.rim_share(p) * matchup['interior'])
                     for w, p in zip(usage, players)]
    if modern_era and not defensive_era:
        usage = [w * (1 - .15*matchup['perimeter'][i]) for i,w in enumerate(usage)]
    three_plan = None
    if spacing_era:
        three_plan,remaining_weights = spacing.shooting_plan(rng,players,minutes,usage,score,matchup['three_adjustments'],
            shooting=tendencies.shooting if scouting_era else None,
            volume_multipliers=matchup['motion_volume'] if scouting_era else None)
        remaining_points = allocate(rng,score-3*sum(p[0] for p in three_plan),remaining_weights)
        points = [3*plan[0]+extra for plan,extra in zip(three_plan,remaining_points)]
    else:
        points = allocate(rng, score, usage)
    box = []
    for i, p in enumerate(players):
        profile = p['profile']
        share = profile.get('three_share', .1 if p['position'] in ('PF', 'C') else .3)
        ft_share = rng.uniform(.12, .24)
        if roles and profile.get('ftm') is not None and profile['pts'] > 0:
            ft_share = max(0, min(.5, profile['ftm'] / profile['pts']))
        if matchup is not None:
            ft_share = min(.55, ft_share * matchup['free_throws'])
        ftm = min(points[i], round(points[i] * ft_share))
        if three_plan is not None:
            ftm = min(ftm,points[i]-3*three_plan[i][0])
        three = min((points[i] - ftm) // 3, round((points[i] - ftm) * share / (2 + share)))
        sampled_attempts=None
        if three_plan is not None:
            three,sampled_attempts,three_pct = three_plan[i]
        elif shot_tendencies:
            three_pct=max(.05,min(.75,profile.get('three_pct',.36)))
            if modern_era:
                attempts36,three_pct = modern.shooting(p)
                three_pct = max(.10, three_pct-.055*matchup['perimeter'][i])
                # Minutes determine volume. Do not cut it a second time just
                # because a bench player received a small scoring allocation.
                expected_attempts = attempts36*minutes[i]/36
            elif 'tpa' in profile:
                expected_points=profile['pts']*minutes[i]/max(1,profile.get('min') or 36)
                opportunity_scale=points[i]/expected_points if expected_points>0 else 0
                expected_attempts=profile['tpa']*minutes[i]/max(1,profile.get('min') or 36)*opportunity_scale
            else:
                expected_attempts=(points[i]-ftm)*share/(2+share)/three_pct
            sampled_attempts=poisson(rng,expected_attempts)
            three=min((points[i]-ftm)//3,sum(rng.random()<three_pct for _ in range(sampled_attempts)))
        if (points[i] - ftm - 3 * three) % 2:
            ftm += 1
        two = (points[i] - ftm - 3 * three) // 2
        # Plausible shot attempts, using selected-season efficiencies where available.
        fg_pct = profile.get('fg_pct', .5)
        two_pct = max(.3, min(.75, fg_pct + .07 * share))
        if roles and profile.get('fga', 0) > profile.get('tpa', 0):
            two_pct = max(.25, min(.85, (profile['fgm'] - profile.get('tpm', 0))
                                    / (profile['fga'] - profile.get('tpa', 0))))
        if defensive_era:
            duel=matchup['duels'][i];rim=matchups.rim_share(p)
            drop=.07*duel['outside']*(1-rim)+.12*max(matchup['interior']*rim,duel['post']*duel['post_exposure'])
            two_pct=max(.20,two_pct-drop)
        elif matchup is not None:
            two_pct = max(.20, two_pct - .12 * matchups.rim_share(p) * matchup['interior'])
        if modern_era and not defensive_era:
            two_pct = max(.20, two_pct-.07*(1-matchups.rim_share(p))*matchup['perimeter'][i])
        three_pct = max(.15, min(.65, profile.get('three_pct', .36))) if roles else .36
        ft_pct = max(.35, min(.98, profile.get('ft_pct', .75)))
        two_x = max(0, round(two * (1 / two_pct - 1) + rng.gauss(0, 1.5)))
        three_x = max(0, round(three * (1 / three_pct - 1) + rng.gauss(0, 1))) if share else 0
        if sampled_attempts is not None:
            three_x=sampled_attempts-three
        ft_x = max(0, round(ftm * (1 / ft_pct - 1) + rng.gauss(0, .6)))
        if matchup is not None and minutes[i] == 0:
            two_x = three_x = ft_x = 0
        box.append(dict(name=p['name'], year=p['year'], position=p['position'], min=minutes[i],
                        pts=points[i], fgm=two+three, fga=two+three+two_x+three_x,
                        tpm=three, tpa=three+three_x, ftm=ftm, fta=ftm+ft_x,
                        ast=0, tov=0, reb=0, oreb=0, dreb=0, stl=0, blk=0, pf=0))
        if roles:
            box[-1].update(offensive_role=roles[i]['scoring'], playmaking_role=roles[i]['creation'])
        if matchup is not None:
            box[-1].update(pf=matchup['fouls'][i], fouled_out=matchup['fouls'][i] == 6,
                          foul_rate_estimated='pf' not in profile,
                          rim_share_estimated='rim_share' not in profile,
                          interior_resistance=round(matchup['interior'], 4),
                          adp_impact=round(matchups.impact(p), 4))
        if modern_era:
            box[-1].update(perimeter_resistance=round(matchup['perimeter'][i],4),
                          projected_three_attempts36=round((tendencies.shooting if scouting_era else modern.shooting)(p)[0],3),
                          modern_era_projection=True)
        if spacing_era:
            box[-1].update(matchup_three_pct=round(three_plan[i][2],4),
                          three_matchup_adjustment=round(matchup['three_adjustments'][i],4),
                          assist_model='selected-season rate with bounded variation')
        if scouting_era:
            box[-1].update(motion_shooter=bool(profile.get('motion_shooter')),
                          motion_defense_system=round(matchup['motion_system'][i],4),
                          season_rebound_expectation=round(matchups.per36(p,'reb',6)*minutes[i]/36,3))
        if defensive_era:
            box[-1].update(direct_outside_defense=round(matchup['duels'][i]['outside'],4),
                          direct_post_defense=round(matchup['duels'][i]['post'],4),
                          matchup_two_pct=round(two_pct,4))
    made = sum(p['fgm'] for p in box)
    assists = allocate(rng, rng.randint(max(1, made//2), max(1, made-2)),
                       [max(0, p['profile']['ast']) * minutes[i] / max(1, p['profile'].get('min') or 36)
                        * (roles[i]['creation_multiplier'] if roles else 1)
                        * (matchups.impact(p) if matchup is not None else 1)
                        for i, p in enumerate(players)])
    if spacing_era:
        assists = spacing.assists(rng,players,box,matchup['perimeter'])
    turnovers = allocate(rng, rng.randint(10, 17), usage)
    if matchup is not None:
        turnovers = allocate(rng, rng.randint(10, 17),
                             [matchups.per36(p, 'tov', 2) * minutes[i] for i,p in enumerate(players)])
    if modern_era:
        turnover_weights = [matchups.per36(p,'tov',2)*minutes[i]/36
                            * (1+.85*matchup['perimeter'][i]*modern.handling_exposure(p))
                            for i,p in enumerate(players)]
        total = max(6,min(28,round(rng.gauss(sum(turnover_weights),2.5))))
        turnovers = allocate(rng,total,turnover_weights)
    if defensive_era:
        turnovers,turnover_means=defense.turnovers(rng,players,box,assists,matchup['duels'])
        for row,mean in zip(box,turnover_means):row['expected_turnovers']=round(mean,4)
    for i, row in enumerate(box):
        row.update(ast=min(assists[i], made-row['fgm']), tov=turnovers[i])
    return box


def finish_defense(rng, boxes, players, profile_defense=False, season_rebounding=False, matchup_fouls=False, calibrated_rebounds=False, calibrated_stocks=False):
    if calibrated_rebounds:
        rebounding.resolve(rng,boxes,players)
    for side in (0,1):
        box, other = boxes[side], boxes[1-side]
        if not calibrated_rebounds:
            weights = [max(1,p['profile']['reb'])*r['min'] for p,r in zip(players[side],box)]
            if season_rebounding:
                weights=[max(0,p['profile'].get('oreb',p['profile']['reb']*.25))*r['min']
                         /max(1,p['profile'].get('min') or 36) for p,r in zip(players[side],box)]
            if matchup_fouls:
                weights=[w*matchups.impact(p) for w,p in zip(weights,players[side])]
            # Every live rebound comes from an opponent/own missed field goal.
            misses = sum(r['fga']-r['fgm'] for r in box)
            offensive = int(misses*rng.uniform(.17,.30))
            defensive = misses-offensive-rng.randint(0,3)
            for i,n in enumerate(allocate(rng,offensive,weights)):
                box[i]['oreb'] = n
            other_w = [max(1,p['profile']['reb'])*r['min'] for p,r in zip(players[1-side],other)]
            if season_rebounding:
                other_w=[max(0,p['profile'].get('dreb',p['profile']['reb']*.75))*r['min']
                         /max(1,p['profile'].get('min') or 36) for p,r in zip(players[1-side],other)]
            if matchup_fouls:
                other_w=[w*matchups.impact(p) for w,p in zip(other_w,players[1-side])]
            for i,n in enumerate(allocate(rng,defensive,other_w)):
                other[i]['dreb'] = n
        steal_weights = [r['min'] * (p['profile'].get('stl', 1) if profile_defense else 1)
                         for p, r in zip(players[side], box)]
        block_weights = [r['min'] * (p['profile'].get('blk', 1.2 if p['position'] in ('PF','C') else .4)
                                    if profile_defense else (3 if p['position'] in ('PF','C') else 1))
                         for p, r in zip(players[side], box)]
        if matchup_fouls:
            steal_weights=[w*matchups.impact(p) for w,p in zip(steal_weights,players[side])]
            block_weights=[w*matchups.impact(p) for w,p in zip(block_weights,players[side])]
        if calibrated_stocks:
            steals,blocks=defense.stocks(rng,players[side],box,players[1-side],other)
        else:
            steals = allocate(rng,rng.randint(4,min(10,sum(r['tov'] for r in other))),steal_weights)
            blocks = allocate(rng,rng.randint(2,7),block_weights)
        fouls = allocate(rng,rng.randint(15,23),[r['min'] for r in box])
        for i,row in enumerate(box):
            row.update(stl=steals[i],blk=blocks[i])
            if not matchup_fouls:
                row['pf'] = min(5,fouls[i])
    for box in boxes:
        for row in box:
            row['reb'] = row['oreb']+row['dreb']


def simulate(series, number, seed, version=VERSION, forced_winner=None):
    if forced_winner not in (None,0,1):
        raise ValueError('Invalid winner override.')
    if version not in ('1.0', '1.1', '1.2', '1.3', '1.4', '1.5', '1.6', '1.7', '1.8', '1.9', '2.0', '2.1', '2.2', '2.3', '2.4', '2.5', '2.6', '2.7', '2.8', '2.9', '3.0', '3.1', '3.2', '3.3', '3.4', '3.5', VERSION):
        raise ValueError('Unsupported simulation engine version.')
    rng = random.Random(int(hashlib.sha256(seed.encode()).hexdigest(),16))
    odds = probability(series['base'], number, series['penalty_high'], series['penalty_low'], series['hca'])
    roll = rng.randint(1,10000)
    winner = 0 if roll <= odds else 1
    if forced_winner is not None:
        winner = forced_winner
    margin = rng.choices([rng.randint(1,5),rng.randint(6,12),rng.randint(13,24)], weights=[40,42,18])[0]
    if version=='3.0':
        # 3.0: deeper offenses score more; winner and margin are unchanged.
        centre=round(offense.scoring_environment(series)-3.5)
        losing_score = rng.randint(centre-12,centre+12)
    elif version in ('3.1','3.2','3.3','3.4','3.5',VERSION):
        # 3.1+: the same draw as older engines, rescaled around the talent-based
        # centre, so the RNG stream (and therefore OT) matches older engines.
        centre=round(offense.scoring_environment(series)-3.5)
        losing_score = centre+round((rng.randint(88,116)-102)*12/14)
    else:
        losing_score = rng.randint(88,116)
    score_adjustment=defense.pace_adjustment(series) if version in ('1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION) else 0
    losing_score-=score_adjustment
    if version=='3.5':
        # 3.5: each team's score also follows its own firepower against this
        # opponent. Deterministic (no RNG draw); the voted winner stays ahead.
        envs=[offense.team_environment(series[k]['roster']) for k in ('high','low')]
        shift=[round(offense.SCORE_TALENT_35*(e-sum(envs)/2)) for e in envs]
        losing_score+=shift[1-winner]
        margin=max(1,margin+shift[winner]-shift[1-winner])
    elif version==VERSION:
        # 3.6: the drawn margin is kept (3.5 pushed it into 1-point games and
        # blowouts). A loaded offense lifts the whole game's scoring instead.
        envs=[offense.team_environment(series[k]['roster']) for k in ('high','low')]
        losing_score+=round(offense.LEVEL_LIFT_36*abs(envs[0]-envs[1])/2)
    scores = [losing_score,losing_score]
    scores[winner] += margin
    ot = margin <= 5 and rng.random() < .16
    if ot:
        loser_ot = rng.randint(7,13)
        tied = losing_score-loser_ot
        quarters = [quarter_scores(rng,tied),quarter_scores(rng,tied)]
        quarters[winner].append(loser_ot+margin)
        quarters[1-winner].append(loser_ot)
    else:
        quarters = [quarter_scores(rng,scores[0]),quarter_scores(rng,scores[1])]
    players = [series['high']['roster'],series['low']['roster']]
    build_box = make_box_legacy if version == '1.0' else lambda *args: make_box(
        *args, use_roles=version != '1.1', use_priorities=version in ('1.3','1.4','1.5','1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION), shot_tendencies=version in ('1.4','1.5','1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION))
    if version in ('1.5','1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
        modern_era = version in ('1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION)
        planned = ([m + (5 if ot and i >= 5 else 0) for i,m in enumerate(modern.ROTATION)] if modern_era else
                   [m + (5 if ot and i < 5 else 0) for i,m in enumerate(PLAYOFF_ROTATION)])
        pressures = [(matchups.rim_pressure_index(roster, planned) if version in ('2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION) else matchups.rim_pressure(roster, planned)) for roster in players]
        if version in ('2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
            # 2.8+: starters never exceed 36 minutes, even in foul-outs.
            # 2.9: in OT only rounds 1-4 starters (ADP <= 120, 30 teams) may reach 40.
            hard=version!='2.7'
            stars=dict(ot_star_cap=40,star_adp=120) if version not in ('2.7','2.8') else {}
            # 3.0: a real playoff bench, 6th to 10th man, ranked by ADP.
            if version=='3.0':stars['bench_targets']=BENCH_TARGETS_30
            # 3.2: out-of-position cover only replaces a 300+ ADP reserve or a fouled-out player.
            if version in ('3.1','3.2','3.3','3.4','3.5',VERSION):stars.update(bench_targets=PLAYOFF_BENCH_MINUTES,pecking=2 if version=='3.2' else 1)
            # 3.3: graded minutes for every sub under ADP 300; a 300+ ADP backup
            # plays his own position before anyone covers out of position.
            if version=='3.3':stars.update(bench_targets=BENCH_TARGETS_30,pecking=3)
            # 3.4: starters' minutes follow draft round (36/34/32); any starter may reach 40 in OT.
            if version in ('3.4','3.5',VERSION):stars.update(bench_targets=BENCH_TARGETS_30,pecking=4)
            rotate=lambda *args: multi_position_rotation.rotation(*args,minute_cap=36 if hard else 37,hard_cap=hard,**stars)
        else:
            rotate=lambda *args: (positional_rotation.rotation if version=='2.6' else matchups.rotation)(*args,minute_cap=37 if modern_era else None)
        rotations = [rotate(rng, roster, planned, pressures[1-side], ot) for side,roster in enumerate(players)]
        contexts = [dict(minutes=rotations[s][0], fouls=rotations[s][1],
                         interior=matchups.interior_defense(players[1-s],rotations[1-s][0]),
                         free_throws=matchups.clamp(sum(rotations[1-s][1])/20, .8, 1.3)) for s in (0,1)]
        if modern_era:
            for s,context in enumerate(contexts):
                context['perimeter']=[modern.perimeter_resistance(p,players[1-s],rotations[1-s][0]) for p in players[s]]
                if version in ('1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
                    outside=[spacing.coverage(p,players[1-s],rotations[1-s][0]) for p in players[s]]
                    context['perimeter']=[x[0] for x in outside]
                    context['three_adjustments']=[x[1] for x in outside]
                    context['interior']=spacing.stretched_interior(players[1-s],rotations[1-s][0],players[s],rotations[s][0])
                if version in ('1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
                    motion=[tendencies.motion_coverage(p,players[1-s],rotations[1-s][0]) for p in players[s]]
                    context.update(perimeter=[x[0] for x in motion],three_adjustments=[x[1] for x in motion],
                                   motion_system=[x[2] for x in motion],motion_volume=[x[3] for x in motion])
                    context['interior']=spacing.stretched_interior(players[1-s],rotations[1-s][0],players[s],rotations[s][0],shooting=tendencies.shooting)
                if version in ('1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
                    context['duels']=defense.duels(players[s],players[1-s],rotations[1-s][0],context['motion_system'])
                    if version in ('2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
                        context['duels']=defense.post_moves(players[s],players[1-s],rotations[1-s][0],context['duels'])
                    for i,p in enumerate(players[s]):
                        if p['position'] in ('PG','SG','SF') and not p['profile'].get('motion_shooter'):
                            context['three_adjustments'][i]=min(context['three_adjustments'][i],-.08*context['duels'][i]['outside'])
        if version in ('2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
            for side,context in enumerate(contexts):
                context['physical']=[physical.matchup(p,players[1-side],rotations[1-side][0],context['interior']) for p in players[side]]
        boxes = [offense.make_box(rng,roster,score,context,offensive_roles(roster), coupled=version in ('2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),dynamic=version in ('2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),skill_usage=version in ('2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),balanced=3 if version in ('3.5',VERSION) else 2 if version in ('3.1','3.2','3.3','3.4') else 1 if version=='3.0' else 0) if version in ('2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION) else make_box(rng,roster,score,ot,matchup=context,modern_era=modern_era,spacing_era=version in ('1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),scouting_era=version in ('1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),defensive_era=version in ('1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION))
                 for roster,score,context in zip(players,scores,contexts)]
    else:
        boxes = [build_box(rng,roster,score,ot) for roster,score in zip(players,scores)]
    if version in ('2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
        for side,box in enumerate(boxes):
            for i,row in enumerate(box):
                row['position_minutes']=rotations[side][3][i] if version in ('2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION) else {POSITIONS[i]:row['min']}
                if version in ('2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):row['rotation_model']='multi_position'
    finish_defense(rng,boxes,players,profile_defense=version != '1.0',season_rebounding=version in ('1.4','1.5','1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),
                   matchup_fouls=version in ('1.5','1.6','1.7','1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),calibrated_rebounds=version in ('1.8','1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION),calibrated_stocks=version in ('1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION))
    star = max(boxes[winner],key=lambda p:p['pts']+1.2*p['reb']+1.5*p['ast']+2*p['stl']+2*p['blk']-p['tov'])
    before_fourth = [sum(q[:3]) for q in quarters]
    story = ('survived an overtime battle' if ot else
             'rallied in the fourth quarter' if before_fourth[winner]<before_fourth[1-winner] else
             'held on in a tight finish' if margin<=5 else
             'controlled the game from the front' if margin>=13 else 'finished strong to secure the win')
    result=dict(version=version,number=number,seed=seed,roll=roll,odds_high=odds,
                winner=winner,home=0 if HOME_HIGH[number-1] else 1,scores=scores,quarters=quarters,
                ot=ot,boxes=boxes,star=star,story=story)
    if version in ('2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):
        result['rotation_lineups']=[r[2] for r in rotations]
        result['rotation_exceptions']=[r[4] for r in rotations]
    if version in ('1.9','2.0','2.1','2.2','2.3','2.4','2.5','2.6','2.7','2.8','2.9','3.0','3.1','3.2','3.3','3.4','3.5',VERSION):result['defense_score_adjustment']=score_adjustment
    return result


def vote_odds(choices):
    if not choices:
        raise ValueError('There are no ballots. Enter official odds with !simodds instead.')
    # Choices 0..7: higher seed in 4/5/6/7; lower seed in 7/6/5/4.
    expected = ((4,0),(4,1),(4,2),(4,3),(3,4),(2,4),(1,4),(0,4))
    a,b = map(sum,zip(*(expected[c] for c in choices)))
    return percentage(Decimal(a)*100/Decimal(a+b))
