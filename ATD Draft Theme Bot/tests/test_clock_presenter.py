import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import clock_presenter


class CompletedClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_finished_card_not_reposted_at_daily_window_change(self):
        previous = dict(id=12, channel=123, signature=json.dumps(
            dict(finished=True, window_notice=dict(key='yesterday'))))
        draft = dict(theme='anon_budget_draft', status='active')
        ctx = SimpleNamespace(draft=draft, state=dict(
            timer_channel_id=123, theme_clock_card=previous))
        channel = SimpleNamespace(send=AsyncMock())
        bot = SimpleNamespace(get_channel=Mock(return_value=channel))
        with patch.object(clock_presenter, 'DraftContext', return_value=ctx), \
             patch('timer_bridge.snapshot', return_value=dict(
                 finished=True, window_notice=dict(key='today'))), \
             patch.object(clock_presenter.anon_clock, 'window_delivery', new_callable=AsyncMock) as delivery:
            await clock_presenter.publish(bot, 30)
        channel.send.assert_not_awaited()
        delivery.assert_not_awaited()

    async def test_first_completion_card_still_posts_without_window_notice_or_dms(self):
        draft = dict(theme='anon_budget_draft', status='active')
        ctx = SimpleNamespace(draft=draft, state=dict(timer_channel_id=123))
        channel = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=12)))
        bot = SimpleNamespace(get_channel=Mock(return_value=channel))
        data = dict(status='active', finished=True, window_notice=dict(key='today'))
        with patch.object(clock_presenter, 'DraftContext', return_value=ctx), \
             patch('timer_bridge.snapshot', return_value=data), \
             patch.object(clock_presenter, 'clock_embed') as embed, \
             patch.object(clock_presenter.db, 'update_draft_state'), \
             patch.object(clock_presenter.anon_clock, 'window_delivery', new_callable=AsyncMock) as delivery:
            await clock_presenter.publish(bot, 30)
        channel.send.assert_awaited_once()
        self.assertIsNone(embed.call_args.args[0]['window_notice'])
        delivery.assert_not_awaited()
