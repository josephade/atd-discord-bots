import copy
import hashlib
import json
import random
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engine
import modern
import spacing
from test_matchups import roster
from test_playoffs import series

FIXTURES={p['name']:p for p in json.loads(Path(__file__).with_name('spacing_season_fixtures.json').read_text())}


def contexts(players,defenders):
    outside=[spacing.coverage(p,defenders,modern.ROTATION) for p in players]
    return dict(minutes=modern.ROTATION, fouls=[2]*10, free_throws=1,
                interior=spacing.stretched_interior(defenders,modern.ROTATION,players,modern.ROTATION),
                perimeter=[x[0] for x in outside],three_adjustments=[x[1] for x in outside])


class SpacingTests(unittest.TestCase):
    def test_saved_16_replay_is_unchanged(self):
        game=engine.simulate(series(),1,'legacy-audit-fixture',version='1.6')
        self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),
                         'b6ddfde15f16c3744876f7fc3d85edb1a71d157482e644b484669f6a9172f2fa')

    def test_towns_outside_matchup_differs_from_switchable_big(self):
        attackers=roster('A');attackers[4]=copy.deepcopy(FIXTURES['Karl Anthony Towns'])
        defenders=roster('D');defenders[4]=copy.deepcopy(FIXTURES['Moses Malone'])
        modern.attach(defenders)
        slow=contexts(attackers,defenders)
        self.assertGreater(slow['three_adjustments'][4],0)
        defenders[4]['profile']['switch_defense']=1.0
        mobile=contexts(attackers,defenders)
        self.assertLess(mobile['three_adjustments'][4],0)
        percentages=[]
        cold_games=[]
        for context in (slow,mobile):
            makes=attempts=cold=0
            for seed in range(2500):
                box=engine.make_box(random.Random(seed),attackers,110,False,matchup=context,
                                    modern_era=True,spacing_era=True)
                kat=box[4];makes+=kat['tpm'];attempts+=kat['tpa']
                cold+=kat['tpa']>=4 and kat['tpm']/kat['tpa']<=.25
            percentages.append(makes/attempts);cold_games.append(cold)
        self.assertGreater(percentages[0],.36)
        self.assertGreater(percentages[0],percentages[1]+.025)
        self.assertGreater(cold_games[0],0)  # A favourable matchup is not immunity to a bad night.

    def test_stretch_big_draws_rim_protection_out_and_non_shooter_does_not(self):
        defenders=roster('D');defenders[4]['profile']['blk']=3.5
        attackers=roster('A')
        for p in attackers[3:5]:p['profile'].update(tpa=0,three_share=0,ft_pct=.6)
        neutral=spacing.stretched_interior(defenders,modern.ROTATION,attackers,modern.ROTATION)
        attackers[4]=copy.deepcopy(FIXTURES['Karl Anthony Towns'])
        stretched=spacing.stretched_interior(defenders,modern.ROTATION,attackers,modern.ROTATION)
        self.assertLess(stretched,neutral*.9)
        attackers[9]=attackers[4];attackers[4]=copy.deepcopy(roster()[4])
        attackers[4]['profile'].update(tpa=0,three_share=0,ft_pct=.6)
        self.assertLess(spacing.stretched_interior(defenders,modern.ROTATION,attackers,modern.ROTATION),neutral)

    def test_switchable_big_scouting_is_explicit_and_year_limited(self):
        p=roster()[4];p.update(name='Bam Adebayo',year='2020-21')
        spacing.attach([p])
        self.assertGreater(spacing.outside_quality(p),.8)
        p['profile']['switch_defense']=.2
        spacing.attach([p]);self.assertEqual(spacing.outside_quality(p),.2)
        p['profile'].pop('switch_defense');p['year']='2017-18'
        spacing.attach([p]);self.assertNotIn('switch_defense',p['profile'])

    def test_porter_assists_follow_rate_without_forced_team_total(self):
        players=roster();players[2]=copy.deepcopy(FIXTURES['Michael Porter Jr'])
        players[0]['profile'].update(ast=10,min=36)
        box=[dict(min=m,fgm=5) for m in modern.ROTATION]
        totals=[0]*10;peak=0
        for seed in range(4000):
            assists=spacing.assists(random.Random(seed),players,box,[0]*10)
            self.assertLessEqual(sum(assists),50)
            for i,n in enumerate(assists):
                totals[i]+=n
                self.assertLessEqual(n,45)
            peak=max(peak,assists[2])
        self.assertLess(peak,9)
        self.assertGreater(totals[2]/4000,2)
        self.assertLess(totals[2]/4000,4)
        self.assertGreater(totals[0],totals[2]*2)
        no_creation=copy.deepcopy(players)
        for p in no_creation:p['profile']['ast']=0
        self.assertEqual(spacing.assists(random.Random(1),no_creation,box,[0]*10),[0]*10)

    def test_threes_keep_makes_and_shooters_do_not_get_second_scoring_budget(self):
        inside=roster()
        for p in inside:p['profile'].update(tpa=0,three_share=0,ft_pct=.6)
        outside=copy.deepcopy(inside)
        outside[1]['profile'].update(tpa=7,three_share=.5,three_pct=.4)
        totals=[]
        for players in (inside,outside):
            points=makes=attempts=0
            for seed in range(2000):
                context=contexts(players,roster('D'))
                box=engine.make_box(random.Random(seed),players,110,False,matchup=context,
                                    modern_era=True,spacing_era=True)
                row=box[1];points+=row['pts'];makes+=row['tpm'];attempts+=row['tpa']
                self.assertEqual(sum(p['pts'] for p in box),110)
                for p in box:self.assertEqual(p['pts'],2*p['fgm']+p['tpm']+p['ftm'])
            totals.append(points/2000)
            if attempts:self.assertGreater(makes/attempts,.35)
        self.assertLess(abs(totals[0]-totals[1]),1.2)


if __name__=='__main__':unittest.main()
