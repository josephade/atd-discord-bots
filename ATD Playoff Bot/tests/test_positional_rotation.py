import hashlib
import json
import random
from pathlib import Path
import unittest

import engine
import positional_rotation
import modern
import replay
from test_matchups import roster


class PositionRotationTests(unittest.TestCase):
    def test_all_positions_are_covered_regulation_and_overtime(self):
        players=roster()
        for p in players:p['profile']['pf']=0
        for ot in (False,True):
            duration=53 if ot else 48
            minutes,fouls=positional_rotation.rotation(random.Random(2),players,modern.ROTATION,24,ot)
            self.assertEqual(minutes[:5],[35]*5)
            self.assertEqual(minutes[5:],[duration-35]*5)
            self.assertEqual(sum(minutes),5*duration)

    def test_foul_trouble_is_covered_by_correct_backup(self):
        players=roster();players[4]['profile']['pf']=36
        for seed in range(100):
            minutes,fouls=positional_rotation.rotation(random.Random(seed),players,modern.ROTATION,40,False)
            self.assertTrue(all(m<=37 for m in minutes))
            for pos in range(5):self.assertEqual(minutes[pos]+minutes[pos+5],48)
        self.assertGreater(minutes[9],13)

    def test_saved_game_and_watch_cover_every_position(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        for seed in range(12):
            g=engine.simulate(s,1,str(seed));duration=53 if g['ot'] else 48
            self.assertEqual(g,engine.simulate(s,1,str(seed)))
            for box in g['boxes']:
                for pos in range(5):self.assertEqual(box[pos]['min']+box[pos+5]['min'],duration)
                courts=replay.lineups(random.Random(seed),box,duration)
                for on in courts:
                    self.assertEqual(len(on),5)
                    self.assertEqual({i%5 for i in on},set(range(5)))
                self.assertEqual([sum(i in on for on in courts) for i in range(10)],[row['min'] for row in box])

    def test_previous_version_results_remain_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={'0': '1fffd06ff94114a1fd487ed59e227adb315d9b4b79c343e98afe5fbb17b30c46', '1': '23e1ab9bfd5543fc02639680c4419eb3f88d33f5c47abce0ce79193089849ca4', '2': '80d24017a514c632753ed326f47f73f72060f9190aa7281f38559fc742f1adf6', '3': 'f11931fc6dd5a308b89053725fa5320acb66d04955f6cfa6e83a36f5d0f5a3f5', '4': '6262003e3568fc343a7e1a11520174c8bc397f92ca17a6ea492886d3265beb10', '5': '1cfd6a8936a91d970e25403d475b9659a784492d4b12c0f2867e343bb929dad1', '6': 'c104102b3d712ed6669d13a8336b8567a2ce73272ea88b384f3a50ef9b3cdb4c', '7': '3dc3cecf55ffa1a44d135fa2cbcce2d6d48b46e417e478cd55809477f3a0111c', '8': '34a19df4a556b7feab086e4b1b6deeb890ab2b6ccbb2fbc8de14d2f5b7e5c124', '9': '13a97fc75ee225f43e618f7e07f807707b8b937396d982f4bf2c3bf673959e08'}
        for seed,digest in expected.items():
            g=engine.simulate(s,1,seed,version='2.5')
            self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),digest)
