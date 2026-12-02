import asyncio
import copy
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,patch

import broadcast
import engine
import replay
import tendencies
from test_playoffs import series
from test_touches import fixture


def saved(seed='demo',number=1,version=engine.VERSION):
    s=fixture();s.update(id=75,guild=1)
    for k in ('high','low'):s[k]['logo']=''
    return s,engine.simulate(s,number,seed,version=version)


class PostSkillTests(unittest.TestCase):
    def test_24_seeded_replay_stays_frozen(self):
        g=engine.simulate(series(),1,'legacy-audit-fixture',version='2.4')
        self.assertEqual(hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest(),
                         '9eb74d1256edf65f5b07d72f4ee09bb4bc9e1830a20cf932224e9d3ddd634108')

    def test_rating_is_attached_once_and_manual_values_survive(self):
        p=series()['high']['roster'][4];p['name']='Hakeem Olajuwon'
        tendencies.attach([p]);self.assertEqual(p['profile']['post_skill'],1)
        p['profile']['post_skill']=.2
        tendencies.attach([p]);self.assertEqual(p['profile']['post_skill'],.2)

    def test_footwork_beats_a_slow_defender_more_than_a_mobile_one(self):
        def hakeem(skill,mobility):
            s=fixture();s['high']['roster'][4]['profile']['post_skill']=skill
            s['low']['roster'][4]['profile']['switch_defense']=mobility
            return statistics.mean(engine.simulate(s,1,str(i))['boxes'][0][4]['matchup_two_pct'] for i in range(250))
        slow=hakeem(1,.1)-hakeem(0,.1);mobile=hakeem(1,.95)-hakeem(0,.95)
        self.assertGreater(slow,.015);self.assertLess(mobile,slow/2)


class ReplayTests(unittest.TestCase):
    def test_every_play_reconciles_with_the_saved_box_score(self):
        for version in ('1.0','1.5','2.3',engine.VERSION):
            for i in range(25):
                s,g=saved(f'reconcile-{i}',1+i%7,version);before=copy.deepcopy(g)
                events=replay.build(g)
                self.assertEqual(g,before)
                self.assertEqual(events,replay.build(g))
                self.assertEqual(events[-1]['score'],g['scores'])
                for q in range(len(g['quarters'][0])):
                    last=[e for e in events if e['quarter']==q][-1]
                    self.assertEqual(last['score'],[sum(g['quarters'][side][:q+1]) for side in (0,1)])
                for side,box in enumerate(g['boxes']):
                    mine=[e for e in events if e['side']==side]
                    for p,r in enumerate(box):
                        shots=[e for e in mine if e['player']==p and e['kind']=='shot']
                        free=[x for e in mine if e['player']==p for x in e.get('shots',[])]+[e['bonus'] for e in shots if 'bonus' in e]
                        self.assertEqual((len(shots),sum(e['made'] for e in shots),sum(e['value']==3 for e in shots),
                                          sum(e['made'] for e in shots if e['value']==3)),(r['fga'],r['fgm'],r['tpa'],r['tpm']))
                        self.assertEqual((len(free),sum(free)),(r['fta'],r['ftm']))
                        self.assertEqual(sum(e['kind']=='turnover' for e in mine if e['player']==p),r['tov'])
                        self.assertEqual(events[-1]['totals'][side][p],r['pts'])
                        self.assertLessEqual(sum(e.get('assist')==p for e in mine),r['ast'])
                        self.assertLessEqual(sum(e.get('block')==p for e in events if e['side']!=side),r['blk'])
                        self.assertLessEqual(sum(e.get('steal')==p for e in events if e['side']!=side),r['stl'])
                for e in events:
                    self.assertIn(e['player'],e['on'][e['side']])
                    self.assertTrue(all(len(set(x))==5 for x in e['on']))

    def test_lineups_use_exact_minutes_and_starters_close_tight_games(self):
        import random
        s,g=saved()
        for box in g['boxes']:
            court=replay.lineups(random.Random(1),box,48)
            self.assertEqual([sum(i in five for five in court) for i in range(10)],[r['min'] for r in box])
            self.assertEqual(court[0],[0,1,2,3,4]);self.assertEqual(court[-1],[0,1,2,3,4])


class VideoTests(unittest.TestCase):
    def test_video_encodes_fits_discord_and_is_reused(self):
        s,g=saved()
        with tempfile.TemporaryDirectory() as tmp,patch.object(broadcast,'CACHE',Path(tmp)):
            path,seconds=broadcast.video(s,g)
            self.assertTrue(120<seconds<300)
            self.assertLess(path.stat().st_size,8_000_000)
            self.assertIn(b'ftyp',path.read_bytes()[:32])
            with patch.object(broadcast,'encode') as encode:
                self.assertEqual(broadcast.video(s,g),(path,round(seconds,1)))
                encode.assert_not_called()


class WatchCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_result_is_held_until_the_game_ends_and_posts_once(self):
        import bot
        s,g=saved();order=[]
        async def send(*args,**kwargs):
            order.append('video' if 'file' in kwargs else 'note')
            return NS(delete=AsyncMock(),edit=AsyncMock())
        async def result(*args,**kwargs):order.append('result')
        with tempfile.TemporaryDirectory() as tmp:
            clip=Path(tmp)/'a.mp4';clip.write_bytes(b'x')
            with patch.object(bot,'game_video',AsyncMock(return_value=(clip,100))),patch.object(bot,'post_game',side_effect=result),\
                 patch.object(bot.asyncio,'sleep',AsyncMock()) as sleep,\
                 patch.object(bot.discord,'File',lambda *a,**k:object()):
                await bot.broadcast_game(NS(send=send),s,g,False)
                self.assertGreaterEqual(sleep.await_args.args[0],100)
                self.assertEqual(order,['note','video','result'])
                view=bot.LiveGame(NS(send=send),s,g,False,100)
                await asyncio.gather(view.reveal(),view.reveal())
                self.assertEqual(order.count('result'),2)

    async def test_a_failed_video_still_posts_the_saved_result(self):
        import bot
        s,g=saved()
        with patch.object(bot,'game_video',AsyncMock(side_effect=RuntimeError('no encoder'))),\
             patch.object(bot,'post_game',AsyncMock()) as post,self.assertLogs('atd.playoffs','ERROR'):
            await bot.broadcast_game(NS(send=AsyncMock()),s,g,False)
            post.assert_awaited_once()


if __name__=='__main__':unittest.main()
