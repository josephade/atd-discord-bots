import copy
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace as NS

from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import engine
import render
from store import Store
import sheet_source
import historical


def roster(prefix='Player'):
    return engine.validate_roster([dict(name=f'{prefix} {i}',year='1995-96',position=engine.POSITIONS[i]) for i in range(10)])


def series():
    return dict(id=1,stage=1,base=4700,hca=1000,penalty_high=0,penalty_low=0,
                high=dict(seed=1,name='Baltimore Bullets',logo='B',roster=roster('Baltimore')),
                low=dict(seed=16,name='Phoenix Suns',logo='P',roster=roster('Phoenix')))


class EngineTests(unittest.TestCase):
    def test_legacy_engine_still_reproduces_saved_box_scores(self):
        import hashlib
        game=engine.simulate(series(),1,'legacy-audit-fixture',version='1.0')
        digest=hashlib.sha256(json.dumps(game,sort_keys=True).encode()).hexdigest()
        self.assertEqual(digest,'4a02d9b7ce878317f892d69a0170b3a9189c60f7855e102ea44f13d38bb4702c')
        previous=engine.simulate(series(),1,'legacy-audit-fixture',version='1.1')
        self.assertEqual(hashlib.sha256(json.dumps(previous,sort_keys=True).encode()).hexdigest(),
                         '57ed3d9d596473117f7c5f5fce407090155213adc3b12ed11fce0997b584d55e')
        roles_version=engine.simulate(series(),1,'legacy-audit-fixture',version='1.2')
        self.assertEqual(hashlib.sha256(json.dumps(roles_version,sort_keys=True).encode()).hexdigest(),
                         'af1953c277f411b839e6b557abfdba9c52ef0f4d3c0e0fcea65f441eb2519ab1')
        priorities_version=engine.simulate(series(),1,'legacy-audit-fixture',version='1.3')
        self.assertEqual(hashlib.sha256(json.dumps(priorities_version,sort_keys=True).encode()).hexdigest(),
                         'a279bde83c446e7936e5165dea86fb9a41a8eedd5515558ccbc90ebd050f9ffe')
        current=engine.simulate(series(),1,'legacy-audit-fixture')
        for key in ('roll','winner','odds_high','ot'):
            self.assertEqual(game[key],current[key])
        # 3.0+: scores follow roster talent; the voted margin is unchanged.
        self.assertEqual(game['scores'][0]-game['scores'][1],current['scores'][0]-current['scores'][1])

    def test_scoring_and_playmaking_roles_are_separate_and_follow_lineup_and_season(self):
        players=roster()
        for p in players:
            p['profile'].update(pts=12,ast=2,min=36)
        players[0]['profile'].update(pts=22,ast=8)
        players[4]['profile'].update(pts=30,ast=3)
        roles=engine.offensive_roles(players)
        self.assertEqual(roles[4]['scoring'],'Primary scorer')
        self.assertEqual(roles[0]['creation'],'Primary playmaker')
        self.assertGreater(roles[4]['scoring_multiplier'],roles[0]['scoring_multiplier'])
        # An earlier/lower-scoring year is not awarded a role based on the name.
        players[4]['profile']['pts']=10
        self.assertNotEqual(engine.offensive_roles(players)[4]['scoring'],'Primary scorer')
        players[4]['profile']['pts']=30
        players[4],players[9]=players[9],players[4]
        self.assertEqual(engine.offensive_roles(players)[9]['scoring'],'Bench scorer')

    def test_explicit_team_scoring_priorities_override_auto_ranking_without_changing_playmaker(self):
        players=roster()
        players[1]['profile'].update(pts=30,ast=2,scoring_priority=2)
        players[2]['profile'].update(pts=27,ast=8,scoring_priority=1)
        roles=engine.offensive_roles(players)
        self.assertEqual(roles[2]['scoring'],'Primary scorer')
        self.assertEqual(roles[1]['scoring'],'Secondary scorer')
        self.assertEqual(roles[2]['creation'],'Primary playmaker')
        self.assertEqual(engine.offensive_roles(players,use_priorities=False)[1]['scoring'],'Primary scorer')
        players[0]['profile']['scoring_priority']=1
        with self.assertRaises(ValueError):engine.offensive_roles(players)

    def test_primary_scorer_gets_more_shots_and_playmaker_more_assists_over_sample(self):
        import random
        players=roster()
        for p in players:
            p['profile'].update(pts=12,ast=2,min=36,fg_pct=.5,three_share=.2)
        players[0]['profile'].update(pts=22,ast=8,fg_pct=.46,three_share=.45)
        players[4]['profile'].update(pts=30,ast=3,fg_pct=.57,three_share=0)
        totals={i:dict(pts=0,fga=0,ast=0) for i in (0,4)}
        for seed in range(800):
            box=engine.make_box(random.Random(seed),players,110,False)
            for i in totals:
                for key in totals[i]:totals[i][key]+=box[i][key]
        self.assertGreater(totals[4]['fga'],totals[0]['fga'])
        self.assertGreater(totals[4]['pts'],totals[0]['pts']*1.25)
        self.assertGreater(totals[0]['ast'],totals[4]['ast']*1.5)

    def test_low_volume_shooter_has_attempts_without_rounding_to_zero(self):
        import random
        players=roster()
        p=players[2]
        p['profile'].update(pts=25.7,min=40.4,three_share=.5/9.5,tpa=1.6,three_pct=.301)
        attempts=makes=expected=0
        for seed in range(1500):
            box=engine.make_box(random.Random(seed),players,110,False)
            row=box[2]
            expected+=1.6*row['pts']/25.7
            attempts+=row['tpa'];makes+=row['tpm']
        self.assertGreater(attempts,expected*.85)
        self.assertLess(attempts,expected*1.15)
        self.assertGreater(makes,0)
        self.assertLessEqual(makes,attempts)

    def test_guard_rebounding_uses_season_rates_instead_of_generic_guard_baseline(self):
        s=series()
        profile=s['high']['roster'][5]['profile']
        profile.update(reb=8.1,min=37.3,oreb=2.5,dreb=5.6)
        totals=0
        for i in range(500):
            game=engine.simulate(s,i%7+1,'guard-rebounds-'+str(i))
            totals+=game['boxes'][0][5]['reb']
        self.assertGreater(totals/500,1.5)
        self.assertLess(totals/500,5)

    def test_shot_style_does_not_reduce_non_shooter_scoring_budget(self):
        import random
        players=roster()
        for p in players:
            p['profile'].update(pts=20,three_share=.6)
        non_shooters=copy.deepcopy(players)
        for p in non_shooters:
            p['profile']['three_share']=0
        # Same talent/minutes must receive the same total points regardless of
        # how those points are converted into twos, threes and free throws.
        for seed in range(100):
            shooting=engine.make_box(random.Random(seed),players,110,False)
            inside=engine.make_box(random.Random(seed),non_shooters,110,False)
            self.assertEqual([p['pts'] for p in shooting],[p['pts'] for p in inside])
            self.assertEqual(sum(p['tpa'] for p in inside),0)

    def test_dominant_center_scores_more_than_lower_rate_guard_over_many_games(self):
        import random
        players=roster()
        for p in players:
            p['profile'].update(pts=12,min=36,three_share=.3)
        players[0]['profile'].update(pts=22,min=36,three_share=.5)
        players[4]['profile'].update(pts=30,min=36,three_share=0)
        totals=[0]*10
        for seed in range(500):
            for i,p in enumerate(engine.make_box(random.Random(seed),players,105,False)):
                totals[i]+=p['pts']
        self.assertGreater(totals[4],totals[0]*1.2)

    def test_historical_zero_three_share_players_never_attempt_threes(self):
        s=series()
        for t in (s['high'],s['low']):
            for p in t['roster']:
                p['profile']['three_share']=0
        g=engine.simulate(s,1,'old-school')
        self.assertEqual(sum(p['tpa'] for b in g['boxes'] for p in b),0)
        for side in (0,1):
            self.assertEqual(sum(p['pts'] for p in g['boxes'][side]),g['scores'][side])

    def test_hca_schedule_penalties_and_clamping(self):
        self.assertEqual([engine.probability(4700,n) for n in range(1,8)],[5700,5700,3700,3700,5700,3700,5700])
        self.assertEqual(engine.probability(4700,1,1000),4700)
        self.assertEqual(engine.probability(4700,1,0,1000),6700)
        self.assertEqual(engine.probability(9900,1),10000)
        self.assertEqual(engine.probability(0,3),0)

    def test_percent_validation(self):
        self.assertEqual(engine.percentage('47.123'),4712)
        for value in ('nan','Infinity','-1','101','abc'):
            with self.assertRaises(ValueError):engine.percentage(value)

    def test_ballot_formula_is_expected_games_not_series_win_percentage(self):
        self.assertEqual(engine.vote_odds([0,7]),5000)
        self.assertEqual(engine.vote_odds([1]),8000)
        self.assertEqual(engine.vote_odds([3]),5714)
        with self.assertRaises(ValueError):engine.vote_odds([])

    def test_reproducibility_and_profiles_never_change_winner(self):
        s=series()
        first=engine.simulate(s,1,'fixed-seed')
        self.assertEqual(first,engine.simulate(s,1,'fixed-seed'))
        for p in s['high']['roster']:
            p['profile']['pts']=80
        second=engine.simulate(s,1,'fixed-seed')
        self.assertEqual(first['winner'],second['winner'])
        self.assertEqual(first['roll'],second['roll'])
        # 3.0+: a stronger offense raises the score environment, never the margin.
        self.assertEqual(first['scores'][0]-first['scores'][1],second['scores'][0]-second['scores'][1])

    def test_many_games_have_consistent_scores_shooting_minutes_and_defense(self):
        s=series();overtime=False
        for seed in range(250):
            g=engine.simulate(s,seed%7+1,str(seed))
            overtime |= g['ot']
            self.assertEqual(g['winner'],0 if g['roll']<=g['odds_high'] else 1)
            self.assertGreater(g['scores'][g['winner']],g['scores'][1-g['winner']])
            for side,box in enumerate(g['boxes']):
                self.assertEqual(sum(g['quarters'][side]),g['scores'][side])
                self.assertEqual(len(box),10)
                self.assertEqual(sum(p['pts'] for p in box),g['scores'][side])
                self.assertEqual(sum(p['min'] for p in box),265 if g['ot'] else 240)
                for p in box:
                    self.assertLessEqual(p['min'],53 if g['ot'] else 48)
                    self.assertEqual(p['pts'],2*p['fgm']+p['tpm']+p['ftm'])
                    self.assertEqual(p['reb'],p['oreb']+p['dreb'])
                    self.assertLessEqual(p['tpm'],p['fgm'])
                    self.assertLessEqual(p['fgm'],p['fga'])
                    self.assertLessEqual(p['tpm'],p['tpa'])
                    self.assertLessEqual(p['ftm'],p['fta'])
                    self.assertLessEqual(p['pf'],6)
                self.assertLessEqual(sum(p['stl'] for p in box),sum(p['tov'] for p in g['boxes'][1-side]))
            if g['ot']:
                self.assertEqual(sum(g['quarters'][0][:4]),sum(g['quarters'][1][:4]))
        self.assertTrue(overtime)

    def test_roster_rejects_duplicates_and_nonfinite_baselines(self):
        rows=roster()
        rows[1]['name']=rows[0]['name']
        with self.assertRaises(ValueError):engine.validate_roster(rows)
        rows=roster();rows[0]['profile']['pts']=float('nan')
        with self.assertRaises(ValueError):engine.validate_roster(rows)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'playoffs.sqlite3'
        self.db=Store(self.path)
        self.season=self.db.create(1,'ATD Test',99)
        for seed in range(1,17):
            self.db.save_team(1,seed,f':T{seed}:',f'Team {seed}',99,roster(f'Team {seed} player'))
        self.matches=self.db.bracket(1,99)
        self.sid=self.matches[0]['id']

    def tearDown(self):
        self.tmp.cleanup()

    def odds(self,sid=None):
        return self.db.configure(1,sid or self.sid,99,base=4700,votes_open=False,odds_source='official')

    def test_import_round16_winners_creates_correct_quarterfinals_without_games(self):
        winners=[16,8,4,5,2,7,3,6]
        rows=self.db.quarterfinals(1,winners,99)
        self.assertEqual([(s['high']['seed'],s['low']['seed']) for s in rows],[(8,16),(4,5),(2,7),(3,6)])
        for s in self.matches:
            self.assertEqual(self.db.games(1,s['id']),[])
            self.assertTrue(self.db.series(1,s['id'])['external_score_unknown'])
        with self.assertRaises(ValueError):self.db.quarterfinals(1,winners,99)

    def test_import_validation_is_atomic_and_preserves_saved_games(self):
        for winners in ([1]*8,[1,16,4,5,2,7,3,6]):
            with self.assertRaises(ValueError):self.db.quarterfinals(1,winners,99)
        self.assertTrue(all(not s['complete'] for s in self.db.all_series(1)))
        self.odds();self.db.game(1,self.sid,1,99)
        with self.assertRaises(ValueError):self.db.quarterfinals(1,[1,8,4,5,2,7,3,6],99)
        self.assertEqual(len(self.db.all_series(1)),8)
        self.assertEqual(len(self.db.games(1,self.sid)),1)

    def test_winner_override_is_one_game_and_reproduces_with_audit_metadata(self):
        self.odds()
        self.db.set_next_winner(1,self.sid,16,99)
        s,g,_=self.db.game(1,self.sid,1,99)
        self.assertEqual(g['winner'],1)
        self.assertGreater(g['scores'][1],g['scores'][0])
        self.assertNotIn('next_winner',s)
        replay=engine.simulate(s,1,g['seed'],version=g['version'],forced_winner=g['forced_winner'])
        self.assertEqual(replay['boxes'],g['boxes'])
        self.assertEqual(replay['scores'],g['scores'])
        self.db.set_next_winner(1,self.sid,1,99)
        self.assertEqual(self.db.game(1,self.sid,1,99)[1],g)
        self.assertEqual(self.db.series(1,self.sid)['next_winner'],0)
        self.db.set_next_winner(1,self.sid,0,99)
        self.assertNotIn('next_winner',self.db.series(1,self.sid))
        with self.assertRaises(ValueError):self.db.set_next_winner(1,self.sid,5,99)

    def test_series_override_random_path_survives_restart(self):
        self.odds()
        self.db.set_series_winner(1,self.sid,16,99)
        path=[1,0,1,1,0,1]
        with patch.object(engine,'series_winner_path',return_value=path.copy()) as plan:
            for n,winner in enumerate(path,1):
                s,g,_=Store(self.path).game(1,self.sid,n,99)
                self.assertEqual(g['winner'],winner)
                self.assertEqual(g['series_winner_override'],1)
                self.assertEqual(g['forced_winner'],winner)
            plan.assert_called_once()
        self.assertEqual(s['wins'],[2,4])
        self.assertTrue(s['complete'])
        with self.assertRaises(ValueError):self.db.set_series_winner(1,self.sid,1,99)

    def test_series_paths_vary_lengths_orders_and_preserve_selected_winner(self):
        for winner in (0,1):
            paths=[]
            for i in range(160):
                s=series();s['wins']=[0,0]
                path=engine.series_winner_path(s,winner,str(i))
                self.assertEqual(path,engine.series_winner_path(s,winner,str(i)))
                self.assertEqual(path.count(winner),4)
                self.assertLess(path.count(1-winner),4)
                self.assertEqual(path[-1],winner)
                paths.append(tuple(path))
            self.assertEqual({len(p) for p in paths},{4,5,6,7})
            self.assertGreater(len(set(paths)),10)
            s=series();s['wins']=[0,3] if winner==0 else [3,0]
            self.assertEqual(engine.series_winner_path(s,winner,'comeback'),[winner]*4)

    def test_series_override_can_be_changed_or_cleared_without_touching_saved_games(self):
        self.odds()
        self.db.set_next_winner(1,self.sid,16,99)
        self.db.set_series_winner(1,self.sid,1,99)
        self.assertNotIn('next_winner',self.db.series(1,self.sid))
        _,saved,_=self.db.game(1,self.sid,1,99)
        self.db.set_series_winner(1,self.sid,16,99)
        self.assertEqual(self.db.series(1,self.sid)['series_winner'],1)
        self.assertEqual(self.db.game(1,self.sid,1,99)[1],saved)
        self.db.set_series_winner(1,self.sid,0,99)
        self.assertNotIn('series_winner',self.db.series(1,self.sid))
        self.assertNotIn('series_winner_path',self.db.series(1,self.sid))
        with self.assertRaises(ValueError):self.db.set_series_winner(1,self.sid,5,99)

    def test_saved_game_replayed_after_restart_and_no_reroll(self):
        self.odds()
        s,g,new=self.db.game(1,self.sid,1,99)
        self.assertTrue(new)
        again=Store(self.path).game(1,self.sid,1,99)
        self.assertFalse(again[2]);self.assertEqual(again[1],g)
        self.assertEqual(sum(again[0]['wins']),1)
        with self.assertRaises(ValueError):self.db.configure(1,self.sid,99,base=8000)
        with self.assertRaises(ValueError):self.db.reset_bracket(1,99)

    def test_concurrent_simulations_commit_exactly_once(self):
        self.odds()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.db.game(1,self.sid,1,99),range(4)))
        self.assertEqual(sum(r[2] for r in results),1)
        self.assertEqual(len({r[1]['seed'] for r in results}),1)
        self.assertEqual(len(self.db.games(1,self.sid)),1)

    def test_wrong_guild_missing_odds_and_out_of_order_rejected(self):
        with self.assertRaises(ValueError):self.db.series(2,self.sid)
        with self.assertRaises(ValueError):self.db.game(1,self.sid,1,99)
        self.odds()
        with self.assertRaises(ValueError):self.db.game(1,self.sid,2,99)
        with self.assertRaises(ValueError):self.db.game(1,self.sid,1)

    def test_latest_ballot_counts_once_and_closed_ballots_lock(self):
        self.db.vote(1,self.sid,123,0)
        self.db.vote(1,self.sid,123,7)
        s=self.db.close_votes(1,self.sid,99)
        self.assertEqual(s['base'],0)
        with self.assertRaises(ValueError):self.db.vote(1,self.sid,123,0)
        with self.assertRaises(ValueError):self.db.vote(1,self.sid,123,8)

    def test_full_16_team_bracket_champion_and_archival_without_deleting_games(self):
        for stage in range(1,5):
            current=[s for s in self.db.all_series(1) if s['stage']==stage]
            for s in current:
                self.odds(s['id'])
                for number in range(1,8):
                    result,g,_=self.db.game(1,s['id'],number,99)
                    if result['complete']:
                        break
                self.assertEqual(max(result['wins']),4)
                with self.assertRaises(ValueError):self.db.game(1,s['id'],sum(result['wins'])+1,99)
            if stage<4:self.db.advance(1,99)
        rows=self.db.all_series(1)
        self.assertEqual(len(rows),15)
        final=next(s for s in rows if s['stage']==4)
        for s in rows:
            self.assertLess(s['high']['seed'],s['low']['seed'])
        saved=self.db.games(1,final['id'])
        self.db.archive(1,99)
        self.assertEqual(self.db.games(1,final['id']),saved)
        self.db.create(1,'Next ATD',99)
        self.assertEqual(self.db.teams(self.db.season(1)['id']),[])

    def test_early_advance_and_roster_mutation_are_blocked(self):
        with self.assertRaises(ValueError):self.db.advance(1,99)
        with self.assertRaises(ValueError):self.db.archive(1,99)
        with self.assertRaises(ValueError):self.db.save_team(1,1,':T1:','Changed',99,roster())

    def test_unplayed_reset_clears_votes_and_focus_but_not_rosters(self):
        self.db.vote(1,self.sid,123,0)
        self.db.focus(1,20,self.sid)
        self.db.reset_bracket(1,99)
        self.assertEqual(self.db.all_series(1),[])
        with self.assertRaises(ValueError):self.db.focus(1,20)
        self.assertEqual(len(self.db.teams(self.season['id'])),16)
        self.db.bracket(1,99)

    def test_exports_do_not_leak_other_servers(self):
        other=self.db.create(2,'Other Server',100)
        out=self.db.export(1)
        self.assertEqual([s['guild'] for s in out['seasons']],[1])
        self.assertNotIn(other['name'],json.dumps(out))

    def test_test_season_can_end_midseries_without_deleting_or_rerolling_games(self):
        self.db.create(2,'TEST - ATD 113',99,is_test=True)
        for t in self.db.teams(self.season['id']):
            self.db.save_team(2,t['seed'],t['logo'],t['name'],99,t['roster'])
        s=self.db.bracket(2,99)[0]
        self.assertTrue(s['is_test'])
        self.db.configure(2,s['id'],99,base=5000)
        _,game,_=self.db.game(2,s['id'],1,99)
        self.db.archive(2,99)
        self.assertEqual(self.db.game(2,s['id'],1)[1],game)
        with self.assertRaises(ValueError):self.db.game(2,s['id'],2,99)
        self.db.create(2,'Real tournament',99)
        self.assertFalse(self.db.season(2)['is_test'])


class RenderingTests(unittest.TestCase):
    def test_sheet_credentials_decode_without_exposing_or_writing_them(self):
        import base64
        fake={'type':'service_account','private_key':'example\nnot-a-real-key'}
        encoded=base64.b64encode(json.dumps(fake).encode()).decode()
        ws=Mock(get_all_values=Mock(return_value=[['Team A','Year']]+[[f'Player {i}','1995-96'] for i in range(10)]))
        client=Mock()
        client.open_by_key.return_value.worksheet.return_value=ws
        with patch.dict(os.environ,{'GOOGLE_SERVICE_ACCOUNT_B64':encoded}),\
             patch('gspread.service_account_from_dict',return_value=client) as auth:
            result=sheet_source.load(dict(sheet='example',tab='Test'),'Team A','unused.json')
        self.assertEqual(len(result),10)
        self.assertEqual(auth.call_args.args[0],fake)
        self.assertEqual(auth.call_args.kwargs['scopes'],['https://www.googleapis.com/auth/spreadsheets.readonly'])

    def test_all_pages_are_full_resolution_pngs(self):
        s=series();g=engine.simulate(s,1,'example')
        g.update(series_wins=[1,0],series_complete=False)
        for raw,height in ((render.game_card(s,g),1050),(render.box_card(s,g,0),1170),
                           (render.box_card(s,g,1),1170),(render.stats_card(s,[g]),None)):
            image=Image.open(BytesIO(raw))
            self.assertEqual(image.format,'PNG')
            if height is None:
                self.assertEqual(image.width,1500)
                self.assertGreater(image.height,1450)
            else:self.assertEqual(image.size,(1500,height))
            self.assertFalse(getattr(image,'is_animated',False))

    def test_series_averages_use_saved_games_only(self):
        s=series();games=[engine.simulate(s,i+1,str(i)) for i in range(3)]
        data=render.averages(s,games)
        self.assertEqual(data[0][0]['pts'],sum(g['boxes'][0][0]['pts'] for g in games)/3)
        for key in ('tov','pf'):
            self.assertEqual(data[0][0][key],sum(g['boxes'][0][0][key] for g in games)/3)
        with self.assertRaises(ValueError):render.stats_card(s,[])

    def test_series_averages_split_offensive_and_defensive_rebounds(self):
        s=series();games=[engine.simulate(s,i+1,str(i)) for i in range(3)]
        for row in render.averages(s,games)[0]:
            self.assertAlmostEqual(row['reb'],row['oreb']+row['dreb'])
        self.assertIn(('OR',785),render.COLS)
        self.assertIn(('DR',845),render.COLS)

    def test_series_shooting_percentages_use_total_attempts_and_zero_attempts_are_unavailable(self):
        s=series();games=[engine.simulate(s,i+1,str(i)) for i in range(2)]
        games[0]['boxes'][0][0].update(fgm=1,fga=2,tpm=1,tpa=1)
        games[1]['boxes'][0][0].update(fgm=1,fga=8,tpm=0,tpa=4)
        for game in games:
            game['boxes'][0][1].update(fgm=0,fga=0,tpm=0,tpa=0)
        rows=render.averages(s,games)[0]
        self.assertEqual((rows[0]['fgm'],rows[0]['fga'],rows[0]['fg_pct']), (1,5,20))
        self.assertEqual((rows[0]['tpm'],rows[0]['tpa'],rows[0]['three_pct']), (.5,2.5,20))
        self.assertIsNone(rows[1]['fg_pct'])
        self.assertIsNone(rows[1]['three_pct'])

    def test_sheet_reader_exact_header_ten_slots_and_no_price_as_year(self):
        rows=[['Team A','Year','$100','Other'],*[['Name '+str(i),'1995-96','$5'] for i in range(10)]]
        players=sheet_source.parse_roster(rows,'Team A')
        self.assertEqual(len(players),10)
        self.assertEqual(players[0]['year'],'1995-96')
        with self.assertRaises(ValueError):sheet_source.parse_roster(rows,'Team')
        with self.assertRaises(ValueError):sheet_source.parse_roster(rows[:5],'Team A')
        with self.assertRaises(ValueError):sheet_source.source('not-a-sheet | Tab')


class HistoricalTests(unittest.TestCase):
    def test_confirmed_renamed_players_and_duplicate_ewing_identity(self):
        self.assertEqual(historical.normalized('Ron Artest'),historical.normalized('Metta World Peace'))
        self.assertEqual(historical.normalized('Nenê Hilário'),historical.normalized('Nene'))
        index={'patrickewing':[dict(id=121),dict(id=201607)]}
        self.assertEqual(historical.player_matches('Patrick Ewing',index),[dict(id=121)])
        self.assertEqual(historical.player_matches('Patrick Ewing',{'patrickewing':[dict(id=201607)]}),[])

    def test_exact_aba_baseline_matches_only_requested_player_season(self):
        p=dict(name='Brian Taylor',year='1975-76',profile=dict(source='estimated positional baseline',scoring_priority=1))
        value=historical.exact_baseline(p)
        self.assertEqual((value['pts'],value['reb'],value['ast']),(16.7,3,3.8))
        self.assertEqual(value['scoring_priority'],1)
        self.assertIn('ABA',value['source'])
        with tempfile.TemporaryDirectory() as folder:
            historical.cached([p],Path(folder)/'missing.sqlite3')
        self.assertEqual(p['profile']['pts'],16.7)
        self.assertIsNone(historical.exact_baseline(dict(name='Brian Taylor',year='1976-77')))
        self.assertIsNone(historical.exact_baseline(dict(name='Other Taylor',year='1975-76')))

    def test_fat_lever_maps_to_exact_nba_canonical_name(self):
        self.assertEqual(historical.normalized('Fat Lever'),historical.normalized('Lafayette Lever'))
        self.assertNotEqual(historical.normalized('Fat Lever'),historical.normalized('Caris LeVert'))
    def test_profiles_keep_selected_season_minutes_efficiencies_and_defensive_rates(self):
        rows=[dict(SEASON_ID='1999-00', LEAGUE_ID='00', TEAM_ID=0, PTS=29.7,
                   REB=13.6, AST=3.8, FGM=12.1, FG3M=0, MIN=40, STL=.5, BLK=3,
                   FG_PCT=.57, FT_PCT=.52, FGA=21.1, FG3A=0, FG3_PCT=0, FTM=5.5, FTA=10.4)]
        p=historical.profile(rows,'2000')
        self.assertEqual((p['min'],p['stl'],p['blk'],p['fg_pct'],p['ft_pct']), (40,.5,3,.57,.52))
        self.assertEqual((p['fga'],p['tpa'],p['three_pct'],p['ftm'],p['fta']), (21.1,0,0,5.5,10.4))

    def test_exact_season_ending_year_and_multiteam_totals(self):
        self.assertEqual(historical.season("'09"),'2008-09')
        self.assertEqual(historical.season('1996'),'1995-96')
        with self.assertRaises(ValueError):historical.season('1995-01')
        rows=[dict(SEASON_ID='1995-96',LEAGUE_ID='00',TEAM_ID=1,PTS=1,REB=2,AST=3,FGM=1,FG3M=0),
              dict(SEASON_ID='1995-96',LEAGUE_ID='00',TEAM_ID=0,PTS=30,REB=10,AST=5,FGM=10,FG3M=2)]
        p=historical.profile(rows,'1996')
        self.assertEqual((p['pts'],p['reb'],p['ast'],p['three_share']),(30,10,5,.2))
        with self.assertRaises(ValueError):historical.profile(rows,'1997')
        with self.assertRaises(ValueError):historical.profile([dict(rows[0],LEAGUE_ID='01')],'1996')

    def test_import_uses_cache_without_any_network_request(self):
        import sqlite3
        try:
            from nba_api.stats.endpoints.playercareerstats import PlayerCareerStats
        except ImportError:
            self.skipTest('nba_api is tested in the dedicated bot environment')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'cache.sqlite3'
            rows=[dict(SEASON_ID='1995-96',LEAGUE_ID='00',TEAM_ID=0,PTS=30.4,REB=6.6,AST=4.3,FGM=11.2,FG3M=1.4)]
            with sqlite3.connect(path) as con:
                con.execute('CREATE TABLE careers(player INTEGER PRIMARY KEY,data TEXT NOT NULL)')
                con.execute('INSERT INTO careers VALUES(?,?)',(893,json.dumps(rows)))
            con.close()
            with patch('nba_api.stats.static.players.get_players',return_value=[dict(id=893,full_name='Michael Jordan')]),\
                 patch('nba_api.stats.endpoints.playercareerstats.PlayerCareerStats') as request:
                players,report=historical.sync([dict(name='Michael Jordan',year='1995-96',position='SG')],path)
                players[0]['profile']['scoring_priority']=1
                historical.cached(players,path)
                self.assertEqual(players[0]['profile']['scoring_priority'],1)
                request.assert_not_called()
            self.assertEqual(players[0]['profile']['pts'],30.4)
            self.assertIn('loaded',report[0])


class CommandTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        with patch.dict(os.environ,{'STATE_DIR':cls.tmp.name}):
            import bot
            cls.module=bot

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ctx(self,owner=True,channel=None):
        m=self.module
        author=NS(id=m.OWNER_ID if owner else 123,roles=[],guild_permissions=NS(manage_guild=False,administrator=False))
        return NS(author=author,guild=NS(id=1,default_role=None),channel=NS(id=channel or m.PRIVATE_CHANNEL_ID,
            permissions_for=lambda role:NS(view_channel=False)),send=AsyncMock())

    async def test_admin_commands_cannot_be_run_by_gms_or_publicly(self):
        m=self.module
        for name in ('simcreate','simcancel','simsetup','simtest','simteam','simsetroster','simbracket','simodds','simpenalty','simclosevotes','simadvance','simaudit','simexport','simarchive','simsheet','simimport','simprofile','simloadstats','simresetbracket','simquarterfinals','simwinner'):
            cmd=m.bot.get_command(name)
            self.assertIsNotNone(cmd)
            for ctx in (self.ctx(False),self.ctx(True,channel=1)):
                with self.assertRaises(m.commands.CheckFailure):await cmd.checks[0](ctx)
            self.assertTrue(await cmd.checks[0](self.ctx()))

    async def test_commissioner_only_focus_works_in_public_channel(self):
        m=self.module
        for name in ('simfocus',):
            cmd=m.bot.get_command(name)
            self.assertTrue(await cmd.checks[0](self.ctx(True,channel=1)))
            with self.assertRaises(m.commands.CheckFailure):await cmd.checks[0](self.ctx(False,channel=1))

    async def test_help_lists_every_registered_command(self):
        m=self.module;ctx=self.ctx()
        await m.simhelp.callback(ctx,mode='advanced')
        payload=str(ctx.send.call_args.kwargs['embed'].to_dict())
        for command in m.bot.commands:
            self.assertIn('!'+command.name,payload)

    async def test_sim_command_requires_game_number_and_never_calls_store_on_bad_input(self):
        m=self.module
        with self.assertRaises(ValueError):await m.sim.callback(self.ctx(),text='Game 8')

    async def test_familiar_create_command_dispatches_to_single_automatic_setup(self):
        m=self.module
        setup=AsyncMock()
        with patch.object(m,'simsetup',NS(callback=setup)):
            await m.simcreate.callback(self.ctx(),name='ATD 113')
            self.assertEqual(setup.await_count,1)
            self.assertEqual(setup.call_args.kwargs['text'],'ATD 113')
            await m.simcreate.callback(self.ctx(),name='ATD 114 | https://docs.google.com/spreadsheets/d/example')
            self.assertEqual(setup.await_count,2)


if __name__=='__main__':
    unittest.main()
