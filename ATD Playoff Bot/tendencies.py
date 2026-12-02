"""Engine 1.8: labelled shooting projections and coordinated motion coverage."""
import historical
import matchups
import modern
import spacing

_MOTION = {
    'rayallen': 'https://www.nba.com/celtics/news/sidebar/012011-secrets-of-trade-ray-allen.html',
    'reggiemiller': 'https://www.nba.com/news/history-top-moments-reggie-miller-clutch-vs-chicago-1998',
    'stephencurry': 'https://www.nba.com/warriors/news/warriors-basketball-101-motion-offense-revolves-around-stephen-currys-organized-chaos-20260127',
    'klaythompson': 'https://www.nba.com/nuggets/news/film-study-look-at-new-wrinkle-denvers-defense',
}
# Commissioner-style scouting estimates (0-1) of scoring craft in the post:
# footwork, counters, touch. Box scores cannot measure this. Edit freely, or
# set post_skill on a profile to override one player.
_POST_SKILL = {
    'hakeemolajuwon': 1.0, 'kevinmchale': 1.0,
    'kareemabduljabbar': .95, 'nikolajokic': .95,
    'timduncan': .85, 'joelembiid': .85, 'dirknowitzki': .85,
    'shaquilleoneal': .80, 'charlesbarkley': .80, 'paugasol': .80, 'yaoming': .80,
    'bernardking': .80, 'adriandantley': .80, 'kevindurant': .80,
    'patrickewing': .75, 'karlmalone': .75, 'kevingarnett': .75, 'aljefferson': .75,
    'zachrandolph': .75, 'lamarcusaldridge': .75, 'bobmcadoo': .75, 'wiltchamberlain': .75,
    'boblanier': .75, 'carmeloanthony': .75, 'alperensengun': .75,
    'davidrobinson': .70, 'arvydassabonis': .70, 'anthonydavis': .70, 'jacksikma': .70,
    'markaguirre': .70,
    'chriswebber': .65, 'eltonbrand': .65, 'demarcuscousins': .65, 'giannisantetokounmpo': .65,
    'karlanthonytowns': .65,
    'mosesmalone': .60, 'artisgilmore': .60, 'robertparish': .60, 'braddaugherty': .60,
    'riksmits': .60, 'amarestoudemire': .60,
}
_PROJECTIONS = {'bobmcadoo': (5.0,.36), 'rickbarry': (5.5,.36)}


def attach(players):
    for player in players:
        key=historical.normalized(player['name']);p=player['profile']
        if key in _MOTION and 'motion_shooter' not in p:
            p.update(motion_shooter=True,motion_source=_MOTION[key])
        if key in _POST_SKILL and 'post_skill' not in p:
            p.update(post_skill=_POST_SKILL[key],post_skill_source='Scouting estimate, not a measured statistic')
        if key in _PROJECTIONS and 'projected_tpa36' not in p:
            volume,pct=_PROJECTIONS[key]
            p.update(projected_tpa36=volume,projected_three_pct=pct,
                     projection_source='Commissioner modern-era projection, 2026-12-01')
    return players


def post_skill(player):
    return matchups.clamp(player['profile'].get('post_skill',0),0,1)


def shooting(player):
    p=player['profile']
    if 'projected_tpa36' in p and 'projected_three_pct' in p:
        return matchups.clamp(p['projected_tpa36'],0,15),matchups.clamp(p['projected_three_pct'],0,.6)
    return modern.shooting(player)


def motion_coverage(player,defenders,minutes):
    resistance,delta=spacing.coverage(player,defenders,minutes)
    primary={'PG':0,'SG':1,'SF':2,'PF':3,'C':4}[player['position']]
    volume,pct=shooting(player)
    if primary in (3,4) and volume>=3 and pct>=.30:
        indices=(primary,primary+5)
        direct=sum(spacing.outside_quality(defenders[j])*matchups.impact(defenders[j])*minutes[j]/48 for j in indices)
        helpers=sum(spacing.outside_quality(defenders[j])*minutes[j]/48 for j in (0,1,2))/3
        covered=min(1,sum(minutes[j] for j in indices)/48)
        delta=matchups.clamp(.07*(.55*covered-direct)-.015*helpers,-.065,.035)
    if not player['profile'].get('motion_shooter'):
        return resistance,delta,0.,1.
    navigation=sum(spacing.outside_quality(defenders[j])*minutes[j]/48 for j in (primary,primary+5))
    # A single great defender cannot execute every chase, handoff and switch.
    # Multiple capable supporting defenders and mobile bigs must also cover.
    support=sorted((sum(spacing.outside_quality(defenders[j])*minutes[j]/48 for j in (k,k+5))
                    for k in range(5) if k!=primary),reverse=True)
    coordination=.55*support[0]+.45*support[1]
    system=matchups.clamp(min(navigation,coordination),0,1.2)
    effective=resistance*(.20+.80*min(1,system))
    delta=-.055*effective+.010*(1-min(1,system))
    return effective,delta,system,1+.08*(1-min(1,system))
