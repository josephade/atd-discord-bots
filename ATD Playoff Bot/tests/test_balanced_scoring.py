"""Engine 3.0: stacked rosters share the scoring squeeze realistically."""
import copy
import hashlib
import json
import statistics
import unittest

import engine
import offense
from test_matchups import roster


def stacked(points):
    """Starters with the given season PPG (36 min); ordinary 12 PPG bench."""
    team=roster()
    for p,pts in zip(team,list(points)+[12]*5):
        scale=pts/20
        p['profile'].update(pts=pts,fga=15*scale,fgm=7*scale,fta=5*scale,ftm=4*scale,tpa=3*scale,tpm=1*scale)
    return team


def series(high,low):
    return dict(id=1,base=5000,penalty_high=0,penalty_low=0,hca=0,
                high=dict(seed=1,name='A',roster=high),low=dict(seed=2,name='B',roster=low))


class BalancedScoringTests(unittest.TestCase):
    def averages(self,s,games=60):
        totals=[[0]*10,[0]*10];scores=[]
        for i in range(games):
            g=engine.simulate(copy.deepcopy(s),i%7+1,'balanced-'+str(i))
            scores+=g['scores']
            for side in (0,1):
                for j,row in enumerate(g['boxes'][side]):totals[side][j]+=row['pts']/games
        return totals,statistics.mean(scores)

    def test_five_scorers_share_the_squeeze_without_starving_anyone(self):
        s=series(stacked([34,28,24,22,18]),stacked([20,20,20,20,20]))
        totals,_=self.averages(s)
        keep=[totals[0][j]/pts for j,pts in enumerate([34,28,24,22,18])]
        # Everyone gives up some scoring; nobody keeps under 60% or over 105%.
        self.assertTrue(all(.6<=k<=1.05 for k in keep),keep)
        self.assertLess(max(keep)/min(keep),1.45,keep)
        # The best scorer still leads clearly.
        self.assertEqual(max(range(5),key=lambda j:totals[0][j]),0)

    def test_deeper_offenses_play_higher_scoring_games(self):
        _,ordinary=self.averages(series(stacked([16]*5),stacked([16]*5)),30)
        _,stacked_score=self.averages(series(stacked([30,28,26,24,22]),stacked([30,28,26,24,22])),30)
        self.assertGreater(stacked_score,ordinary+6)
        self.assertLess(stacked_score,135)

    def test_retention_bounds_and_total(self):
        season=[30,25,20,18,15,5,5,4,4,3];pull=[1.2,1.1,1,1,.9,.5,.5,.5,.5,.5]
        keep=offense._retention(season,pull,100,[.85]*5+[.5]*5)
        self.assertAlmostEqual(sum(x*k for x,k in zip(season,keep)),100,delta=.5)
        average=100/sum(season)
        self.assertTrue(all(k<=1.05 for k in keep))
        self.assertTrue(all(k>=.85*average-1e-9 for k in keep[:5]))

    def test_engine_29_stays_frozen(self):
        s=dict(id=1,base=4700,penalty_high=0,penalty_low=0,hca=1000,high=dict(roster=roster('A')),low=dict(roster=roster('B')))
        expected={"0": "6538feee2bda33974d147a74f3c7ffc72a557ac61d6ca7b614865fba3ea2070f", "1": "be781508c07b409dc8f790c10d567a131dd3d7bcdef7251c563573bd09d76686", "2": "ca08acb64ef49f2e4b4b2fcdd136d6df301f4346647b615ba0365a02a03817bc", "3": "45cee58386f158603bf05cc542008c8cc5ca9c5c7f2821ef2418840fb7fc3c71", "4": "d2b7a619f63ce7cbac89c315a99d377daac1bf06a569b6a9353956b148ade83f", "25": "57a095fc1da79397ddfa658c6024649c9a81af4113e925b1a10911b3eb62c299"}
        for seed,digest in expected.items():
            game=engine.simulate(s,1,seed,version='2.9')
            self.assertEqual(hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest(),digest)


if __name__=='__main__':
    unittest.main()
