import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adp_impact
import defense
import engine
import modern
import spacing
import tendencies
from test_matchups import roster
from test_playoffs import series


def matchup():
    s=json.loads(Path(__file__).with_name('defense_series_fixture.json').read_text())
    for key in ('high','low'):
        players=s[key]['roster']
        modern.attach(players);spacing.attach(players);tendencies.attach(players);adp_impact.attach(players)
    return s


class DefenseTests(unittest.TestCase):
    def test_saved_18_replay_is_unchanged(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='1.8')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         'b0304fb59f292a448a3a6f32099db7d6e2f123a503c5ebd315cfc9f3c3753520')

    def test_elite_matchups_reduce_scoring_and_efficiency_over_many_games(self):
        strong=matchup();neutral=copy.deepcopy(strong)
        for p in neutral['high']['roster']:
            p['profile'].update(perimeter_defense=0,post_defense=0,blk=.4,stl=.7)
            p['profile'].pop('defensive_honor',None)
        stats=[]
        for s in (strong,neutral):
            totals={name:{k:0 for k in ('pts','fgm','fga','tpm','tpa','blk','min')} for name in ('Anthony Edwards','Dwight Howard')}
            turnovers=[0,0]
            for i in range(900):
                g=engine.simulate(s,1,'duel-test-'+str(i))
                for side in (0,1):
                    turnovers[side]+=sum(r['tov'] for r in g['boxes'][side])
                    self.assertLessEqual(sum(r['stl'] for r in g['boxes'][side]),sum(r['tov'] for r in g['boxes'][1-side]))
                    self.assertLessEqual(sum(r['blk'] for r in g['boxes'][side]),sum(r['fga']-r['fgm'] for r in g['boxes'][1-side]))
                for row in g['boxes'][1]:
                    if row['name'] in totals:
                        for k in totals[row['name']]:totals[row['name']][k]+=row[k]
            stats.append((totals,turnovers))
        for name in ('Anthony Edwards','Dwight Howard'):
            elite,ordinary=(x[0][name] for x in stats)
            self.assertLess(elite['fgm']/elite['fga'],ordinary['fgm']/ordinary['fga']-.04)
            self.assertLess(elite['pts']/900,ordinary['pts']/900-1.5)
        ant=stats[0][0]['Anthony Edwards']
        self.assertLess(ant['tpm']/ant['tpa'],.37)
        dwight=stats[0][0]['Dwight Howard']
        self.assertGreater(dwight['blk']/900,1.5)
        self.assertLess(dwight['blk']/900,3)
        self.assertTrue(all(10<t/900<18 for t in stats[0][1]))

    def test_shared_offensive_roles_reduce_turnovers_and_pressure_still_matters(self):
        players=roster()
        for p in players:p['profile'].update(fga=20,fta=6,ast=7,tov=4)
        small=[dict(fga=5,fta=2) for _ in players]
        large=[dict(fga=15,fta=6) for _ in players]
        no_pressure=[dict(outside=0,post=0,post_exposure=0) for _ in players]
        strong=[dict(outside=1,post=0,post_exposure=0) for _ in players]
        _,small_means=defense.turnovers(random.Random(1),players,small,[2]*10,no_pressure)
        _,large_means=defense.turnovers(random.Random(1),players,large,[6]*10,no_pressure)
        _,pressured=defense.turnovers(random.Random(1),players,large,[6]*10,strong)
        self.assertLess(sum(small_means),sum(large_means)*.5)
        self.assertGreater(sum(pressured),sum(large_means)*1.15)

    def test_individual_jrue_and_ben_assignments_matter_with_other_teammates_unchanged(self):
        actual=matchup();weak_sg=copy.deepcopy(actual);weak_c=copy.deepcopy(actual)
        weak_sg['high']['roster'][1]['profile']['perimeter_defense']=0
        weak_c['high']['roster'][4]['profile'].update(post_defense=0,blk=.4)
        results=[]
        for s in (actual,weak_sg,weak_c):
            rows={name:dict(pts=0,fgm=0,fga=0) for name in ('Anthony Edwards','Dwight Howard')}
            for i in range(500):
                g=engine.simulate(s,1,'individual-matchup-'+str(i))
                for p in g['boxes'][1]:
                    if p['name'] in rows:
                        for k in rows[p['name']]:rows[p['name']][k]+=p[k]
            results.append(rows)
        ant=results[0]['Anthony Edwards'];weak=results[1]['Anthony Edwards']
        self.assertLess(ant['pts']/500,weak['pts']/500-3)
        self.assertLess(ant['fgm']/ant['fga'],weak['fgm']/weak['fga']-.03)
        dwight=results[0]['Dwight Howard'];weak=results[2]['Dwight Howard']
        self.assertLess(dwight['pts']/500,weak['pts']/500-1.5)
        self.assertLess(dwight['fgm']/dwight['fga'],weak['fgm']/weak['fga']-.03)

    def test_stocks_follow_minutes_rates_and_available_opportunities(self):
        players=roster();opponents=roster('O')
        players[4]['profile'].update(blk=2.4,min=37.6)
        box=[dict(min=35 if i<5 else 13) for i in range(10)]
        other=[dict(min=24,fgm=4,fga=9,tov=1) for _ in range(10)]
        full=short=0
        for i in range(1000):
            steals,blocks=defense.stocks(random.Random(i),players,copy.deepcopy(box),opponents,other)
            full+=blocks[4]
            self.assertLessEqual(sum(steals),10);self.assertLessEqual(sum(blocks),50)
            fewer=copy.deepcopy(box);fewer[4]['min']=10
            short+=defense.stocks(random.Random(i),players,fewer,opponents,other)[1][4]
        self.assertGreater(full,short*2)
        for row in other:row.update(fgm=9,tov=0)
        stl,blk=defense.stocks(random.Random(1),players,copy.deepcopy(box),opponents,other)
        self.assertEqual(sum(stl),0);self.assertEqual(sum(blk),0)

    def test_defence_changes_score_environment_without_changing_odds_or_winner(self):
        s=matchup()
        for i in range(100):
            old=engine.simulate(s,1,str(i),version='1.8')
            new=engine.simulate(s,1,str(i))
            for key in ('winner','roll','odds_high','ot'):self.assertEqual(old[key],new[key])
            self.assertEqual(old['scores'][0]-old['scores'][1],new['scores'][0]-new['scores'][1])
            # 3.0+ sets the score from roster talent; elite defenses still cut it.
            self.assertGreater(new['defense_score_adjustment'],0)
            for side in (0,1):
                self.assertEqual(sum(new['quarters'][side]),new['scores'][side])
                self.assertEqual(sum(r['pts'] for r in new['boxes'][side]),new['scores'][side])
                self.assertLessEqual(max(r['min'] for r in new['boxes'][side]),40 if new['ot'] else 36)


if __name__=='__main__':unittest.main()
