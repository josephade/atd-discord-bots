"""Scoring-option reviews must not demote an elite teammate's playmaking."""
import copy
import random
import statistics
import unittest

import engine
import spacing
from test_matchups import roster


class PlaymakingPriorityTests(unittest.TestCase):
    def fixture(self):
        players=roster()
        for p in players:p['profile'].update(pts=10,ast=1,min=36,fgm=4)
        players[0].update(name='Deron Williams',year='2009-10')
        players[0]['profile'].update(pts=18.7,ast=10.5,min=36.9,fgm=6.4,scoring_priority=2)
        players[4].update(name='David Robinson',year='1993-94')
        players[4]['profile'].update(pts=29.8,ast=4.8,min=40.5,fgm=10.5,scoring_priority=1)
        makes=[6,4,3,3,11,1,1,1,1,1]
        box=[dict(min=35 if i<5 else 13,fgm=made) for i,made in enumerate(makes)]
        return players,box

    def test_scoring_priority_does_not_change_assists_or_primary_playmaker(self):
        players,box=self.fixture()
        reversed_options=copy.deepcopy(players)
        reversed_options[0]['profile']['scoring_priority']=1
        reversed_options[4]['profile']['scoring_priority']=2
        roles=engine.offensive_roles(players)
        self.assertEqual(roles[4]['scoring'],'Primary scorer')
        self.assertEqual(roles[0]['creation'],'Primary playmaker')
        self.assertEqual(engine.offensive_roles(reversed_options)[0]['creation'],'Primary playmaker')
        for seed in range(100):
            self.assertEqual(spacing.assists(random.Random(seed),players,box,[0]*10),
                             spacing.assists(random.Random(seed),reversed_options,box,[0]*10))

    def test_elite_creator_retains_assists_when_center_finishes_more(self):
        players,box=self.fixture()
        runs=[spacing.assists(random.Random(seed),players,box,[0]*10) for seed in range(1000)]
        deron=statistics.mean(r[0] for r in runs)
        robinson=statistics.mean(r[4] for r in runs)
        self.assertGreater(deron,8)
        self.assertLess(deron,11)
        self.assertGreater(deron,robinson*1.6)
        for assists in runs:
            self.assertLessEqual(sum(assists),sum(r['fgm'] for r in box))
            for i,n in enumerate(assists):
                self.assertLessEqual(n,sum(r['fgm'] for j,r in enumerate(box) if i!=j))
