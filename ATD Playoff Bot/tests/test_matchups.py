import copy
import hashlib
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adp_impact
import engine
import historical
import matchups


def roster(prefix='P'):
    result=engine.validate_roster([dict(name=f'{prefix}{i}',year='2000-01') for i in range(10)])
    for p in result:
        p['profile'].update(min=36,pts=20,reb=6,ast=4,blk=.5,pf=2.5,tov=2,
                            fgm=7,fga=15,tpm=1,tpa=3,fta=5,ftm=4,three_pct=.35,fg_pct=.47)
    return result


class MatchupTests(unittest.TestCase):
    def test_adp_is_bounded_and_unknown_neutral(self):
        p=roster()[0]
        self.assertEqual(matchups.impact(p),1)
        p['profile']['adp']=1.5
        self.assertGreater(matchups.impact(p),1.09)
        self.assertLessEqual(matchups.impact(p),1.12)
        p['profile']['adp']=450
        self.assertGreaterEqual(matchups.impact(p),.95)
        adp_impact.attach([dict(name='Michael Jordan',profile={})])

    def test_source_imports_foul_and_turnover_rates(self):
        rows=[dict(SEASON_ID='2000-01',LEAGUE_ID='00',PTS=20,REB=8,AST=2,PF=4.1,TOV=2.7)]
        profile=historical.profile(rows,'2001')
        self.assertEqual(profile['pf'],4.1)
        self.assertEqual(profile['tov'],2.7)

    def test_foul_prone_big_plays_less_against_rim_pressure(self):
        players=roster()
        players[4]['profile']['pf']=4.8
        stats=[]
        for pressure in (12,40):
            runs=[matchups.rotation(random.Random(i),players,engine.PLAYOFF_ROTATION,pressure,False)
                  for i in range(1000)]
            stats.append((sum(x[0][4] for x in runs)/len(runs),sum(x[1][4] for x in runs)/len(runs)))
            for minutes,fouls in runs:
                self.assertEqual(sum(minutes),240)
                self.assertTrue(all(0<=f<=6 for f in fouls))
                self.assertTrue(all(0<=m<=48 for m in minutes))
        self.assertLess(stats[1][0],stats[0][0]-2)
        self.assertGreater(stats[1][1],stats[0][1]+.6)

    def test_paint_scorer_loses_more_efficiency_than_shooter(self):
        players=roster()
        players[0]['profile']['rim_share']=.8
        players[1]['profile']['rim_share']=.1
        totals=[]
        for defense in (0,1.2):
            points=[0,0];fgm=[0,0];fga=[0,0]
            for seed in range(600):
                context=dict(minutes=engine.PLAYOFF_ROTATION,fouls=[2]*10,interior=defense,free_throws=1)
                box=engine.make_box(random.Random(seed),players,110,False,matchup=context)
                for i in (0,1):
                    points[i]+=box[i]['pts'];fgm[i]+=box[i]['fgm'];fga[i]+=box[i]['fga']
            totals.append((points,[a/b for a,b in zip(fgm,fga)]))
        paint_drop=totals[0][1][0]-totals[1][1][0]
        shooter_drop=totals[0][1][1]-totals[1][1][1]
        self.assertGreater(paint_drop,.05)
        self.assertGreater(paint_drop,shooter_drop*3)
        self.assertLess(totals[1][0][0],totals[0][0][0])

    def test_bench_protection_depends_on_actual_minutes(self):
        players=roster()
        players[3]['profile']['blk']=3
        players[4]['profile']['blk']=4
        full=matchups.interior_defense(players,engine.PLAYOFF_ROTATION)
        reduced=engine.PLAYOFF_ROTATION.copy();reduced[3]=reduced[4]=10
        self.assertLess(matchups.interior_defense(players,reduced),full/2)

    def test_accounting_replay_and_odds_are_preserved(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,
               high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        for seed in range(150):
            game=engine.simulate(s,1,str(seed))
            self.assertEqual(game,engine.simulate(s,1,str(seed)))
            old=engine.simulate(s,1,str(seed),version='1.4')
            for k in ('roll','winner','odds_high','ot'):
                self.assertEqual(game[k],old[k])
            self.assertEqual(game['scores'][0]-game['scores'][1],old['scores'][0]-old['scores'][1])
            for box,score in zip(game['boxes'],game['scores']):
                self.assertEqual(sum(p['min'] for p in box),265 if game['ot'] else 240)
                self.assertEqual(sum(p['pts'] for p in box),score)
                for p in box:
                    self.assertEqual(p['pts'],2*p['fgm']+p['tpm']+p['ftm'])
                    self.assertTrue(p['fga']>=p['fgm']>=p['tpm'])
                    self.assertTrue(p['fga']-p['tpa']>=p['fgm']-p['tpm'])
                    self.assertTrue(p['fta']>=p['ftm'])
                    self.assertLessEqual(p['pf'],6)
                    self.assertEqual(p['reb'],p['oreb']+p['dreb'])


if __name__=='__main__':
    unittest.main()
