from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock
from test_short_clock_challenge import ChallengeThresholdTests
from test_timer_pause import functions

class PausedChallengeTests(unittest.IsolatedAsyncioTestCase):
    async def test_paused_clock_is_capped_and_stays_frozen(self):
        for status,manual in [('paused',False),('window_paused',False),('active',True)]:
            s,ns=ChallengeThresholdTests().setup_clock(0)
            s.draft.state=status
            s.draft.manual_timer_pause=manual
            s.draft.paused_remaining=1200
            await ns['_process_challenge_inner'](s,'@Other','Other')
            self.assertEqual(s.challenge_count,1)
            self.assertEqual(s.draft.paused_remaining,600)
            ns['_do_skip'].assert_not_awaited()
            ns['_timer_loop'].assert_not_called()
            s.timer_task.cancel.assert_not_called()
            self.assertIn('when timers resume',s.channel.send.call_args.args[0])

    async def test_saved_under_ten_or_third_challenge_skips(self):
        for remaining,count in [(120,0),(1200,2),(0,0)]:
            s,ns=ChallengeThresholdTests().setup_clock(1200,count)
            s.draft.state='paused'
            s.draft.paused_remaining=remaining
            await ns['_process_challenge_inner'](s,'@Other','Other')
            ns['_do_skip'].assert_awaited_once_with(s,auto=False)

    async def test_command_accepts_paused_draft(self):
        s,ns=ChallengeThresholdTests().setup_clock(1200)
        s.draft.state='paused'
        ns.update(_resolve_command_session=AsyncMock(return_value=s),_process_challenge=AsyncMock())
        ns['_challenge_message_error']=lambda *args:None
        s.challenged_msg_ids=set()
        functions(ns,'challenge_cmd')
        ctx=NS(message=NS(reference=NS(message_id=1)),channel=NS(fetch_message=AsyncMock(return_value=NS(id=1))),send=AsyncMock(),author=NS(id=22,mention='@Other',display_name='Other'))
        await ns['challenge_cmd'](ctx)
        ns['_process_challenge'].assert_awaited_once_with(s,'@Other','Other')
        ns['_process_challenge'].reset_mock()
        ctx.message.reference=None
        await ns['challenge_cmd'](ctx)
        ns['_process_challenge'].assert_not_awaited()
        self.assertIn('Reply with',ctx.send.call_args.args[0])

    async def test_pauses_are_not_rejected(self):
        ns={}
        functions(ns,'_reject_paused_challenge')
        for status in ('paused','window_paused','active'):
            send=AsyncMock()
            self.assertFalse(await ns['_reject_paused_challenge'](NS(draft=NS(state=status)),send))
            send.assert_not_awaited()


