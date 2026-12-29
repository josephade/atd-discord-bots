import copy
import hashlib
import json
import random
from pathlib import Path
import unittest

import engine
import modern
import multi_position_rotation as rotation
import replay
from test_matchups import roster


class MultiPositionRotationTests(unittest.TestCase):
    def players(self):
        players=roster()
        for i,p in enumerate(players):
            p['profile'].update(pf=0,adp=(i+1)*20)
            p['eligible_positions']=[engine.POSITIONS[i]]
        return players

    def assert_rotation(self,players,result,duration):
        minutes,fouls,schedule,position_minutes,exceptions=result
        self.assertEqual(len(schedule),duration)
        self.assertEqual(sum(minutes),5*duration)
        for pos,p in enumerate(rotation.POSITIONS):
            self.assertEqual(sum(count.get(p,0) for count in position_minutes),duration)
        for on in schedule:
            self.assertEqual(len(set(on)),5)
            for pos,i in enumerate(on):
                self.assertIn(rotation.POSITIONS[pos],rotation.eligibility(players[i],i))
        self.assertEqual([sum(i in on for on in schedule) for i in range(10)],minutes)

    def test_normal_bench_cap_and_adp_weighting(self):
        p=self.players()
        result=rotation.rotation(random.Random(1),p,modern.ROTATION,24,False)
        self.assert_rotation(p,result,48)
        self.assertTrue(all(13<=m<=14 for m in result[0][5:]))
        self.assertTrue(all(m<=37 for m in result[0][:5]))
        self.assertEqual(result[4],[])
        self.assertEqual(result[0][5],14)
        self.assertEqual(result[0][9],13)
        p[5]['profile']['adp'],p[9]['profile']['adp']=p[9]['profile']['adp'],p[5]['profile']['adp']
        swapped=rotation.rotation(random.Random(1),p,modern.ROTATION,24,False)
        self.assertEqual(swapped[0][5],13);self.assertEqual(swapped[0][9],14)

    def test_secondary_positions_fill_foul_out_without_wrong_positions(self):
        p=self.players()
        p[0]['profile']['pf']=100
        p[1]['eligible_positions']=['PG','SG']
        p[6]['eligible_positions']=['PG','SG']
        result=rotation.rotation(random.Random(2),p,modern.ROTATION,40,False)
        self.assert_rotation(p,result,48)
        self.assertGreater(result[3][1].get('PG',0)+result[3][6].get('PG',0),0)
        self.assertEqual(result[1][0],6)
        self.assertTrue(all(m<=14 for m in result[0][5:]) or bool(result[4]))
        # An ejected guard is never brought back when legal cover exists.
        self.assertEqual(sum(on[0]==0 for on in result[2]),result[0][0])

    def test_overtime_has_265_minutes_and_can_increase_starters(self):
        p=self.players()
        result=rotation.rotation(random.Random(4),p,modern.ROTATION,24,True)
        self.assert_rotation(p,result,53)
        self.assertTrue(any(m>37 for m in result[0][:5]))

    def test_unknown_player_has_only_assigned_position(self):
        self.assertEqual(rotation.eligibility(dict(name='Unknown player'),9),['C'])
        player=dict(name='Allen Iverson')
        self.assertEqual(set(rotation.eligibility(player,5)),{'PG','SG'})

    def test_new_box_and_watch_use_saved_position_schedule(self):
        p=self.players();s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=p),low=dict(roster=self.players()))
        for seed in range(8):
            game=engine.simulate(s,1,str(seed));duration=53 if game['ot'] else 48
            self.assertEqual(game,engine.simulate(s,1,str(seed)))
            for side,box in enumerate(game['boxes']):
                self.assertTrue(all(row['min']<=14 for row in box[5:]))
                self.assertEqual(sum(row['min'] for row in box),5*duration)
                rebuilt=replay.lineups(random.Random(1),box,duration)
                self.assertEqual([sum(i in on for on in rebuilt) for i in range(10)],[row['min'] for row in box])
            before=copy.deepcopy(game);events=replay.build(game)
            self.assertEqual(game,before)
            self.assertEqual(events[-1]['score'],game['scores'])
            for e in events:
                for side in (0,1):
                    for pos,i in enumerate(e['on'][side]):
                        self.assertIn(rotation.POSITIONS[pos],rotation.eligibility(s['high' if side==0 else 'low']['roster'][i],i))

    def test_hard_cap_keeps_starters_at_36_in_overtime(self):
        p=self.players()
        result=rotation.rotation(random.Random(4),p,modern.ROTATION,24,True,minute_cap=36,hard_cap=True)
        self.assert_rotation(p,result,53)
        self.assertTrue(all(m<=36 for m in result[0][:5]))

    def test_hard_cap_keeps_starters_at_36_through_foul_outs(self):
        p=self.players()
        p[5]['profile']['pf']=100
        p[1]['eligible_positions']=['PG','SG']
        result=rotation.rotation(random.Random(2),p,modern.ROTATION,40,True,minute_cap=36,hard_cap=True)
        self.assert_rotation(p,result,53)
        self.assertTrue(all(m<=36 for m in result[0][:5]))

    def test_current_engine_never_plays_a_starter_past_36(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        overtime=False
        for seed in range(40):
            game=engine.simulate(s,1,str(seed));overtime|=game['ot']
            for box in game['boxes']:
                self.assertTrue(all(row['min']<=36 for row in box[:5]))
        self.assertTrue(overtime)

    def test_overtime_lets_only_round_1_to_4_starters_reach_40(self):
        p=self.players()  # starters ADP 20-100: rounds 1-4 of a 30-team draft
        p[4]['profile']['adp']=200  # a round-7 starter stays at 36
        result=rotation.rotation(random.Random(4),p,modern.ROTATION,24,True,minute_cap=36,hard_cap=True,ot_star_cap=40,star_adp=120)
        self.assert_rotation(p,result,53)
        self.assertTrue(all(m<=40 for m in result[0][:4]))
        self.assertTrue(any(m>36 for m in result[0][:4]))
        self.assertLessEqual(result[0][4],36)

    def test_regulation_keeps_round_1_to_4_starters_at_36(self):
        p=self.players()
        result=rotation.rotation(random.Random(1),p,modern.ROTATION,24,False,minute_cap=36,hard_cap=True,ot_star_cap=40,star_adp=120)
        self.assert_rotation(p,result,48)
        self.assertTrue(all(m<=36 for m in result[0][:5]))

    def test_engine_28_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "e4c49e58859dc0afa90d53832cb3371b6b7ef4ecf27fc81af54d76cc5bbf2c37", "1": "c10d4507292ab5359eb6995b583219fcb1b45701c1d4645766a93b55aaef0e0f", "2": "281b979baf54a1ec3d49ae870541b3aecf6db0d205ea3a7fed0233f01add3263", "3": "8df400919ee382889cce2dcebe5576824d90818a18ccdf254856d23dff17b4a6", "4": "5506acc2bfa90f82684ac9e1cb4d8925f3a4e3b80a62504a752c8d84af850c28", "25": "ec5de0f964216ba3e76daa58cdce369809d6481a3fda43d085125d2c3aa55979"}
        for seed,digest in expected.items():
            game=engine.simulate(s,1,seed,version='2.8')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

    def test_engine_27_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "5f6bc70a8757a6ab38bc43bad55bfef90dbeedb569f2f2b57136655d873ae967", "1": "2a77cd25145aa4539cebdcd9748d5f8a3f0459d247487b974a3f1170a2bc2536", "2": "0cfa6303654b2d6007918c6df853781ba001f4b60017ab277f97830d9e9c6f90", "3": "37ea58da1f2fbdae5d5a294011ff90b4952b9644ff47016780e1cefb76439b2c", "4": "e7132ee7bef51d6ef39696c8ca9f4b90a191a1d6dba0ead149343d9cde3f0aac", "25": "24ef977e51a17c891a05fdde3e18289a627abb7577a2348a836d607ee04beec5"}
        for seed,digest in expected.items():
            game=engine.simulate(s,1,seed,version='2.7')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

    def test_previous_position_engine_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={'0': 'c349e6430591a47d5d4c9e0eb63716d713424cbb1babda0ae2016a922944f9ef', '1': '7aa932990534d344d86088b267bc31c38f2d9cf5479b29976f766cde996c5990', '2': '211fd5e46f29bbf00761fda488c2651fca2f7f064692ebb1848a6b4f5b8ec15a', '3': '10d34740cfef3b9026138b1d221236d91ac158009d58826b8af6903a9c22218e', '4': 'e3f8e092953ee2325f73a3398a0b6299b73cbf85c2ab7e98f7123618da69a139', '5': '5e78f0149c7f8e9afd09e646e0216e263816c34b1441e3d6007ec8cd2069d0d6', '6': 'adf61ad4889e04c850cfb271cc7ee29cbb2e80311a662ffcec09fc5e488a3797', '7': 'c1bd4e27c45ba5f1374c5c6f29c0e286ed652369ba6fd77134aa4c2e1a9b17cf', '8': '659e10fdd8cebdea1e91bba6952cae67b4107ad8c3f3527f947e9d4cefa9f085', '9': '314fa6a9d05f34da83f7fde337dcb4b7fc8eb1a605ad52552d1db4e40ab01ff8'}
        for seed,digest in expected.items():
            game=engine.simulate(s,1,seed,version='2.6')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)
