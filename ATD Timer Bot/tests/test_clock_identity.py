import asyncio
import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from test_timer_pause import functions


class ClockIdentityTests(unittest.IsolatedAsyncioTestCase):
    def test_watchdog_does_not_reset_live_clock_when_ping_is_not_cached(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
        scanner = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_missed_pick_scanner')
        gate = next(n for n in ast.walk(scanner) if isinstance(n, ast.If)
                    and '_in_window()' in ast.unparse(n.test)
                    and 's.timer_task.done()' in ast.unparse(n.test))
        expr = compile(ast.Expression(body=gate.test), 'watchdog', 'eval')
        s = NS(draft=NS(state='active',current_team={'user_ids':[11]}),
               pending_timer_start=False, processing_picks=set(), active_ping=None,
               timer_task=Mock(done=Mock(return_value=False)))
        ns = dict(s=s, _in_window=lambda: True)
        self.assertFalse(eval(expr, ns))
        s.timer_task.done.return_value = True
        self.assertTrue(eval(expr, ns))
        s.processing_picks.add(129)
        self.assertFalse(eval(expr, ns))

    async def test_overlapping_timer_starts_publish_only_once(self):
        started, release = asyncio.Event(), asyncio.Event()
        s = NS(draft=NS(overall_pick=130,current_team_idx=9), timer_task=None,
               pending_timer_start=False)
        calls = []
        async def inner(session, notify=True):
            calls.append(notify)
            started.set()
            await release.wait()
            session.timer_task = Mock(done=Mock(return_value=False))
        ns = dict(asyncio=asyncio,DraftSession=object,_start_timer_inner=inner)
        functions(ns, '_start_timer')
        first = asyncio.create_task(ns['_start_timer'](s))
        await started.wait()
        second = asyncio.create_task(ns['_start_timer'](s))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first,second)
        self.assertEqual(calls,[True])
        self.assertFalse(s.pending_timer_start)

    async def exercise(self, change):
        clock = NS(now=0)
        team = {'name': 'GM', 'user_ids': [11]}
        ds = NS(state='active', manual_timer_pause=False, current_team=team,
                overall_pick=89, timer_start='original')
        s = NS(draft=ds, channel_id=1, channel=NS(send=AsyncMock()))
        sleeps = []

        async def sleep(seconds):
            clock.now += seconds
            sleeps.append(seconds)
            if len(sleeps) == 1:
                change(ds)

        ns = dict(DraftSession=object, log=Mock(),
                  asyncio=NS(get_event_loop=lambda: NS(time=lambda: clock.now), sleep=sleep),
                  _in_window=lambda: True, _secs_until_close=lambda: 999999,
                  _auto_pause_for_window=AsyncMock(), _do_skip=AsyncMock())
        functions(ns, '_timer_loop')
        await ns['_timer_loop'](s, 600, [11])
        return s, ns

    async def test_old_timer_cannot_warn_or_skip_same_gm_on_later_pick(self):
        s, ns = await self.exercise(lambda ds: setattr(ds, 'overall_pick', 92))
        s.channel.send.assert_not_awaited()
        ns['_do_skip'].assert_not_awaited()
        ns['_auto_pause_for_window'].assert_not_awaited()

    async def test_replaced_clock_on_same_pick_is_also_invalidated(self):
        s, ns = await self.exercise(lambda ds: setattr(ds, 'timer_start', 'replacement'))
        s.channel.send.assert_not_awaited()
        ns['_do_skip'].assert_not_awaited()

    async def test_current_clock_still_warns_at_five_minutes_and_expires(self):
        s, ns = await self.exercise(lambda ds: None)
        s.channel.send.assert_awaited_once()
        ns['_do_skip'].assert_awaited_once_with(s, auto=True)

    async def test_watchdog_is_blocked_during_challenge_update_even_on_error(self):
        s = NS(pending_timer_start=False)

        async def inner(*args):
            self.assertTrue(s.pending_timer_start)
            await asyncio.sleep(0)
            self.assertTrue(s.pending_timer_start)
            raise RuntimeError('Discord temporarily unavailable')

        ns = dict(DraftSession=object, _process_challenge_inner=inner)
        functions(ns, '_process_challenge')
        with self.assertRaises(RuntimeError):
            await ns['_process_challenge'](s, '@GM', 'GM')
        self.assertFalse(s.pending_timer_start)
