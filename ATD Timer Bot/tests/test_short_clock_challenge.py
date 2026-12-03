from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import AsyncMock,Mock,patch
import discord
from test_timer_pause import functions
from test_gm_timer import draft,state


class ChallengeThresholdTests(unittest.IsolatedAsyncioTestCase):
    def setup_clock(self, remaining, count=0):
        team={'name':'GM','user_ids':[11]}
        ds=NS(state='active',timer_start=datetime.now(timezone.utc).isoformat(),
              current_team=team,current_team_idx=0,round_number=3,
              draft_label='Test',draft_started='Test',save=Mock())
        s=NS(draft=ds,challenge_count=count,channel_id=1,
             channel=NS(send=AsyncMock()),timer_task=Mock(),active_ping=None,active_warning=None)
        def create(coro):
            coro.close()
            return Mock()
        ns=dict(DraftSession=object,discord=discord,datetime=datetime,timedelta=timedelta,timezone=timezone,
                log=Mock(),_reject_paused_challenge=AsyncMock(return_value=False),
                _clock_remaining=lambda draft:remaining,_append_challenge_history=Mock(),
                _team_mentions=lambda t:'@GM',_do_skip=AsyncMock(),_pick_title=lambda s:'Pick 5',
                _pick_format=lambda s:'5. Player $Price',_dm_team=AsyncMock(),
                _timer_loop=AsyncMock(),asyncio=NS(create_task=Mock(side_effect=create)))
        functions(ns,'_process_challenge_inner')
        return s,ns

    async def test_under_ten_minutes_skips_even_on_first_challenge(self):
        for remaining in (120,599.999,0):
            s,ns=self.setup_clock(remaining)
            await ns['_process_challenge_inner'](s,'@Other','Other')
            ns['_do_skip'].assert_awaited_once_with(s,auto=True)
            ns['_timer_loop'].assert_not_called()
            self.assertIn('under 10 minutes',s.channel.send.call_args.args[0])

    async def test_exactly_ten_and_more_keep_normal_challenge_rule(self):
        for remaining in (600,1200):
            s,ns=self.setup_clock(remaining)
            await ns['_process_challenge_inner'](s,'@Other','Other')
            ns['_do_skip'].assert_not_awaited()
            self.assertEqual(ns['_timer_loop'].call_args.args[1],600)
            self.assertIsNotNone(s.draft.timer_deadline)

    async def test_third_challenge_still_skips_with_more_than_ten_minutes(self):
        s,ns=self.setup_clock(1200,count=2)
        await ns['_process_challenge_inner'](s,'@Other','Other')
        ns['_do_skip'].assert_awaited_once_with(s,auto=True)


class RemainingClockTests(unittest.TestCase):
    def test_challenged_resumed_and_legacy_clocks_use_actual_remaining_time(self):
        ns=dict(datetime=datetime,timezone=timezone)
        functions(ns,'_clock_remaining')
        now=datetime(2026,11,25,16,tzinfo=timezone.utc)
        ds=NS(timer_start=(now-timedelta(minutes=8)).isoformat(),
              timer_deadline=(now+timedelta(minutes=2)).isoformat(),
              effective_timer=lambda *args:2700,round_number=3,current_team_idx=0)
        self.assertEqual(ns['_clock_remaining'](ds,now),120)
        ds.timer_deadline=None
        self.assertEqual(ns['_clock_remaining'](ds,now),2220)
        ds.timer_start=None
        self.assertIsNone(ns['_clock_remaining'](ds,now))

    def test_deadline_survives_restart(self):
        ds=state()
        ds.timer_deadline='2026-11-25T16:02:00+00:00'
        with tempfile.TemporaryDirectory() as tmp,patch.object(draft,'_state_dir',tmp):
            ds.save(1)
            self.assertEqual(draft.DraftState.load(1).timer_deadline,ds.timer_deadline)
