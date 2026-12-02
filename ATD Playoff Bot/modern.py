"""Explicit modern-era projections, separate from measured season baselines."""
import json
from pathlib import Path
import historical
from matchups import clamp, per36, impact

ROTATION = [35, 35, 35, 35, 35, 16, 15, 14, 11, 9]
_HONORS = json.loads(Path(__file__).with_name('defensive_honors.json').read_text(encoding='utf-8'))
_INDEX = {year: {historical.normalized(name): tier for name,tier in names.items()}
          for year,names in _HONORS['seasons'].items()}


def attach(players):
    for player in players:
        profile = player['profile']
        if 'perimeter_defense' in profile:
            continue  # Preserve explicit commissioner scouting inputs.
        try:
            year = historical.season(player['year'])
        except ValueError:
            continue  # An estimated/manual baseline may have no exact year.
        key = historical.normalized(player['name'])
        tier = _INDEX.get(year, {}).get(key)
        evidence_year = year
        if tier is None and int(year[:4]) < 1968:
            # Awards only began in 1968-69. Nearby honors are a labelled
            # conservative inference, never an invented pre-1969 award.
            nearby = [(y, names[key]) for y,names in _INDEX.items()
                      if key in names and 0 < int(y[:4])-int(year[:4]) <= 3]
            if nearby:
                evidence_year,tier = min(nearby)
        if tier:
            profile.update(defensive_honor=tier, defensive_honor_season=evidence_year,
                           defensive_honor_source=_HONORS['source'])
    return players


def defensive_quality(player):
    profile = player['profile']
    if 'perimeter_defense' in profile:
        return clamp(profile['perimeter_defense'], 0, 1.2)
    # Steals alone miss positional and denial defence, especially pre-1973.
    steals = clamp((per36(player, 'stl', 1)-1)/2, 0, .7)
    tier = profile.get('defensive_honor')
    honors = 1.0 if tier == 1 else .75 if tier == 2 else 0
    if honors and profile.get('defensive_honor_season') != historical.season(player['year']):
        honors *= .8
    return max(steals, honors)


def perimeter_resistance(player, defenders, minutes):
    pos = player['position']
    primary = {'PG': 0, 'SG': 1, 'SF': 2}.get(pos)
    if primary is None:
        return 0
    # Same-position starter plus same-position reserve; help from the other
    # perimeter defenders. Bench and foul trouble reduce actual coverage.
    qualities = [defensive_quality(p)*impact(p)*m/48 for p,m in zip(defenders,minutes)]
    coverage = qualities[primary]+qualities[primary+5]
    helpers = sum(qualities[j]+qualities[j+5] for j in (0,1,2) if j != primary)/2
    return clamp(.75*coverage+.25*helpers, 0, 1.2)


def handling_exposure(player):
    return clamp((per36(player,'ast',3)+.3*per36(player,'tov',2))/7, .2, 1.3)


def shooting(player):
    """Project 3PA/36, retaining evidence of shooting ability and non-shooters.

    Volume floors are modelling choices, not claims about hypothetical stats.
    No low-era multiplier is applied to observed shooting accuracy.
    """
    p = player['profile']
    original = per36(player, 'tpa', 0)
    share = p.get('three_share', 0)
    if not original and not share and 'ft_pct' not in p:
        return 0, p.get('three_pct', .33)
    attempts = original
    fga = per36(player, 'fga', 14)
    ft = p.get('ft_pct', .70)
    perimeter = player['position'] in ('PG', 'SG', 'SF')
    proven = original >= 1 or (perimeter and ft >= .78 and fga >= 8)
    if proven:
        target_share = .32 if perimeter else .24
        attempts = max(original, min(6.5, target_share*fga))
    # Unknown or tiny-sample old-era percentages get a conservative shooting
    # projection; do not make a 0.1-attempt season an automatic 0% shooter.
    pct = p.get('three_pct', .33)
    if original < 1 and proven:
        pct = .33
    return attempts, clamp(pct, .15, .45)
