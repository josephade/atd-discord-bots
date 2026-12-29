import hashlib
import json
from pathlib import Path
import statistics
import unittest

import engine
import offense
from test_playoffs import series


def fixture():
    return json.loads(Path(__file__).with_name('touches_series_fixture.json').read_text(encoding='utf-8'))


def averages(s,version,games=400):
    rows={}
    for i in range(games):
        g=engine.simulate(s,1+i%7,'touches-'+str(i),version=version)
        for side,box in enumerate(g['boxes']):
            assert sum(r['pts'] for r in box)==g['scores'][side]
            for r in box:
                for k in ('pts','fga'):rows.setdefault(r['name'],{}).setdefault(k,[]).append(r[k])
    return {n:{k:statistics.mean(v) for k,v in r.items()} for n,r in rows.items()}


class TouchTests(unittest.TestCase):
    def test_23_seeded_replay_stays_frozen(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='2.3')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         'b06d39504fef44a6f346d3e71924839f6bbf0638090a98a1cb9438a4e8544e94')

    def test_outcomes_do_not_change_with_the_touch_model(self):
        for i in range(30):
            old,new=(engine.simulate(fixture(),1,str(i),version=v) for v in ('2.3',engine.VERSION))
            for k in ('roll','odds_high','winner','ot'):self.assertEqual(old[k],new[k])
            self.assertEqual(old['scores'][0]-old['scores'][1],new['scores'][0]-new['scores'][1])

    def test_better_scorers_get_the_ball_even_against_elite_defenders(self):
        s=fixture()
        old,new=averages(s,'2.3'),averages(s,engine.VERSION)
        # Howard's raw FGA/36 is higher, and Jordan guards Ginobili.
        self.assertLess(old['Manu Ginobili']['fga'],old['Josh Howard']['fga'])
        # 3.0+ shares shots by season scoring rate; Manu still out-shoots Howard.
        self.assertGreater(new['Manu Ginobili']['fga'],new['Josh Howard']['fga'])
        self.assertGreater(new['Manu Ginobili']['pts'],new['Josh Howard']['pts']+2)
        self.assertGreater(new['Hakeem Olajuwon']['pts'],old['Hakeem Olajuwon']['pts']+2)
        self.assertGreater(new['Hakeem Olajuwon']['pts'],19)
        self.assertGreater(new['Moses Malone']['pts'],old['Moses Malone']['pts']+2.5)
        self.assertTrue(26<new['Michael Jordan']['pts']<34)

    def test_explicit_options_lead_without_starving_other_stars(self):
        s=fixture()
        for p in s['high']['roster']:
            if p['name']=='Cade Cunningham':p['profile']['scoring_priority']=1
            if p['name']=='Manu Ginobili':p['profile']['scoring_priority']=2
        new=averages(s,engine.VERSION)
        cade,manu,hakeem=(new[n]['fga'] for n in ('Cade Cunningham','Manu Ginobili','Hakeem Olajuwon'))
        self.assertGreater(cade,manu*1.1);self.assertLess(cade,23)
        self.assertGreater(manu,hakeem*.9);self.assertGreater(hakeem,13)

    def test_missing_season_data_is_safe(self):
        p=dict(name='x',position='C',profile=dict(pts=0,reb=0,ast=0))
        self.assertGreater(offense.skill_touches(p,True),0)


if __name__=='__main__':unittest.main()
