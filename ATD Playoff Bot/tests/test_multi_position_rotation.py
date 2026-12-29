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
                self.assertTrue(all(row['min']<=max(engine.PLAYOFF_BENCH_MINUTES)+8 for row in box[5:]) or game['rotation_exceptions'][side])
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

    def test_playoff_bench_has_a_sixth_man_and_starters_slide_positions(self):
        import adp_impact
        names=['Deron Williams','Devin Booker','Andre Iguodala','Anthony Davis','Bill Walton',
               'Isaiah Thomas','Kirk Hinrich','Josh Howard','Brandon Ingram','Antonio Mcdyess']
        p=engine.validate_roster([dict(name=n,year='') for n in names])
        adp_impact.attach(p);rotation.attach(p)
        for player in p:player['profile']['pf']=0
        self.assertEqual(rotation.bench_order(p)[9],0)  # McDyess is the 6th man
        minutes,fouls,schedule,position_minutes,exceptions=result=rotation.rotation(
            random.Random(3),p,modern.ROTATION,24,False,minute_cap=36,hard_cap=True,
            ot_star_cap=40,star_adp=120,bench_targets=engine.PLAYOFF_BENCH_MINUTES)
        self.assert_rotation(p,result,48)
        self.assertGreaterEqual(minutes[9],18)
        self.assertGreaterEqual(position_minutes[9].get('PF',0),minutes[9]-1)  # McDyess plays PF
        self.assertGreaterEqual(position_minutes[3].get('C',0),8)  # AD slides to C when Walton sits
        self.assertTrue(all(34<=m<=36 for m in minutes[:5]))
        self.assertEqual(sorted(minutes[5:],reverse=True)[0],minutes[9])

    def iowa(self):
        import adp_impact
        names=['John Stockton','Brandon Roy','Tayshaun Prince','Bob Mcadoo','David Robinson',
               'Ty Lawson','Ron Harper','Kyle Korver','Anthony Mason','Mychal Thompson']
        p=engine.validate_roster([dict(name=n,year='') for n in names])
        adp_impact.attach(p);rotation.attach(p)
        for player in p:player['profile']['pf']=0
        return p

    def test_pecking_order_gives_backup_minutes_to_the_higher_ranked_sub(self):
        p=self.iowa()
        minutes,_,_,position_minutes,_=result=rotation.rotation(random.Random(3),p,modern.ROTATION,24,False,
            minute_cap=36,hard_cap=True,ot_star_cap=40,star_adp=120,bench_targets=engine.PLAYOFF_BENCH_MINUTES,pecking=True)
        self.assertEqual(sum(minutes),240)
        self.assertGreaterEqual(minutes[8],22)          # Anthony Mason (8th) takes the backup PF minutes
        self.assertLessEqual(minutes[9],2)              # Mychal Thompson (ADP 300+) barely plays
        self.assertEqual(minutes[5],0)                  # Ty Lawson (ADP 300+) sits
        self.assertGreaterEqual(minutes[6],24)          # Ron Harper is the 6th man
        self.assertGreaterEqual(position_minutes[3].get('C',0),10)  # McAdoo slides to C

    def test_adjacent_sub_covers_instead_of_a_deep_reserve(self):
        p=self.players()
        for i,player in enumerate(p):player['profile']['adp']=400 if i==5 else 150+i
        # Bench 1 (backup PG) is a 300+ reserve; the backup SG slides over.
        minutes,_,_,position_minutes,exceptions=rotation.rotation(random.Random(1),p,modern.ROTATION,24,False,
            minute_cap=36,hard_cap=True,bench_targets=engine.PLAYOFF_BENCH_MINUTES,pecking=True)
        self.assertEqual(minutes[5],0)
        self.assertGreater(position_minutes[6].get('PG',0),0)
        self.assertTrue(any(e.get('player')==p[6]['name'] and e['position']=='PG' for e in exceptions))

    def toronto(self):
        import adp_impact
        names=['Darius Garland','Mitch Richmond','Jalen Williams','Draymond Green','Kareem Abdul-Jabbar',
               'Lonzo Ball','Wesley Matthews','Dominique Wilkins','Blake Griffin','Kristaps Porzingis']
        p=engine.validate_roster([dict(name=n,year='') for n in names])
        adp_impact.attach(p);rotation.attach(p)
        for player in p:player['profile']['pf']=0
        return p

    def engine_33(self,p,seed=3):
        return rotation.rotation(random.Random(seed),p,modern.ROTATION,24,False,minute_cap=36,hard_cap=True,
            ot_star_cap=40,star_adp=120,bench_targets=engine.BENCH_TARGETS_30,pecking=3)

    def test_33_only_backup_pg_plays_even_with_a_300_adp(self):
        p=self.toronto()
        self.assertTrue(rotation.deep_reserve(p[5]))   # Lonzo Ball is ADP 300+
        minutes,_,_,position_minutes,exceptions=result=self.engine_33(p)
        self.assert_rotation(p,result,48)
        self.assertGreaterEqual(position_minutes[5].get('PG',0),10)   # Lonzo backs up Garland
        self.assertNotIn('PG',position_minutes[6])                    # Wes Matthews stays at SG
        self.assertFalse([e for e in exceptions if 'player' in e])

    def test_33_every_sub_under_300_adp_plays(self):
        p=self.toronto()
        minutes,_,_,position_minutes,_=self.engine_33(p)
        self.assertGreaterEqual(minutes[9],8)          # Kristaps Porzingis gets backup-big minutes
        for i in range(5,10):
            if not rotation.deep_reserve(p[i]):self.assertGreaterEqual(minutes[i],6,p[i]['name'])
        self.assertTrue(all(34<=m<=36 for m in minutes[:5]))

    def test_33_iowa_still_sits_its_300_adp_reserves(self):
        p=self.iowa()
        minutes,_,_,_,_=self.engine_33(p)
        self.assertGreaterEqual(minutes[8],22)          # Anthony Mason
        self.assertLessEqual(minutes[9],2)              # Mychal Thompson
        self.assertEqual(minutes[5],0)                  # Ty Lawson

    def test_33_mcdyess_is_still_the_sixth_man(self):
        import adp_impact
        names=['Deron Williams','Devin Booker','Andre Iguodala','Anthony Davis','Bill Walton',
               'Isaiah Thomas','Kirk Hinrich','Josh Howard','Brandon Ingram','Antonio Mcdyess']
        p=engine.validate_roster([dict(name=n,year='') for n in names])
        adp_impact.attach(p);rotation.attach(p)
        for player in p:player['profile']['pf']=0
        minutes,_,_,position_minutes,_=result=self.engine_33(p)
        self.assert_rotation(p,result,48)
        self.assertGreaterEqual(minutes[9],18)
        self.assertGreaterEqual(position_minutes[3].get('C',0),8)

    def golden_state(self):
        import adp_impact
        names=['Baron Davis','Reggie Miller','Khris Middleton','Bobby Jones','Nikola Jokic',
               "De'Aaron Fox",'Amen Thompson','Jamaal Wilkes','Derrick Coleman','Robert Parish']
        p=engine.validate_roster([dict(name=n,year='') for n in names])
        adp_impact.attach(p);rotation.attach(p)
        for player in p:player['profile']['pf']=0
        return p

    def engine_34(self,p,ot=False,seed=3):
        return rotation.rotation(random.Random(seed),p,modern.ROTATION,24,ot,minute_cap=36,hard_cap=True,
            ot_star_cap=40,star_adp=120,bench_targets=engine.BENCH_TARGETS_30,pecking=4)

    def test_34_starter_minutes_follow_draft_round(self):
        self.assertEqual([rotation.starter_target(dict(profile=dict(adp=a))) for a in (19,90,91,150,151,None)],[36,36,34,34,32,32])
        p=self.golden_state()
        tiers=[rotation.starter_target(x) for x in p[:5]]
        minutes,_,_,_,_=result=self.engine_34(p)
        self.assert_rotation(p,result,48)
        for m,t in zip(minutes[:5],tiers):self.assertLessEqual(m,t)
        self.assertEqual(minutes[4],36)                 # Nikola Jokic (R1) plays 36
        self.assertLess(max(m for m,t in zip(minutes[:5],tiers) if t==34),36)  # R4-5 starters play less than R1-3

    def test_34_any_starter_may_reach_40_in_overtime(self):
        p=self.players()
        for i,player in enumerate(p):player['profile']['adp']=200+i  # every starter is R6+
        minutes,_,_,_,_=result=self.engine_34(p,ot=True,seed=4)
        self.assert_rotation(p,result,53)
        self.assertTrue(all(m<=40 for m in minutes[:5]))
        self.assertTrue(any(m>36 for m in minutes[:5]))

    def test_34_keeps_the_33_bench_rules(self):
        minutes,_,_,position_minutes,exceptions=self.engine_34(self.toronto())
        self.assertGreaterEqual(position_minutes[5].get('PG',0),10)   # Lonzo backs up the PG
        self.assertNotIn('PG',position_minutes[6])                    # Wes stays at SG
        self.assertGreaterEqual(minutes[9],8)                         # Porzingis plays
        minutes,_,_,_,_=self.engine_34(self.iowa())
        self.assertEqual(minutes[5],0);self.assertLessEqual(minutes[9],2)

    def test_engine_33_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "ab16ede1d7e01d81a067545feaf706d594ec65649196d2d683b13d27122e57d0", "1": "8cd221752e6ca5b7ab328065353ab01e90e210319f5f8892a51a76170bb894ef", "2": "40cd583c7979be8765dceb350842d5024e9813037d7686756be54bd9e08e2873", "3": "30aa075376d74364d6f1ca1736a2c814bf52d64a7ee1ad63fbddaab804df7fec", "25": "0b1c402291b89e449ae34102f4f46bc572ec97485c7cef07d41d459458deeb57"}
        for seed,digest in expected.items():
            game=engine.simulate(copy.deepcopy(s),1,seed,version='3.3')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

    def test_engine_32_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "6e90dfd50674e69f31f8043b3c0ea2daf1c2b5b1f8f33cca0c84eb68a77649e0", "1": "f5c389a10a07c70b29f6e5cd3530d9a4e3fa6118a6d2e25fb16d49632814b5b8", "2": "4a03259d7ee8e631d6350f10e00d50b63596fb583f77ec863802036822414734", "3": "3eeab1be64c392daeb8645032d79e705ddeb7b10662457ea609c1fd72698d6e8", "25": "f03e754b745f823957b696ae560c74153ccb63cf51c63820f5a191c408fc7c3f"}
        for seed,digest in expected.items():
            game=engine.simulate(copy.deepcopy(s),1,seed,version='3.2')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

    def test_engine_31_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "d68b80691b7d3cf3a505c67b5de43b6a20d38a2a0cecbd54968582a25439ac00", "1": "7d52aeb7d02c48e8969b457e0bc39ba49a65336970ff6865c9d2ff5272646f9a", "2": "bf83aa8a24334c9e5bbbc45d7ea1395915b5923c2043d26e342963983e514f49", "3": "a12e5742922d4ce7e35829684f514809b68d72cf1cd93040d256e6de3f33bac4", "25": "0199cef884e527e3b7582a03bcd6e5ca620e572fd46d520a36fbdc8bd5e379eb"}
        for seed,digest in expected.items():
            game=engine.simulate(copy.deepcopy(s),1,seed,version='3.1')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

    def test_no_out_of_position_minutes_without_a_deep_reserve(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        for seed in range(12):
            game=engine.simulate(copy.deepcopy(s),1,str(seed))
            for side in (0,1):
                fouled=any(r.get('fouled_out') for r in game['boxes'][side])
                covers=[e for e in game['rotation_exceptions'][side] if 'player' in e]
                self.assertTrue(fouled or not covers,covers)

    def test_engine_30_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "e0fe1d115bfea9adf7c2ae04ab42867d726cc825b8eceb6e172676d94ea1fbb3", "1": "3521b83127ed9ec5018481ebeee53e42ecc94ab37b67ab17e631249d61984c1b", "2": "3d9eb905f2881282030b9935bc4f06ed43decd3779d22708f5f04cb8ad4489a2", "3": "4d17a7f603927fa87f5d30cc5ef669931654357afdb7b0386b0e6266c92579b9", "25": "1147d0e28fd52362129d7597518fd8151a391e536ed35d2180ffde5447a612c0"}
        for seed,digest in expected.items():
            game=engine.simulate(copy.deepcopy(s),1,seed,version='3.0')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)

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

    def test_engine_33_never_plays_a_starter_past_36(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        overtime=False
        for seed in range(40):
            game=engine.simulate(s,1,str(seed),version='3.3');overtime|=game['ot']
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
