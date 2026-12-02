"""Bounded matchup estimates, not measured tracking or win probabilities.

Season foul/block/FT rates are observations. Rim share is an estimate unless
an exact shot-location profile supplies rim_share. ADP never replaces a season.
All inputs used by the engine are saved in the game's roster snapshot.
"""
import math


def clamp(value, low, high):
    return max(low, min(high, value))


def per36(player, field, fallback):
    p = player['profile']
    # Fallbacks are already per 36; never inflate an unknown rate because
    # the selected season happened to have few minutes.
    return p[field] * 36 / max(1, p.get('min') or 36) if field in p else fallback


def impact(player):
    rank = player['profile'].get('adp')
    if not isinstance(rank, (float, int)) or not math.isfinite(rank) or rank <= 0:
        return 1.0
    # Rank 1 ~ +12%; rank 100 neutral; late ranks at most -5%.
    return clamp(1 + .026 * math.log(100 / rank), .95, 1.12)


def rim_share(player):
    p = player['profile']
    if 'rim_share' in p:
        return clamp(p['rim_share'], 0, 1)
    attempts = p.get('fga', 14)
    arc = p.get('tpa', attempts * p.get('three_share', .2)) / max(1, attempts)
    free_throw_rate = p.get('fta', 3) / max(1, attempts)
    # Two-point attempts alone do not imply rim attacks (midrange exists).
    estimate = .12 + .45 * free_throw_rate + (.16 if player['position'] in ('PF', 'C') else .04)
    return clamp(estimate, .08, min(.75, max(.08, 1 - arc)))


def rim_pressure(players, minutes):
    return sum(rim_share(p) * per36(p, 'fga', 14) * m / 36
               for p, m in zip(players, minutes))


def rim_pressure_index(players, minutes):
    """Role-normalized shot mix, expressed on the rotation's 24-point scale.

    40% estimated rim share is a neutral modelling reference, not measured
    tracking data. Ten old high-usage roles cannot all keep their old volume.
    Playing extra minutes already increases foul opportunities in rotation().
    """
    attempts=[per36(p,'fga',14)*m/36 for p,m in zip(players,minutes)]
    total=sum(attempts)
    if total<=0:return 24.0
    share=sum(rim_share(p)*n for p,n in zip(players,attempts))/total
    return 24*share/.40


def interior_defense(players, minutes):
    # Blocks are a limited, observable proxy for rim protection. Playing time
    # matters: two great bigs on the bench cannot protect all 48 minutes.
    return clamp(sum(max(0, per36(p, 'blk', .5) - .6) * m / 48 * impact(p)
                     for p, m in zip(players, minutes) if p['position'] in ('PF', 'C')) / 3, 0, 1.3)


def rotation(rng, players, planned, opponent_pressure, ot, minute_cap=None):
    """Minute-by-minute substitutions with early foul trouble and six-foul exits."""
    duration = 53 if ot else 48
    played, fouls = [0] * 10, [0] * 10
    sit_until = [0] * 10
    pressure = clamp(opponent_pressure / 24, .65, 1.65)
    for minute in range(duration):
        eligible = [i for i in range(10) if fouls[i] < 6 and (minute_cap is None or played[i] < minute_cap)]
        # NBA last-five-player exception: a team cannot play with fewer than five.
        if len(eligible) < 5:
            eligible += sorted((i for i in range(10) if i not in eligible
                                and (minute_cap is None or played[i] < minute_cap)), key=lambda i: fouls[i])[:5-len(eligible)]
        if len(eligible) < 5:
            raise ValueError('The rotation cannot fill five players within the minute limit.')
        def priority(i):
            deficit = planned[i] * (minute + 1) / duration - played[i]
            return deficit - (12 if sit_until[i] > minute else 0)
        active = sorted(eligible, key=priority, reverse=True)[:5]
        for i in active:
            played[i] += 1
            susceptibility = .55 + rim_share(players[i]) * .3
            if players[i]['position'] in ('PF', 'C'):
                susceptibility = 1.0
            rate = per36(players[i], 'pf', 2.8) / 36
            chance = rate * (1 + (pressure - 1) * susceptibility)
            if rng.random() < clamp(chance, 0, .35):
                fouls[i] = min(6, fouls[i] + 1)
                # Coach protects players with 2 early fouls, 3 before halftime,
                # or 4 before the fourth. These are coaching estimates.
                if fouls[i] >= 5 and minute < 40:
                    sit_until[i] = min(42, minute + 7)
                elif fouls[i] >= 4 and minute < 36:
                    sit_until[i] = min(36, minute + 6)
                elif fouls[i] >= 3 and minute < 24:
                    sit_until[i] = min(24, minute + 5)
                elif fouls[i] >= 2 and minute < 12:
                    sit_until[i] = 12
    return played, fouls
