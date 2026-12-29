import copy
import hashlib
import json
from pathlib import Path
import statistics
import unittest

import engine
import matchups
from test_playoffs import roster, series


class UsageFoulTests(unittest.TestCase):
    def test_22_seeded_replay_stays_frozen(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='2.2')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         '26bb75131eae14e7f183ad990cf44d6f9be40095ee1e3859474d57baea147a42')

    def test_foul_pressure_uses_shot_mix_not_ten_old_usage_roles(self):
        players=roster();minutes=[35]*5+[13]*5
        for p in players:p['profile'].update(fga=15,fta=5,rim_share=.4)
        baseline=matchups.rim_pressure_index(players,minutes)
        self.assertAlmostEqual(baseline,24)
        for p in players:p['profile']['fga']*=2
        self.assertAlmostEqual(matchups.rim_pressure_index(players,minutes),baseline)
        for p in players:p['profile']['rim_share']=.65
        high=matchups.rim_pressure_index(players,minutes)
        for p in players:p['profile']['rim_share']=.15
        self.assertGreater(high,matchups.rim_pressure_index(players,minutes)*2)

    def test_sga_leads_usage_and_ewing_is_not_starved_by_inflated_foul_pressure(self):
        s=json.loads(Path(__file__).with_name('usage_fouls_series_fixture.json').read_text(encoding='utf-8'))
        results=[]
        for version in ('2.2',engine.VERSION):
            totals={n:{k:[] for k in ('pts','fga','min','pf')} for n in ('Shai Gilgeous-Alexander','Patrick Ewing','George Hill')}
            for i in range(300):
                g=engine.simulate(s,1,'foul-index-'+str(i),version=version)
                for side,box in enumerate(g['boxes']):
                    self.assertEqual(sum(r['pts'] for r in box),g['scores'][side])
                    self.assertEqual(sum(r['min'] for r in box),265 if g['ot'] else 240)
                    self.assertLessEqual(max(r['min'] for r in box),(40 if g['ot'] else 36) if version==engine.VERSION else 37)
                    for r in box:
                        if r['name'] in totals:
                            for k in totals[r['name']]:totals[r['name']][k].append(r[k])
            results.append({n:{k:statistics.mean(a) for k,a in row.items()} for n,row in totals.items()})
        old,new=results
        self.assertLess(new['Patrick Ewing']['pf'],old['Patrick Ewing']['pf']-1)
        self.assertGreater(new['Patrick Ewing']['min'],old['Patrick Ewing']['min']+3)
        self.assertTrue(2.5<new['Patrick Ewing']['pf']<4)
        self.assertGreater(new['Patrick Ewing']['fga'],new['George Hill']['fga']*1.12)
        self.assertGreater(new['Patrick Ewing']['pts'],new['George Hill']['pts'])
        # 3.0+ keeps role players' modest usage; SGA still far out-shoots Hill.
        self.assertGreater(new['Shai Gilgeous-Alexander']['fga'],new['George Hill']['fga']*1.6)


if __name__=='__main__':unittest.main()
