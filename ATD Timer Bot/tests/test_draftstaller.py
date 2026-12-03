from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from stallers import rank_stallers
from test_timer_pause import functions


def pick(uid, seconds, channel=1, draft='current'):
    return dict(user_ids=uid if isinstance(uid, list) else [uid], elapsed_seconds=seconds,
                channel_id=channel, draft_started=draft)


class StallerRankingTests(unittest.TestCase):
    def test_43_minutes_is_elapsed_not_the_45_minute_limit(self):
        ranking = rank_stallers([pick(1, 43*60), pick(2, 5*60)])
        self.assertEqual([r['user_id'] for r in ranking], [1, 2])
        self.assertEqual(ranking[0]['average'], 2580)

    def test_average_is_primary_ranking_and_longest_is_separate(self):
        ranking = rank_stallers([pick(1, 60), pick(1, 2700), pick(2, 1800)])
        self.assertEqual([r['user_id'] for r in ranking], [2, 1])
        self.assertEqual(ranking[1]['average'], 1380)
        self.assertEqual(ranking[1]['longest'], 2700)
        self.assertEqual(ranking[1]['picks'], 2)

    def test_current_draft_does_not_include_previous_draft_or_other_thread(self):
        data = [pick(1, 100), pick(2, 200, draft='previous'), pick(3, 300, channel=2)]
        self.assertEqual([r['user_id'] for r in rank_stallers(data, 1, 'current')], [1])
        self.assertEqual(len(rank_stallers(data)), 3)

    def test_shared_team_time_zero_and_invalid_records(self):
        data = [pick([1, 1, 2, 3], 2580), pick(4, 0), pick(5, None),
                pick(5, -1), pick(5, float('nan')), pick(5, float('inf'))]
        ranking = rank_stallers(data)
        self.assertEqual(len(ranking), 4)
        self.assertEqual([r['picks'] for r in ranking], [1]*4)
        self.assertEqual(ranking[-1]['average'], 0)


class StallerCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_current_scope_and_all_time_paginate_without_pinging_members(self):
        current = [pick(uid, uid * 60) for uid in range(1, 18)]
        history = current + [pick(99, 9999, draft='old')]
        ns = dict(rank_stallers=rank_stallers, _load_pick_time_history=lambda: history,
                  _resolve_viewable_session=AsyncMock(return_value=NS(channel_id=1,draft=NS(draft_started='current'))),
                  DraftStallerView=Mock(), _build_draftstaller_embed=Mock(),
                  discord=NS(AllowedMentions=NS(none=lambda: 'no-pings')))
        functions(ns, '_fmt_duration', 'draftstaller')
        ctx = NS(send=AsyncMock())
        await ns['draftstaller'](ctx)
        pages, label = ns['DraftStallerView'].call_args.args
        self.assertEqual([len(p) for p in pages], [15, 2])
        self.assertIn('<@17>', pages[0][0])
        self.assertEqual(label, 'This Draft')
        self.assertEqual(ctx.send.call_args.kwargs['allowed_mentions'], 'no-pings')
        await ns['draftstaller'](ctx, 'all')
        pages, label = ns['DraftStallerView'].call_args.args
        self.assertIn('<@99>', pages[0][0])
        self.assertEqual(label, 'All-Time')

    async def test_empty_history_is_explained(self):
        ns = dict(rank_stallers=rank_stallers, _load_pick_time_history=lambda: [])
        functions(ns, 'draftstaller')
        ctx = NS(send=AsyncMock())
        await ns['draftstaller'](ctx, 'all')
        self.assertIn('No timed picks', ctx.send.call_args.args[0])
