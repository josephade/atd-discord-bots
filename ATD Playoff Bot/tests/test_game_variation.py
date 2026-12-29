import copy
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
import unittest

import engine
from store import Store
from test_opportunity import fixture
from test_playoffs import roster, series


class GameVariationTests(unittest.TestCase):
    def test_saved_21_replay_is_frozen(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='2.1')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         'a079ad9deaffd688a08eac7c16b22136e57bbd6ddd1cc6c6e1b524de4a4df8bf')

    def test_primary_can_have_big_games_without_fixed_point_quotas(self):
        s=fixture()
        for p in s['high']['roster']:
            if p['name']=='Charles Barkley':p['profile']['scoring_priority']=1
            if p['name']=='Devin Booker':p['profile']['scoring_priority']=2
        points={n:[] for n in ('Luka Doncic','Charles Barkley','Devin Booker')}
        attempts={n:[] for n in points}
        for i in range(600):
            seed='burst-validation-'+str(i)
            g=engine.simulate(s,1,seed)
            old=engine.simulate(s,1,seed,version='2.1') if i<20 else None
            if old:
                for k in ('roll','odds_high','winner','ot'):self.assertEqual(g[k],old[k])
                self.assertEqual(g['scores'][0]-g['scores'][1],old['scores'][0]-old['scores'][1])
            for side,b in enumerate(g['boxes']):
                self.assertEqual(sum(r['pts'] for r in b),g['scores'][side])
                self.assertEqual(sum(r['min'] for r in b),265 if g['ot'] else 240)
                for r in b:
                    self.assertLessEqual(r['min'],40 if g['ot'] else 36)
                    self.assertEqual(r['pts'],2*r['fgm']+r['tpm']+r['ftm'])
                    self.assertLessEqual(r['fgm'],r['fga'])
                    self.assertLessEqual(r['tpm'],r['tpa'])
                    self.assertLessEqual(r['ftm'],r['fta'])
                    if r['name'] in points:
                        points[r['name']].append(r['pts']);attempts[r['name']].append(r['fga'])
            if i==0:self.assertEqual(g,engine.simulate(s,1,seed))
        for name in ('Luka Doncic','Charles Barkley'):
            values=points[name]
            self.assertGreater(sum(x>=50 for x in values),0)
            self.assertTrue(.05 < sum(x>=40 for x in values)/600 < .35)
            self.assertLess(sum(x>=50 for x in values)/600,.12)
            self.assertGreater(statistics.pstdev(values),6)
            self.assertGreater(statistics.pstdev(attempts[name]),3)
            self.assertGreater(sum(x<25 for x in values),20)
        self.assertGreater(statistics.mean(attempts['Charles Barkley']),statistics.mean(attempts['Devin Booker']))
        self.assertGreater(statistics.mean(points['Charles Barkley']),statistics.mean(points['Devin Booker']))

    def test_role_changes_update_future_inputs_but_not_saved_games(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Store(Path(tmp)/'playoffs.sqlite3');db.create(1,'ATD Test',99)
            for seed in range(1,17):db.save_team(1,seed,f':T{seed}:',f'Team {seed}',99,roster(f'Team {seed}'))
            sid=db.bracket(1,99)[0]['id']
            db.configure(1,sid,99,base=5000,votes_open=False,odds_source='official')
            db.game(1,sid,1,99)
            saved=copy.deepcopy(db.games(1,sid))
            db.set_scoring_priorities(1,1,'Team 1 3','Team 1 1',99)
            self.assertEqual(db.team(1,1)['roster'][3]['profile']['scoring_priority'],1)
            self.assertEqual(db.series(1,sid)['high']['roster'][1]['profile']['scoring_priority'],2)
            self.assertEqual(db.games(1,sid),saved)
            before=db.team(1,1)
            with self.assertRaises(ValueError):db.set_scoring_priorities(1,1,'Wrong team','Team 1 1',99)
            self.assertEqual(db.team(1,1),before)
            db.set_scoring_priorities(1,1,'Team 1 3',None,99)
            self.assertEqual(db.team(1,1)['roster'][3]['profile']['scoring_priority'],1)
            self.assertNotIn('scoring_priority',db.team(1,1)['roster'][1]['profile'])
            self.assertEqual(db.games(1,sid),saved)


if __name__=='__main__':unittest.main()
