import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engine
import offense
import physical
from test_playoffs import series


def fixture():
    return json.loads(Path(__file__).with_name('physical_series_fixture.json').read_text(encoding='utf-8'))


class PhysicalOffenseTests(unittest.TestCase):
    def test_19_saved_replay_is_unchanged(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='1.9')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         'f77fc8414908b5981b088d32014a5703c7056727db003cd1446cebc86114636a')

    def test_listed_bios_and_missing_data_are_neutral_not_guessed(self):
        p=series()['high']['roster'][0];p['name']='Devin Booker'
        physical.attach([p]);self.assertEqual(p['profile']['height_inches'],77)
        p['profile']['height_inches']=79
        physical.attach([p]);self.assertEqual(p['profile']['height_inches'],79)
        tiny=series()['high']['roster'][0];tiny['name']='Tiny Archibald'
        physical.attach([tiny]);self.assertEqual(tiny['profile']['height_inches'],73)
        unknown=series()['low']['roster']
        result=physical.matchup(p,unknown,[35]*5+[13]*5,.5)
        self.assertEqual(result['opportunity'],1)
        self.assertEqual(result['three_bonus'],0)

    def test_strength_and_release_advantages_are_bounded_and_help_matters(self):
        s=fixture();attack=s['low']['roster'];defenders=s['high']['roster']
        barkley=next(p for p in attack if p['name']=='Charles Barkley')
        booker=next(p for p in attack if p['name']=='Devin Booker')
        minutes=[35]*5+[13]*5
        b=physical.matchup(barkley,defenders,minutes,0)
        self.assertGreater(b['strength_edge'],.1)
        self.assertGreater(b['two_bonus'],0)
        self.assertLess(physical.matchup(barkley,defenders,minutes,1)['two_bonus'],b['two_bonus'])
        shooter=physical.matchup(booker,defenders,minutes,0)
        self.assertGreater(shooter['height_edge'],0)
        self.assertGreater(shooter['three_bonus'],0)
        self.assertLessEqual(shooter['three_bonus'],.018)

    def test_duplicate_names_resolve_by_season_and_repair_legacy_automatic_values(self):
        p=series()['high']['roster'][0]
        p.update(name='Patrick Ewing',year='1989-90')
        p['profile'].update(height_inches=80,weight_lbs=235,
                            physical_source='NBA Stats PlayerIndex; season=2025-26, historical=1; 2026-12-01')
        physical.attach([p])
        self.assertEqual(p['profile']['physical_nba_id'],121)
        self.assertEqual((p['profile']['height_inches'],p['profile']['weight_lbs']),(84,255))
        junior=copy.deepcopy(p);junior['year']='2010-11'
        physical.attach([junior])
        self.assertEqual(junior['profile']['physical_nba_id'],201607)
        self.assertEqual((junior['profile']['height_inches'],junior['profile']['weight_lbs']),(80,235))
        manual=copy.deepcopy(p);manual['profile'].update(height_inches=85,weight_lbs=260)
        physical.attach([manual])
        self.assertEqual((manual['profile']['height_inches'],manual['profile']['weight_lbs']),(85,260))
        larry=copy.deepcopy(p);larry.update(name='Larry Johnson',year='1992-93')
        larry['profile'].update(height_inches=75,weight_lbs=205)
        physical.attach([larry])
        self.assertEqual(larry['profile']['physical_nba_id'],913)
        self.assertEqual((larry['profile']['height_inches'],larry['profile']['weight_lbs']),(79,235))

    def test_overlapping_identity_candidates_are_neutral_instead_of_arbitrarily_selected(self):
        p=series()['high']['roster'][0]
        p.update(name='Eddie Johnson',year='1982-83')
        physical.attach([p])
        self.assertNotIn('height_inches',p['profile'])
        self.assertNotIn('physical_nba_id',p['profile'])

    def test_attempts_do_not_inflate_when_player_misses(self):
        players=series()['high']['roster']
        context=dict(minutes=[35]*5+[13]*5,fouls=[2]*10,free_throws=1,interior=.2,
            duels=[dict(outside=.2,post=.2,post_exposure=.4) for _ in players],
            physical=[dict(two_bonus=0,three_bonus=0,opportunity=1) for _ in players],
            three_adjustments=[0]*10,motion_volume=[1]*10,motion_system=[0]*10,perimeter=[.2]*10)
        boxes=[]
        for outcome in (False,True):
            with patch.object(offense,'conditioned_makes',side_effect=lambda rng,events,score:[outcome]*len(events)):
                boxes.append(offense.make_box(random.Random(5),players,110,context,engine.offensive_roles(players)))
        self.assertNotEqual(sum(r['pts'] for r in boxes[0]),sum(r['pts'] for r in boxes[1]))
        for cold,hot in zip(*boxes):
            for k in ('fga','tpa','fta'):self.assertEqual(cold[k],hot[k])

    def test_size_advantage_shifts_touches_and_preserves_every_boxscore_identity(self):
        actual=fixture();neutral=copy.deepcopy(actual)
        for key in ('high','low'):
            for p in neutral[key]['roster']:
                p['profile'].pop('height_inches',None);p['profile'].pop('weight_lbs',None)
        totals=[]
        for s in (actual,neutral):
            rows={name:dict(fga=0,quality=0,three_quality=0) for name in ('Charles Barkley','Devin Booker')}
            for i in range(250):
                game=engine.simulate(s,1,'physical-regression-'+str(i))
                for side,box in enumerate(game['boxes']):
                    self.assertEqual(sum(r['pts'] for r in box),game['scores'][side])
                    self.assertEqual(sum(r['min'] for r in box),265 if game['ot'] else 240)
                    for r in box:
                        self.assertEqual(r['pts'],2*r['fgm']+r['tpm']+r['ftm'])
                        self.assertLessEqual(r['tpm'],r['tpa']);self.assertLessEqual(r['fgm'],r['fga'])
                        self.assertLessEqual(r['tpa'],r['fga']);self.assertLessEqual(r['ftm'],r['fta'])
                        self.assertLessEqual(r['min'],40 if game['ot'] else 36)
                        if r['name'] in rows:
                            t=rows[r['name']];t['fga']+=r['fga'];t['quality']+=r['matchup_two_pct'];t['three_quality']+=r['matchup_three_pct']
            totals.append(rows)
        self.assertGreater(totals[0]['Charles Barkley']['fga'],totals[1]['Charles Barkley']['fga']*1.03)
        self.assertGreater(totals[0]['Charles Barkley']['quality'],totals[1]['Charles Barkley']['quality'])
        self.assertGreater(totals[0]['Devin Booker']['three_quality'],totals[1]['Devin Booker']['three_quality'])

    def test_conditioned_shots_remain_random_and_sum_to_score(self):
        events=[(0,2,.5)]*30+[(1,3,.4)]*20+[(1,1,.8)]*20
        outcomes=set()
        for i in range(30):
            made=offense.conditioned_makes(random.Random(i),events,70)
            self.assertEqual(sum(e[1] for e,m in zip(events,made) if m),70)
            outcomes.add(tuple(made))
        self.assertGreater(len(outcomes),20)


if __name__=='__main__':unittest.main()
