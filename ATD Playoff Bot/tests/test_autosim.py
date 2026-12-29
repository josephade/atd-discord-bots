import asyncio
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,patch

import bot
import workflow
from store import Store
from test_workflow import teams,sheet_rows,SOURCE


class AutoSimTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)
        self.db=Store(self.path/'db.sqlite3');self.data=teams()
        for t in self.data:t['gm_ids']=[100000000000000000+t['seed']]
        self.db.install_setup(1,113,self.data,copy.deepcopy(SOURCE),99)
        self.series=self.db.all_series(1)[0];self.sid=self.series['id']
        self.db.configure(1,self.sid,99,base=5000)
        self.sent=AsyncMock()

    async def asyncTearDown(self):self.tmp.cleanup()

    async def run_auto(self):
        return await workflow.autosim(self.db,1,self.sid,99,'unused',self.path/'cache',self.sent)

    async def test_resumes_preserves_games_and_obeys_existing_winner(self):
        with patch.object(workflow.sheet_source,'load_rows',return_value=sheet_rows(self.data)):
            await workflow.play(self.db,1,self.sid,1,99,'unused',self.path/'cache')
            before=self.db.games(1,self.sid)
            self.db.set_series_winner(1,self.sid,self.series['low']['seed'],99)
            final=await self.run_auto()
            self.assertTrue(final['complete']);self.assertEqual(final['wins'][1],4)
            games=self.db.games(1,self.sid)
            self.assertEqual(games[:1],before)
            self.assertEqual([g['number'] for g in games],list(range(1,len(games)+1)))
            self.assertEqual(self.sent.await_count,len(games)-1)
            self.sent.reset_mock()
            await self.run_auto();self.sent.assert_not_awaited()
            self.assertEqual(self.db.games(1,self.sid),games)

    async def test_duplicate_requests_do_not_replay_or_repost_games(self):
        with patch.object(workflow.sheet_source,'load_rows',return_value=sheet_rows(self.data)):
            result=await asyncio.gather(self.run_auto(),self.run_auto())
        self.assertTrue(all(s['complete'] for s in result))
        self.assertEqual(self.sent.await_count,len(self.db.games(1,self.sid)))

    async def test_sheet_failure_keeps_played_games_and_retry_continues(self):
        with patch.object(workflow.sheet_source,'load_rows',return_value=sheet_rows(self.data)):
            await workflow.play(self.db,1,self.sid,1,99,'unused',self.path/'cache')
        saved=self.db.games(1,self.sid)
        with patch.object(workflow.sheet_source,'load_rows',side_effect=OSError('offline')):
            with self.assertRaises(OSError):await self.run_auto()
        self.assertEqual(saved,self.db.games(1,self.sid))
        with patch.object(workflow.sheet_source,'load_rows',return_value=sheet_rows(self.data)):
            self.assertTrue((await self.run_auto())['complete'])

    async def test_only_commissioners_can_finish_both_teams_games(self):
        ctx=NS(author=NS(id=123,roles=[]),guild=NS(id=1),channel=NS(id=934054991965077564,parent_id=None),send=AsyncMock())
        with patch.object(bot,'store',self.db),patch.object(bot.workflow,'autosim',new_callable=AsyncMock) as run:
            with self.assertRaisesRegex(bot.commands.CheckFailure,'Only a commissioner'):
                await bot.autosim.callback(ctx,self.sid)
            run.assert_not_awaited()
        ctx.author.roles=[NS(id=777,name='LeComissioner')]
        ctx.typing=lambda:NS(__aenter__=AsyncMock(),__aexit__=AsyncMock())
        # A completed series is safe to view and never invokes the game pipeline.
        self.db.set_series_winner(1,self.sid,self.series['high']['seed'],99)
        with patch.object(workflow.sheet_source,'load_rows',return_value=sheet_rows(self.data)):
            await self.run_auto()
        with patch.object(bot,'store',self.db),patch.object(bot,'COMMISH_ROLE_ID',777),patch.object(bot.workflow,'autosim',new_callable=AsyncMock) as run:
            await bot.autosim.callback(ctx,self.sid)
            run.assert_not_awaited();ctx.send.assert_awaited_once()
