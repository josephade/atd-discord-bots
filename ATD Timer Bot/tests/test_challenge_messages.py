from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
import unittest
from test_timer_pause import functions

class ChallengeMessageTests(unittest.TestCase):
    def test_only_new_messages_from_current_gm_are_eligible(self):
        ns={'datetime':datetime}
        functions(ns,'_challenge_message_error')
        check=ns['_challenge_message_error']
        now=datetime.now(timezone.utc)
        s=NS(ping_time=now,draft=NS(current_team={'user_ids':[11]},timer_start=None),challenged_msg_ids=set())
        msg=NS(id=1,author=NS(id=11),created_at=now+timedelta(seconds=1))
        self.assertIsNone(check(s,msg))
        msg.created_at=now-timedelta(seconds=1)
        self.assertIn('before',check(s,msg))
        msg.created_at=now+timedelta(seconds=1)
        msg.author.id=22
        self.assertIn('currently on the clock',check(s,msg))
        msg.author.id=11
        s.challenged_msg_ids.add(1)
        self.assertIn('already',check(s,msg))
        s.challenged_msg_ids.clear()
        s.ping_time=None
        self.assertIn('cannot verify',check(s,msg))
        s.draft.turn_ping_time=now.isoformat()
        self.assertIsNone(check(s,msg))
