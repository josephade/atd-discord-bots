import asyncio
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from test_timer_pause import functions


class SilentRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.team = {'user_ids': [11]}
        self.draft = NS(mode='snake+budget', state='active', manual_timer_pause=False,
                        current_team=self.team, current_team_idx=0, round_number=1,
                        timer_start=(datetime.now(timezone.utc)-timedelta(seconds=60)).isoformat(),
                        paused_remaining=None, effective_timer=Mock(return_value=3600), save=Mock())
        self.s = NS(draft=self.draft, channel_id=1, channel=NS(send=AsyncMock()))
        self.created = []
        def create(coro):
            coro.close()
            task = Mock(done=Mock(return_value=False))
            self.created.append(task)
            return task
        self.ns = dict(datetime=datetime, timezone=timezone, timedelta=timedelta, asyncio=NS(create_task=Mock(side_effect=create)),
                       log=logging.getLogger('test.recovery'), _start_timer=AsyncMock(),
                       _timer_loop=AsyncMock(), _window_resume_task=AsyncMock(), _do_skip=AsyncMock(),
                       _in_window=Mock(return_value=True), _secs_until_open=lambda: 100,
                       _ping_current=AsyncMock(), _dm_team=AsyncMock(),
                       _theme_clocks=NS(start=Mock()), bot=NS(user=NS(id=99)),
                       _list_saved_channels=lambda:[1], _get_session=lambda channel:self.s,
                       _missed_scanner_task=None, _missed_pick_scanner=AsyncMock())
        functions(self.ns, '_clock_remaining', '_restore_clock', 'on_ready')

    async def test_active_clock_keeps_remaining_time_without_public_or_dm_ping(self):
        original = self.draft.timer_start
        await self.ns['_restore_clock'](self.s)
        remaining = self.ns['_timer_loop'].call_args.args[1]
        self.assertTrue(3538 <= remaining <= 3540)
        self.assertEqual(self.draft.timer_start, original)
        self.s.channel.send.assert_not_awaited()
        self.ns['_ping_current'].assert_not_awaited()
        self.ns['_dm_team'].assert_not_awaited()

    async def test_paused_clock_is_restored_without_notifications(self):
        self.draft.manual_timer_pause = True
        self.draft.state = 'paused'
        await self.ns['_restore_clock'](self.s)
        self.ns['_start_timer'].assert_awaited_once_with(self.s, notify=False)
        self.s.channel.send.assert_not_awaited()

    async def test_overnight_recovery_is_silent_whether_window_is_open_or_closed(self):
        for open_window in (False, True):
            self.draft.state = 'window_paused';self.draft.paused_remaining = 900
            self.ns['_in_window'].return_value = open_window
            await self.ns['_restore_clock'](self.s)
        self.ns['_window_resume_task'].assert_called_once_with(self.s, 100)
        self.ns['_timer_loop'].assert_called_once_with(self.s, 900, [11])
        self.s.channel.send.assert_not_awaited()
        self.ns['_ping_current'].assert_not_awaited()

    async def test_repeated_ready_events_restore_and_scan_only_once(self):
        self.ns['_restore_clock'] = AsyncMock()
        await self.ns['on_ready']()
        await self.ns['on_ready']()
        self.ns['_restore_clock'].assert_awaited_once_with(self.s)
        self.ns['_missed_pick_scanner'].assert_called_once()

    async def test_concurrent_ready_events_cannot_duplicate_recovery(self):
        async def restore(session):
            await asyncio.sleep(0)
        self.ns['_restore_clock'] = AsyncMock(side_effect=restore)
        await asyncio.gather(self.ns['on_ready'](), self.ns['on_ready']())
        self.ns['_restore_clock'].assert_awaited_once_with(self.s)
        self.ns['_missed_pick_scanner'].assert_called_once()

