import ast
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from test_gm_timer import draft, state

ROOT = Path(__file__).resolve().parents[1]


def functions(ns, *names):
    tree = ast.parse((ROOT / 'bot.py').read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'bot.py', 'exec'), ns)


class PersistentPauseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ds = state()
        self.ds.save = Mock()
        self.channel = NS(send=AsyncMock())
        self.s = NS(draft=self.ds, channel_id=1, channel=self.channel,
                    timer_task=None, window_task=None, manual_resume_task=None,
                    pending_timer_start=False)
        self.ns = dict(asyncio=asyncio, datetime=datetime, timedelta=timedelta, timezone=timezone,
                       DraftSession=object, _ET=ZoneInfo('America/New_York'), _WINDOW_START=10,
                       _ACTIVE_DRAFT_STATES=('active', 'paused', 'window_paused'),
                       log=logging.getLogger('test.pause'),
                       _resolve_command_session=AsyncMock(return_value=self.s),
                       _delete_active_ping=AsyncMock(), _start_timer=AsyncMock(),
                       _ping_current=AsyncMock(), _in_window=Mock(return_value=True),
                       _auto_pause_for_window=AsyncMock(), _do_skip=AsyncMock(),
                       _timer_loop=AsyncMock())
        functions(self.ns, '_paused_clock_note', '_resume_manual_clock', '_schedule_manual_resume',
                  '_manual_resume_at', 'timerpause', 'timerresume', '_start_timer_inner')

    async def asyncTearDown(self):
        if self.s.manual_resume_task:
            self.s.manual_resume_task.cancel()
            await asyncio.gather(self.s.manual_resume_task, return_exceptions=True)

    async def test_pause_stays_off_after_next_pick_even_for_active_skip_team(self):
        self.ds.manual_timer_pause = True
        self.ds.paused_remaining = 1200
        await self.ns['_start_timer_inner'](self.s)
        self.assertEqual(self.ds.state, 'paused')
        self.assertEqual(self.ds.paused_remaining, 1200)
        # This is the transition performed by the real accepted-pick handler.
        self.ds.advance()
        self.ds.state = 'active'
        self.ds.paused_remaining = None
        self.ds.teams[self.ds.current_team_idx]['skip_count'] = 9
        await self.ns['_start_timer_inner'](self.s)
        self.assertTrue(self.ds.manual_timer_pause)
        self.assertEqual(self.ds.state, 'paused')
        self.assertIsNone(self.ds.timer_start)
        self.assertEqual(self.ns['_ping_current'].await_count, 2)
        self.ns['_do_skip'].assert_not_awaited()
        self.ns['_timer_loop'].assert_not_called()
        self.ns['_in_window'].assert_not_called()

    async def test_recovery_restores_pause_without_reposting_turn_or_dm(self):
        self.ds.manual_timer_pause = True
        self.ds.state = 'paused'
        await self.ns['_start_timer_inner'](self.s, notify=False)
        self.ns['_ping_current'].assert_not_awaited()
        self.ns['_timer_loop'].assert_not_called()
        self.assertEqual(self.ds.state, 'paused')

    async def test_pause_command_allows_picks_and_saves_tomorrow_opening(self):
        self.ds.paused_remaining = 1234
        self.ds.state = 'window_paused'
        ctx = NS(send=AsyncMock())
        await self.ns['timerpause'](ctx, until='tomorrow')
        self.assertEqual(self.ds.paused_remaining, 1234)
        self.assertTrue(self.ds.manual_timer_pause)
        target = datetime.fromisoformat(self.ds.pause_resume_at).astimezone(self.ns['_ET'])
        tomorrow = datetime.now(self.ns['_ET']).date() + timedelta(days=1)
        self.assertEqual((target.date(), target.hour, target.minute), (tomorrow, 10, 0))
        self.ns['_start_timer'].assert_awaited_once_with(self.s)

    async def test_scheduled_resume_uses_current_team_and_cannot_fire_when_cancelled(self):
        self.ds.manual_timer_pause = True
        self.ds.state = 'paused'
        self.ds.pause_resume_at = datetime.now(timezone.utc).isoformat()
        target = self.ds.pause_resume_at
        self.ds.advance()
        self.ns['_resume_manual_clock'] = AsyncMock()
        await self.ns['_manual_resume_at'](self.s, target)
        self.ns['_resume_manual_clock'].assert_awaited_once_with(self.s)
        self.ds.pause_resume_at = None
        self.ns['_resume_manual_clock'].reset_mock()
        await self.ns['_manual_resume_at'](self.s, target)
        self.ns['_resume_manual_clock'].assert_not_awaited()

    async def test_resume_preserves_zero_and_reuses_window_aware_starter(self):
        self.ds.manual_timer_pause = True
        self.ds.state = 'paused'
        self.ds.paused_remaining = 0
        await self.ns['_resume_manual_clock'](self.s)
        self.assertFalse(self.ds.manual_timer_pause)
        self.assertIsNone(self.ds.pause_resume_at)
        self.assertEqual(self.ds.next_timer_override_secs, 0)
        self.ns['_start_timer'].assert_awaited_once_with(self.s)

    async def test_stale_auto_skip_cannot_penalize_a_paused_team(self):
        self.ds.manual_timer_pause = True
        functions(self.ns, '_do_skip')
        await self.ns['_do_skip'](self.s, auto=True)
        self.assertEqual(self.ds.teams[0]['skip_count'], 0)
        self.channel.send.assert_not_awaited()

    async def test_paused_next_team_ping_has_no_deadline_and_keeps_dm_notification(self):
        self.ds.manual_timer_pause = True
        self.ns.update(discord=NS(Embed=lambda **kw: NS(**kw, set_footer=Mock()),
                                  Color=NS(green=lambda: 1)),
                       _team_mentions=lambda team: '@Team', _pick_title=lambda s: 'Pick 1',
                       _pick_format=lambda s: '1. :emoji: Player', _dm_team=AsyncMock())
        functions(self.ns, '_ping_current')
        await self.ns['_ping_current'](self.s)
        embed = self.channel.send.call_args.kwargs['embed']
        self.assertIn('Timers are paused', embed.description)
        self.assertNotIn('Pick deadline', embed.description)
        self.assertNotIn('<t:None', embed.description)
        self.ns['_dm_team'].assert_awaited_once_with(self.s, self.ds.current_team, None, 'Pick 1')

    async def test_resume_outside_window_does_not_start_countdown(self):
        self.ds.manual_timer_pause = True
        self.ds.state = 'paused'
        self.ds.paused_remaining = 900
        self.ns['_start_timer'] = self.ns['_start_timer_inner']
        self.ns['_in_window'].return_value = False
        await self.ns['_resume_manual_clock'](self.s)
        self.ns['_auto_pause_for_window'].assert_awaited_once_with(self.s, 900, next_up=True)
        self.ns['_timer_loop'].assert_not_called()

    def test_pause_and_schedule_survive_restart_including_legacy_manual_pauses(self):
        ds = state()
        ds.state = 'paused'
        ds.manual_timer_pause = True
        ds.pause_resume_at = '2026-11-24T15:00:00+00:00'
        with tempfile.TemporaryDirectory() as directory, patch.object(draft, '_state_dir', directory):
            ds.save(1)
            loaded = draft.DraftState.load(1)
            self.assertTrue(loaded.manual_timer_pause)
            self.assertEqual(loaded.pause_resume_at, ds.pause_resume_at)
            path = Path(draft.state_file(1))
            raw = json.loads(path.read_text())
            raw.pop('manual_timer_pause');raw.pop('pause_resume_at')
            path.write_text(json.dumps(raw))
            self.assertTrue(draft.DraftState.load(1).manual_timer_pause)


if __name__ == '__main__':
    unittest.main()
