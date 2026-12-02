import copy
import hashlib
import json
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import engine
import matchups
import modern
from test_matchups import roster
from test_playoffs import series

FIXTURES={p['name']:p for p in json.loads(Path(__file__).with_name('modern_season_fixtures.json').read_text())}


def context(players, defense=None):
    return dict(minutes=modern.ROTATION, fouls=[2]*10, interior=0, free_throws=1,
                perimeter=defense or [0]*10)


class ModernTests(unittest.TestCase):
    def test_saved_15_replay_is_unchanged(self):
        game=engine.simulate(series(),1,'legacy-audit-fixture',version='1.5')
        self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),
                         '631f27458ab69ebcb23eacd8ee04110c4da752ff41e37d40e88c424462c1859c')

    def test_dumars_projection_and_hayward_bench_volume(self):
        players=roster()
        players[1]=copy.deepcopy(FIXTURES['Joe Dumars'])
        players[7]=copy.deepcopy(FIXTURES['Gordon Hayward'])
        rates=[modern.shooting(players[i])[0] for i in (1,7)]
        self.assertGreater(rates[0],4)
        self.assertGreaterEqual(rates[1],5.1*36/34.5)
        attempts=[0,0]
        for seed in range(1200):
            box=engine.make_box(random.Random(seed),players,110,False,matchup=context(players),modern_era=True)
            for j,i in enumerate((1,7)):
                attempts[j]+=box[i]['tpa']
            self.assertEqual(sum(p['pts'] for p in box),110)
        self.assertGreater(attempts[0]/1200,4)
        self.assertGreater(attempts[1]/1200,1.8)

    def test_non_shooters_are_not_made_into_volume_shooters(self):
        p=roster()[4]
        p['profile'].update(tpa=0,three_share=0,ft_pct=.55)
        self.assertEqual(modern.shooting(p)[0],0)
        p['profile'].update(ft_pct=.8,tpa=0)
        self.assertEqual(modern.shooting(p)[0],0)

    def test_honors_recognize_west_without_steals_data_and_preserve_manual(self):
        west=copy.deepcopy(FIXTURES['Jerry West'])
        modern.attach([west])
        self.assertEqual(west['profile']['defensive_honor'],1)
        self.assertGreater(modern.defensive_quality(west),.9)
        west['year']='1965-66';west['profile'].pop('defensive_honor')
        modern.attach([west])
        self.assertEqual(west['profile']['defensive_honor_season'],'1968-69')
        self.assertLess(modern.defensive_quality(west),1)
        west['profile']['perimeter_defense']=.2
        self.assertEqual(modern.defensive_quality(west),.2)
        unknown=roster()[0];unknown['year']=''
        modern.attach([unknown])
        self.assertNotIn('defensive_honor',unknown['profile'])

    def test_west_moncrief_reduce_cade_efficiency_and_increase_turnovers(self):
        attackers=roster('A');attackers[0]=copy.deepcopy(FIXTURES['Cade Cunningham'])
        weak=roster('D')
        for p in weak:p['profile']['stl']=1
        elite=copy.deepcopy(weak)
        elite[0]=copy.deepcopy(FIXTURES['Jerry West'])
        elite[1]=copy.deepcopy(FIXTURES['Sidney Moncrief'])
        modern.attach(elite)
        stats=[]
        for defenders in (weak,elite):
            defense=[modern.perimeter_resistance(p,defenders,modern.ROTATION) for p in attackers]
            fgm=fga=tov=0
            for seed in range(1600):
                box=engine.make_box(random.Random(seed),attackers,110,False,
                                    matchup=context(attackers,defense),modern_era=True)
                fgm+=box[0]['fgm'];fga+=box[0]['fga'];tov+=box[0]['tov']
            stats.append((fgm/fga,tov/1600))
        self.assertLess(stats[1][0],stats[0][0]-.02)
        self.assertGreater(stats[1][1],stats[0][1]+.5)
        reduced=[0]*10
        self.assertEqual(modern.perimeter_resistance(attackers[0],elite,reduced),0)

    def test_minutes_cap_including_overtime_and_foul_trouble(self):
        players=roster()
        players[4]['profile']['pf']=4.8
        for ot in (False,True):
            planned=[m+(5 if ot and i>=5 else 0) for i,m in enumerate(modern.ROTATION)]
            for seed in range(500):
                minutes,fouls=matchups.rotation(random.Random(seed),players,planned,36,ot,minute_cap=37)
                self.assertEqual(sum(minutes),265 if ot else 240)
                self.assertLessEqual(max(minutes),37)
                self.assertGreaterEqual(sum(minutes[5:]),80 if ot else 55)


if __name__=='__main__':unittest.main()
