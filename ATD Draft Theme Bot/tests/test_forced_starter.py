import asyncio
import copy
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from themes.forced_starter import ForcedStarterTheme, POINTS, resolve
from themes.base import DraftContext
import db


POOL = ['Rick Barry', 'Mark Price', 'Klay Thompson', 'Chauncey Billups', 'Larry Nance Sr.', 'Pau Gasol']


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path_patch = patch.object(db, 'DB_PATH', str(Path(self.directory.name) / 'draft.db'))
        path_patch.start()
        self.addCleanup(path_patch.stop)
        db.init_db()
        self.theme = ForcedStarterTheme()
        ident = db.create_draft(10, 20, 'forced_starter', 'Test', self.theme.default_settings())
        self.ctx = DraftContext(None, ident)
        self.members = [SimpleNamespace(id=i, display_name=f'GM {i}', bot=False) for i in range(1, 8)]
        self.text = '<@1> <@2>\n<@3>\n<@4> <@5> <@6>'

    async def test_lines_register_solo_duo_and_trio_atomically_and_repeat_safely(self):
        message = await self.theme.register_teams(self.ctx, self.text, self.members)
        self.assertIn('6 GMs across 3 teams', message)
        self.assertEqual(self.ctx.state['forced_duos'], {'1': ['1', '2'], '4': ['4', '5', '6']})
        repeated = await self.theme.register_teams(self.ctx, self.text, self.members)
        self.assertIn('0 new GMs', repeated)
        self.assertEqual(len(self.ctx.drafters()), 6)

    async def test_invalid_or_duplicate_line_registers_nobody(self):
        for text in ('<@1>\n<@2> <@3> <@4> <@5>', '<@1> <@2>\n<@2>', '<@1>\n@unresolved'):
            with self.assertRaises(ValueError):
                await self.theme.register_teams(self.ctx, text, self.members)
            self.assertEqual(self.ctx.drafters(), [])

    async def test_previously_registered_individuals_are_grouped_by_lines(self):
        for member in self.members[:6]:
            db.add_drafter(self.ctx.draft_id, member.id, member.display_name)
        message = await self.theme.register_teams(self.ctx, self.text, self.members)
        self.assertIn('6 GMs across 3 teams', message)
        self.assertEqual(len(self.ctx.drafters()), 6)

    async def test_partial_existing_team_cannot_be_overwritten(self):
        await self.theme.register_teams(self.ctx, self.text, self.members)
        before = self.ctx.state
        with self.assertRaises(ValueError):
            await self.theme.register_teams(self.ctx, '<@1> <@7>', self.members)
        self.assertEqual(self.ctx.state, before)
        self.assertEqual(len(self.ctx.drafters()), 6)

    async def test_open_session_does_not_accept_roster_replacement(self):
        db.update_draft_state(self.ctx.draft_id, {'forced_opened': True})
        with self.assertRaises(ValueError):
            await self.theme.register_teams(self.ctx, self.text, self.members)
        self.assertEqual(self.ctx.drafters(), [])


class AllocationTests(unittest.TestCase):
    def test_unique_first_choices_locked_and_all_votes_count(self):
        ballots = {'1': POOL[:5], '2': [POOL[1], POOL[0], *POOL[2:5]]}
        r = resolve(POOL, ballots, 'fixed')
        self.assertEqual(r['assignments']['1']['player'], POOL[0])
        self.assertEqual(r['assignments']['2']['player'], POOL[1])
        self.assertEqual(r['points'][POOL[0]], 13)
        self.assertEqual(sum(r['points'].values()), 2 * sum(POINTS))

    def test_shared_choices_give_unique_players_and_random_fallback(self):
        ballots = {str(i): POOL[:5] for i in range(6)}
        r = resolve(POOL, ballots, 'fixed')
        self.assertEqual(len({v['player'] for v in r['assignments'].values()}), 6)
        self.assertEqual(sorted(v['choice'] or 6 for v in r['assignments'].values()), [1, 2, 3, 4, 5, 6])
        self.assertEqual([r['assignments'][uid]['points'] for uid in r['order']], sorted(r['points'].values()))
        self.assertEqual(r, resolve(POOL, ballots, 'fixed'))

    def test_first_choice_beats_every_lower_choice(self):
        ballots = {'1': POOL[:5], '2': POOL[:5], '3': [POOL[1], POOL[5], *POOL[2:5]]}
        r = resolve(POOL, ballots, 'tie')
        self.assertEqual(r['assignments']['3']['player'], POOL[1])
        self.assertEqual(sum(v['player'] == POOL[0] for v in r['assignments'].values()), 1)

    def test_tie_draw_is_not_fixed_to_first_gm(self):
        winners = {next(uid for uid, row in resolve(POOL, {'1': POOL[:5], '2': POOL[:5]}, str(i))['assignments'].items()
                        if row['player'] == POOL[0]) for i in range(40)}
        self.assertEqual(winners, {'1', '2'})


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.theme = ForcedStarterTheme()
        self.state = dict(forced_pool=POOL[:], forced_opened=True, forced_ballots={}, forced_participants=['1', '2'])
        self.people = [dict(user_id=1), dict(user_id=2)]
        self.channel = SimpleNamespace(guild=SimpleNamespace(id=10), send=AsyncMock())
        self.ctx = SimpleNamespace(draft_id=9191, draft=dict(status='active', guild_id=10), state=self.state,
                                  drafters=lambda: self.people, save_state=lambda state: None,
                                  bot=SimpleNamespace(get_channel=lambda _: self.channel), dm=AsyncMock(return_value=True),
                                  announce=AsyncMock())

    async def submit(self, who, ballot=None):
        return await self.theme.on_list(self.ctx, self.people[who], '\n'.join(ballot or POOL[:5]))

    async def test_latest_list_replaces_and_not_double_counted(self):
        await self.submit(0)
        await self.submit(0, list(reversed(POOL[:5])))
        self.assertEqual(len(self.state['forced_ballots']), 1)
        self.assertEqual(self.state['forced_ballots']['1'][0], POOL[4])
        text = self.channel.send.call_args.args[0]
        self.assertIn('updated', text)
        self.assertIn('1 teams left', text)
        self.assertNotIn('Barry', text)

    async def test_commissioner_list_updates_shared_team_and_notifies_every_member(self):
        self.state['forced_duos'] = {'1': ['1', '2']}
        self.ctx.message = SimpleNamespace(author=SimpleNamespace(id=99))
        reply = await self.theme.admin_submit_list(self.ctx, '<@2>', '\n'.join(POOL[:5]))
        self.assertIn('List saved', reply)
        self.assertEqual(self.state['forced_ballots'], {'1': POOL[:5]})
        self.assertEqual(self.state['forced_submitted_by']['1'], '99')
        self.assertEqual({call.args[0] for call in self.ctx.dm.call_args_list}, {1, 2})
        await self.theme.admin_submit_list(self.ctx, '<@1>', '\n'.join(reversed(POOL[:5])))
        self.assertEqual(self.state['forced_ballots']['1'], list(reversed(POOL[:5])))
        self.assertEqual(len(self.state['forced_ballots']), 1)

    async def test_commissioner_list_rejects_unknown_gm_and_closed_submissions(self):
        self.ctx.message = SimpleNamespace(author=SimpleNamespace(id=99))
        reply = await self.theme.admin_submit_list(self.ctx, '<@999>', '\n'.join(POOL[:5]))
        self.assertIn('registered', reply)
        self.ctx.draft['status'] = 'complete'
        reply = await self.theme.admin_submit_list(self.ctx, '<@1>', '\n'.join(POOL[:5]))
        self.assertIn('closed', reply)
        self.assertEqual(self.state['forced_ballots'], {})

    async def test_invalid_list_preserves_previous(self):
        await self.submit(0)
        before = copy.deepcopy(self.state)
        for ballot in (POOL[:4], [POOL[0]] * 5, ['Unknown', *POOL[:4]]):
            await self.submit(0, ballot)
            self.assertEqual(self.state, before)

    async def test_close_requires_every_submission_and_never_rerolls(self):
        await self.submit(0)
        with self.assertRaises(ValueError):
            await self.theme.close(self.ctx)
        self.assertNotIn('forced_result', self.state)
        await self.submit(1)
        await self.theme.close(self.ctx)
        result = copy.deepcopy(self.state['forced_result'])
        await self.theme.close(self.ctx)
        self.assertEqual(self.state['forced_result'], result)
        saved = copy.deepcopy(self.state['forced_ballots'])
        self.assertIn('closed', await self.submit(0))
        self.assertEqual(self.state['forced_ballots'], saved)

    async def test_concurrent_close_and_submit_have_one_saved_result(self):
        await self.submit(0)
        await self.submit(1)
        await asyncio.gather(self.theme.close(self.ctx), self.submit(0, list(reversed(POOL[:5]))))
        expected = resolve(POOL, self.state['forced_ballots'], self.state['forced_result']['seed'])
        self.assertEqual(self.state['forced_result'], expected)

    async def test_lists_report_has_every_list_without_demand_table(self):
        await self.submit(0)
        text = await self.theme.current_round_lists(self.ctx)
        self.assertIn('<@1>', text)
        self.assertIn('<@2>', text)
        self.assertIn('Not submitted', text)
        self.assertIn('1. Rick Barry (8 points)', text)
        self.assertNotIn('Player demand points', text)
        self.assertIn('Rick Barry: **8 points**', await self.theme.points_report(self.ctx))

    async def test_pool_locked_and_start_cannot_wipe_ballots(self):
        await self.submit(0)
        with self.assertRaises(ValueError):
            await self.theme.set_pool(self.ctx, '\n'.join(POOL))
        with self.assertRaises(ValueError):
            await self.theme.start(self.ctx)
        self.assertIn('1', self.state['forced_ballots'])

    async def test_start_dms_pool_and_preserves_registration(self):
        self.ctx.draft['status'] = 'setup'
        self.state.clear()
        self.state['forced_pool'] = POOL[:]
        await self.theme.start(self.ctx)
        self.assertEqual(self.ctx.dm.await_count, 2)
        self.assertEqual(self.state['forced_participants'], ['1', '2'])
        self.assertIn('Rick Barry', self.ctx.dm.call_args.args[1])
        opening_messages = '\n'.join(call.args[1] for call in self.ctx.dm.call_args_list)
        self.assertIn('How you get your forced starter', opening_messages)
        self.assertIn('the winner is randomized', opening_messages)
        self.assertIn('random player from the remaining pool', opening_messages)

    async def test_tampered_participant_list_blocks_close(self):
        await self.submit(0)
        await self.submit(1)
        self.people.append(dict(user_id=3))
        with self.assertRaises(ValueError):
            await self.theme.close(self.ctx)

    async def test_preview_partial_lists_never_saves_or_closes(self):
        await self.submit(0)
        before = copy.deepcopy(self.state)
        self.ctx.save_state = AsyncMock()
        text = await self.theme.preview(self.ctx)
        self.assertIn('TRIAL PREVIEW', text)
        self.assertIn('1 teams have not submitted', text)
        self.assertIn('<@2>', text)
        self.assertIn('no list — if they miss the deadline', text)
        self.assertIn('Rick Barry', text)
        self.assertEqual(self.state, before)
        self.ctx.save_state.assert_not_called()
        self.assertFalse(self.theme.is_pick_phase_complete(self.ctx))

    async def test_preview_before_deadline_includes_every_team_without_lists(self):
        before = copy.deepcopy(self.state)
        text = await self.theme.preview(self.ctx)
        self.assertIn('<@1>', text)
        self.assertIn('<@2>', text)
        self.assertEqual(text.count('no list — if they miss the deadline'), 2)
        self.assertEqual(self.state, before)

    async def test_preview_after_close_shows_actual_saved_draw(self):
        await self.submit(0)
        await self.submit(1)
        await self.theme.close(self.ctx)
        before = copy.deepcopy(self.state)
        text = await self.theme.preview(self.ctx)
        self.assertIn('actual saved results', text)
        self.assertIn(self.theme.results_text(before), text)
        self.assertEqual(self.state, before)

    def duo_members(self, *ids):
        return [SimpleNamespace(id=uid, display_name=f'GM {uid}', bot=False) for uid in ids]

    async def test_either_partner_edits_one_shared_list_and_notifies_the_other(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.ctx.dm.reset_mock()
        await self.submit(0)
        self.ctx.dm.assert_awaited_once()
        self.assertEqual(self.ctx.dm.call_args.args[0], 2)
        self.assertIn('Rick Barry', self.ctx.dm.call_args.args[1])
        self.ctx.dm.reset_mock()
        await self.submit(1, list(reversed(POOL[:5])))
        self.assertEqual(list(self.state['forced_ballots']), ['1'])
        self.assertEqual(self.state['forced_ballots']['1'][0], POOL[4])
        self.assertEqual(self.ctx.dm.call_args.args[0], 1)
        self.assertEqual(await self.theme.on_status(self.ctx, self.people[0]),
                         await self.theme.on_status(self.ctx, self.people[1]))
        self.assertIn('0 teams left', self.channel.send.call_args.args[0])

    async def test_duo_counts_once_for_points_assignment_and_reports(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        await self.submit(0)
        await self.submit(1)
        await self.theme.close(self.ctx)
        result = self.state['forced_result']
        self.assertEqual(len(result['assignments']), 1)
        self.assertEqual(sum(result['points'].values()), sum(POINTS))
        self.assertEqual(len(result['order']), 1)
        report = await self.theme.current_round_lists(self.ctx)
        self.assertIn('1/1 team lists', report)
        self.assertEqual(report.count('1. Rick Barry'), 1)
        self.assertIn('<@1> / <@2>', report)
        self.assertIn('<@1> / <@2>', self.theme.results_text(self.state))

    async def test_linking_existing_solo_lists_retains_the_latest_and_counts_once(self):
        await self.submit(0)
        await self.submit(1, list(reversed(POOL[:5])))
        self.state['forced_ballot_times'] = {'1': 100, '2': 200}
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.assertEqual(self.state['forced_ballots'], {'1': list(reversed(POOL[:5]))})
        self.assertEqual(self.state['forced_submitted_by']['1'], '2')
        self.assertEqual(self.state['forced_ballot_times'], {'1': 200})

    async def test_legacy_solo_lists_without_timestamps_keep_first_mentioned_gm(self):
        self.state['forced_ballots'] = {'1': POOL[:5], '2': list(reversed(POOL[:5]))}
        response = await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.assertEqual(self.state['forced_ballots'], {'1': POOL[:5]})
        self.assertIn('saved list from <@1>', response)

    async def test_partner_dm_failure_keeps_shared_list_and_warns_submitter(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.ctx.dm.return_value = False
        response = await self.submit(1)
        self.assertEqual(self.state['forced_ballots']['1'], POOL[:5])
        self.assertIn('could not DM your partner', response)

    async def test_existing_duos_and_closed_results_cannot_be_reassigned(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.assertIn('already share', await self.theme.set_duo(self.ctx, self.duo_members(2, 1)))
        with self.assertRaises(ValueError):
            await self.theme.set_duo(self.ctx, self.duo_members(2, 3))
        await self.submit(0)
        await self.theme.close(self.ctx)
        before = copy.deepcopy(self.state)
        with self.assertRaises(ValueError):
            await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.assertEqual(self.state, before)

    async def test_simultaneous_partner_updates_leave_one_complete_ballot(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        await asyncio.gather(self.submit(0), self.submit(1, list(reversed(POOL[:5]))))
        self.assertEqual(len(self.state['forced_ballots']), 1)
        self.assertIn(self.state['forced_ballots']['1'], [POOL[:5], list(reversed(POOL[:5]))])
        self.assertEqual(self.ctx.dm.await_count, 4)

    async def test_solo_and_duo_require_two_ballots_and_count_points_twice(self):
        self.people.append(dict(user_id=3))
        self.state['forced_participants'].append('3')
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        await self.submit(0)
        self.assertIn('1 teams left', self.channel.send.call_args.args[0])
        with self.assertRaises(ValueError):
            await self.theme.close(self.ctx)
        await self.theme.on_list(self.ctx, self.people[2], '\n'.join(reversed(POOL[:5])))
        await self.theme.close(self.ctx)
        self.assertEqual(len(self.state['forced_result']['order']), 2)
        self.assertEqual(sum(self.state['forced_result']['points'].values()), 2 * sum(POINTS))

    async def test_new_partner_is_registered_and_can_submit_in_an_open_session(self):
        def add(draft_id, uid, display_name, seat_index):
            self.people.append(dict(user_id=uid))
        with patch('themes.forced_starter.db.add_drafter', side_effect=add) as register:
            await self.theme.set_duo(self.ctx, self.duo_members(1, 3))
        register.assert_called_once()
        self.assertIn('3', self.state['forced_participants'])
        await self.theme.on_list(self.ctx, self.people[2], '\n'.join(POOL[:5]))
        self.assertIn('1', self.state['forced_ballots'])
        self.assertNotIn('3', self.state['forced_ballots'])

    async def test_configured_prices_show_in_pool_shared_lists_and_results(self):
        self.state['forced_prices'] = {POOL[0]: 21, POOL[1]: 20}
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        self.ctx.dm.reset_mock()
        response = await self.submit(0, [POOL[0] + ' $21', *POOL[1:5]])
        self.assertIn('Rick Barry — $21', response)
        self.assertIn('Rick Barry — $21', self.ctx.dm.call_args.args[1])
        self.assertEqual(self.state['forced_ballots']['1'], POOL[:5])
        self.assertIn('Mark Price — $20', self.theme.pool_text(self.ctx))
        self.assertIn('Rick Barry — $21', await self.theme.current_round_lists(self.ctx))
        self.assertIn('Rick Barry — $21', await self.theme.on_status(self.ctx, self.people[1]))
        await self.theme.close(self.ctx)
        self.assertIn('Rick Barry — $21', self.theme.results_text(self.state))
        self.assertEqual(sum(self.state['forced_result']['points'].values()), sum(POINTS))

    async def test_pool_price_input_is_stored_separately_from_player_names(self):
        self.ctx.draft['status'] = 'setup'
        await self.theme.set_pool(self.ctx, '\n'.join(name + ' $21' for name in POOL))
        self.assertEqual(self.state['forced_pool'], POOL)
        self.assertEqual(self.state['forced_prices'][POOL[0]], 21)
        await self.theme.set_pool(self.ctx, '\n'.join(POOL))
        self.assertEqual(self.state['forced_prices'][POOL[0]], 21)

    async def test_trio_third_gm_can_update_and_both_teammates_receive_choices(self):
        self.people.append(dict(user_id=3))
        self.state['forced_participants'].append('3')
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2, 3))
        self.ctx.dm.reset_mock()
        await self.theme.on_list(self.ctx, self.people[2], '\n'.join(POOL[:5]))
        self.assertEqual({call.args[0] for call in self.ctx.dm.call_args_list}, {1, 2})
        self.assertTrue(all('Rick Barry' in call.args[1] for call in self.ctx.dm.call_args_list))
        self.assertIn('0 teams left', self.channel.send.call_args.args[0])
        await self.theme.close(self.ctx)
        self.assertEqual(len(self.state['forced_result']['assignments']), 1)
        self.assertEqual(sum(self.state['forced_result']['points'].values()), sum(POINTS))
        self.assertIn('<@1> / <@2> / <@3>', self.theme.results_text(self.state))

    async def test_existing_duo_can_expand_to_trio_preserving_latest_list(self):
        self.people.append(dict(user_id=3))
        self.state['forced_participants'].append('3')
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        await self.submit(0)
        await self.theme.on_list(self.ctx, self.people[2], '\n'.join(reversed(POOL[:5])))
        self.state['forced_ballot_times'] = {'1': 100, '3': 200}
        await self.theme.set_duo(self.ctx, self.duo_members(3, 2, 1))
        self.assertEqual(self.state['forced_ballots'], {'1': list(reversed(POOL[:5]))})
        self.assertEqual(self.state['forced_duos']['1'], ['3', '2', '1'])
        for person in self.people:
            self.assertIn(POOL[4], await self.theme.on_status(self.ctx, person))

    async def test_four_members_duplicate_members_and_incomplete_team_merge_are_rejected(self):
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2))
        for ids in ((1, 2, 3, 4), (1, 2, 2), (1, 3, 4)):
            with self.assertRaises(ValueError):
                await self.theme.set_duo(self.ctx, self.duo_members(*ids))

    async def test_one_blocked_teammate_does_not_prevent_the_other_trio_dm(self):
        self.people.append(dict(user_id=3))
        self.state['forced_participants'].append('3')
        await self.theme.set_duo(self.ctx, self.duo_members(1, 2, 3))
        self.ctx.dm.reset_mock()
        self.ctx.dm.side_effect = [False, True]
        response = await self.submit(0)
        self.assertEqual([call.args[0] for call in self.ctx.dm.call_args_list], [2, 3])
        self.assertIn('could not DM your partner', response)
        self.assertEqual(self.state['forced_ballots']['1'], POOL[:5])

    async def test_four_hour_deadline_is_shared_in_dms_and_public_updates(self):
        self.ctx.draft['status'] = 'setup'
        self.state.pop('forced_opened')
        with patch('themes.forced_starter.time.time', return_value=1000):
            await self.theme.start(self.ctx)
        self.assertEqual(self.state['forced_deadline'], 15400)
        for call in self.ctx.dm.call_args_list:
            self.assertIn('4 hours', call.args[1])
            self.assertIn('<t:15400:R>', call.args[1])
        self.ctx.draft['status'] = 'active'
        with patch('themes.forced_starter.time.time', return_value=2000):
            response = await self.submit(0)
            self.assertIn('<t:15400:R>', response)
            self.assertIn('<t:15400:R>', self.channel.send.call_args.args[0])
            self.assertIn('<t:15400:R>', await self.theme.on_status(self.ctx, self.people[0]))
            await self.theme.resume_timers(self.ctx)
        self.assertEqual(self.state['forced_deadline'], 15400)

    async def test_expired_countdown_shows_timer_ended(self):
        self.state['forced_deadline'] = 1000
        with patch('themes.forced_starter.time.time', return_value=1001):
            status = await self.theme.on_status(self.ctx, self.people[0])
        self.assertIn('four-hour submission timer has ended', status)
        self.assertNotIn('<t:1000:R>', status)

    async def test_deadline_locks_edits_and_missing_team_gets_random_fallback_on_close(self):
        await self.submit(0)
        self.state['forced_deadline'] = 1000
        before = copy.deepcopy(self.state['forced_ballots'])
        with patch('themes.forced_starter.time.time', return_value=1001):
            self.assertIn('lists are locked', await self.submit(1))
            self.assertEqual(self.state['forced_ballots'], before)
            await self.theme.close(self.ctx)
        result = self.state['forced_result']
        self.assertEqual(len(result['assignments']), 2)
        self.assertIsNone(result['assignments']['2']['choice'])
        self.assertEqual(sum(result['points'].values()), sum(POINTS))
        self.assertEqual(self.state['forced_random_fallback'], ['2'])

    async def test_expired_session_with_no_lists_previews_and_assigns_everyone(self):
        self.state['forced_deadline'] = 1000
        with patch('themes.forced_starter.time.time', return_value=1001):
            preview = await self.theme.preview(self.ctx)
            self.assertIn('random remaining starters in this preview', preview)
            await self.theme.close(self.ctx)
        self.assertEqual(len(self.state['forced_result']['assignments']), 2)
        self.assertTrue(all(row['choice'] is None for row in self.state['forced_result']['assignments'].values()))

    async def test_expiry_notices_only_missing_teams_and_do_not_repeat_on_recovery(self):
        await self.submit(0)
        self.ctx.dm.reset_mock()
        self.state['forced_deadline'] = 1000
        with patch('themes.forced_starter.time.time', return_value=1001):
            await self.theme.expire(self.ctx)
            await self.theme.resume_timers(self.ctx)
        self.ctx.dm.assert_awaited_once()
        self.assertEqual(self.ctx.dm.call_args.args[0], 2)
        self.ctx.announce.assert_awaited_once()
