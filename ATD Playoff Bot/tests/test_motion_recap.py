import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engine
import modern
import rebounding
import render
import series_recap
import spacing
import tendencies
from test_matchups import roster
from test_playoffs import series

FIXTURES={p['name']:p for p in json.loads(Path(__file__).with_name('motion_season_fixtures.json').read_text())}


class MotionRecapTests(unittest.TestCase):
    def test_saved_17_replay_unchanged(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='1.7')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         'ea884839916b5b07da77ff09308309dcb98f7aa0df2e4b57bccb7339fc729028')

    def test_mcadoo_and_barry_have_explicit_36_percent_volume_projections(self):
        bob=copy.deepcopy(FIXTURES['Bob Mcadoo'])
        barry=roster()[2];barry['name']='Rick Barry'
        tendencies.attach([bob,barry])
        self.assertEqual(tendencies.shooting(bob),(5,.36))
        self.assertEqual(tendencies.shooting(barry),(5.5,.36))
        defenders=roster('D')
        self.assertGreater(tendencies.motion_coverage(bob,defenders,modern.ROTATION)[1],
                           spacing.coverage(bob,defenders,modern.ROTATION)[1])
        bob['profile'].update(projected_tpa36=4,projected_three_pct=.35)
        tendencies.attach([bob]);self.assertEqual(tendencies.shooting(bob),(4,.35))
        s=series();s['high']['roster'][3]=copy.deepcopy(FIXTURES['Bob Mcadoo'])
        tendencies.attach(s['high']['roster'])
        attempts=makes=0
        for i in range(500):
            g=engine.simulate(s,1,'bob-'+str(i));row=g['boxes'][0][3]
            attempts+=row['tpa'];makes+=row['tpm']
        self.assertGreater(attempts/500,3)
        self.assertGreater(makes/attempts,.30)
        self.assertLess(makes/attempts,.41)

    def test_motion_needs_navigation_and_coordinated_help_not_one_good_guard(self):
        ray=copy.deepcopy(FIXTURES['Ray Allen']);tendencies.attach([ray])
        defenders=roster();defenders[1]=copy.deepcopy(FIXTURES['Shai Gilgeous-Alexander'])
        old=spacing.coverage(ray,defenders,modern.ROTATION)
        weak=tendencies.motion_coverage(ray,defenders,modern.ROTATION)
        self.assertGreater(weak[1],old[1])
        for p in defenders:p['profile']['perimeter_defense']=1.1
        strong=tendencies.motion_coverage(ray,defenders,modern.ROTATION)
        self.assertGreater(strong[2],weak[2])
        self.assertLess(strong[1],weak[1]-.025)
        self.assertLess(strong[3],weak[3])
        ray['profile']['motion_shooter']=False
        self.assertEqual(tendencies.motion_coverage(ray,defenders,modern.ROTATION)[:2],spacing.coverage(ray,defenders,modern.ROTATION))

    def test_rebound_specialists_remain_consistent_and_cannot_create_extra_boards(self):
        players=[roster('A'),roster('B')]
        players[0][4]=copy.deepcopy(FIXTURES['Patrick Ewing'])
        totals=[]
        for i in range(600):
            boxes=[[dict(min=m,fgm=4,fga=9,oreb=0,dreb=0) for m in modern.ROTATION] for _ in (0,1)]
            rebounding.resolve(random.Random(i),boxes,players)
            total=sum(r['oreb']+r['dreb'] for b in boxes for r in b)
            self.assertLessEqual(total,100)
            self.assertGreaterEqual(total,94)
            totals.append(boxes[0][4]['oreb']+boxes[0][4]['dreb'])
        self.assertGreater(sum(totals)/600,8)
        self.assertLess(max(totals)-min(totals),11)
        for count in range(70):
            result=rebounding.balanced(random.Random(count),count,[1,3,7,0])
            self.assertEqual(sum(result),count);self.assertEqual(result[-1],0)

    def test_recap_describes_results_without_inventing_defensive_clamp(self):
        s=series();s['low']['roster'][1]=copy.deepcopy(FIXTURES['Ray Allen'])
        s['high']['roster'][1]=copy.deepcopy(FIXTURES['Shai Gilgeous-Alexander'])
        games=[engine.simulate(s,i+1,'notes-'+str(i)) for i in range(3)]
        for g in games:
            g['boxes'][1][1].update(tpm=1,tpa=4)
        notes=series_recap.notes(s,games)
        combined=' '.join(title+' '+body for title,body in notes)
        self.assertIn('Ray Allen',combined);self.assertIn('25.0%',combined)
        self.assertIn('Shai Gilgeous-Alexander',combined)
        self.assertNotIn('clamped',combined.lower())
        self.assertIn('season rate at those minutes',combined)
        self.assertEqual(notes,series_recap.notes(s,games))
        # Rendering a recap never edits saved totals or rosters.
        saved=copy.deepcopy(games);render.stats_card(s,games)
        self.assertEqual(saved,games)


if __name__=='__main__':unittest.main()
