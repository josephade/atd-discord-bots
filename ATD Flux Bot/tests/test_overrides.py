import copy
import json
import tempfile
import unittest
from pathlib import Path
from overrides import select_plan, plan_values, load_plan, mark_applied, prepare_scheduled_plan, mark_scheduled_applied
from unittest.mock import patch


class OverrideTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(id='one-time', status='pending', channel_id=99, spreadsheet_id='sheet', worksheet_gid=123, round=4, vol=3,
                         players=[dict(player='Peja Stojakovic', previous_price=15, target_price=14, drop=1, value=14.070139298493)])
        self.rows = [['Player', 'Value', 'Round 2', 'Round 3'], ['Peja Stojaković', '$16', '$16', '$15'], ['Someone Else', '$10', '$10', '$9']]
        self.scope = dict(channel_id=99, spreadsheet_id='sheet', worksheet_gid=123, round_number=4, vol=3)

    def test_decimal_targets_and_unique_exact_normalized_name(self):
        self.assertEqual(plan_values(self.plan, self.rows, **self.scope), {1: 14.070139298493})

    def test_concurrent_conference_plans_are_selected_and_consumed_independently(self):
        other = {**copy.deepcopy(self.plan), 'id': 'west', 'channel_id': 100}
        scope = {k:v for k,v in self.scope.items() if k != 'vol'}
        document = {'plans': [self.plan, other]}
        self.assertEqual(select_plan(document, **scope), self.plan)
        self.assertEqual(select_plan(document, **{**scope, 'channel_id': 100}), other)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plans.json'
            path.write_text(json.dumps(document))
            mark_applied(path, other, 'G')
            saved = load_plan(path)
            self.assertEqual(saved['plans'][0], self.plan)
            self.assertEqual(saved['plans'][1]['status'], 'applied')
            self.assertIsNone(select_plan(saved, **{**scope, 'channel_id': 100}))

    def test_first_flux_validates_against_starting_value(self):
        plan = {**self.plan, 'round': 2}
        rows = [['Player', 'Value'], ['Peja Stojakovic', '$15']]
        self.assertEqual(plan_values(plan, rows, **{**self.scope, 'round_number': 2}), {1: 14.070139298493})
        rows[1][1] = '$16'
        with self.assertRaises(ValueError):
            plan_values(plan, rows, **{**self.scope, 'round_number': 2})

    def test_other_channels_sheets_tabs_and_rounds_are_untouched(self):
        for key, value in [('channel_id', 100), ('spreadsheet_id', 'other'), ('worksheet_gid', 124), ('round_number', 5)]:
            self.assertEqual(plan_values(self.plan, self.rows, **{**self.scope, key: value}), {})
        applied = {**self.plan, 'status': 'applied'}
        self.assertEqual(plan_values(applied, self.rows, **self.scope), {})

    def test_increases_are_allowed_within_volatility_and_keep_decimal_rounding(self):
        plan = copy.deepcopy(self.plan)
        plan['players'][0].update(target_price=18, drop=-3, value=18.123456789)
        self.assertEqual(plan_values(plan, self.rows, **self.scope), {1: 18.123456789})
        plan['players'][0].update(target_price=19, drop=-4, value=19.123456789)
        with self.assertRaises(ValueError):
            plan_values(plan, self.rows, **self.scope)

    def test_invalid_or_changed_prices_fail_before_any_sheet_writes(self):
        for key, value in [('value', 14.7), ('value', float('nan')), ('value', 14.0), ('drop', 2), ('previous_price', 16)]:
            plan = copy.deepcopy(self.plan)
            plan['players'][0][key] = value
            with self.assertRaises(ValueError):
                plan_values(plan, self.rows, **self.scope)
        with self.assertRaises(ValueError):
            plan_values(self.plan, self.rows, **{**self.scope, 'vol': 4})
        with self.assertRaises(ValueError):
            plan_values(self.plan, self.rows + [self.rows[1]], **self.scope)

    def test_consumed_plan_remains_auditable_but_cannot_apply_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.json'
            path.write_text(json.dumps(self.plan))
            mark_applied(path, self.plan, 'G')
            saved = load_plan(path)
            self.assertEqual(saved['status'], 'applied')
            self.assertEqual(saved['applied_column'], 'G')
            self.assertEqual(plan_values(saved, self.rows, **self.scope), {})


class ScheduledIncreaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'schedule.json'
        self.schedule = dict(id='east', channel_id=99, spreadsheet_id='sheet', worksheet_gid=123,
                             rounds=[5, 6, 7, 8, 9], vol=3, min_increase=1, max_increase=3,
                             players=['Larry Bird', 'Kevin Durant'], round_plans={})
        self.path.write_text(json.dumps(self.schedule))
        self.rows = [['Player', 'Value', 'Round 4'], ['Larry Bird', 36, 35], ['Kevin Durant', 35, 33]]
        self.scope = dict(channel_id=99, spreadsheet_id='sheet', worksheet_gid=123, round_number=5, vol=3)

    def test_each_round_uses_previous_prices_and_retries_keep_the_same_draw(self):
        with patch('overrides.secrets.randbelow', side_effect=[0, 0, 2, 0]):
            first = prepare_scheduled_plan(self.path, self.rows, **self.scope)
        self.assertEqual([p['target_price'] for p in first['players']], [36, 36])
        with patch('overrides.secrets.randbelow', side_effect=AssertionError('Must reuse saved draw')):
            self.assertEqual(prepare_scheduled_plan(self.path, self.rows, **self.scope), first)
        mark_scheduled_applied(self.path, first, 'H')
        rows = [self.rows[0] + ['Round 5']] + [row + [36] for row in self.rows[1:]]
        with patch('overrides.secrets.randbelow', side_effect=[2, 0, 0, 0]):
            second = prepare_scheduled_plan(self.path, rows, **{**self.scope, 'round_number': 6})
        self.assertEqual([p['previous_price'] for p in second['players']], [36, 36])
        self.assertEqual([p['target_price'] for p in second['players']], [39, 37])
        saved = load_plan(self.path)
        self.assertEqual(saved['round_plans']['5']['status'], 'applied')
        self.assertEqual(saved['round_plans']['6']['status'], 'pending')

    def test_other_conferences_and_rounds_do_not_generate_or_change_plans(self):
        before = self.path.read_text()
        for key, value in [('channel_id', 100), ('worksheet_gid', 456), ('spreadsheet_id', 'other'),
                           ('round_number', 4), ('round_number', 10)]:
            self.assertIsNone(prepare_scheduled_plan(self.path, self.rows, **{**self.scope, key: value}))
        self.assertEqual(self.path.read_text(), before)

    def test_multiple_conferences_preserve_existing_draws_and_apply_independently(self):
        east = prepare_scheduled_plan(self.path, self.rows, **self.scope)
        saved_east = load_plan(self.path)
        west = {**self.schedule, 'id': 'west', 'channel_id': 100, 'worksheet_gid': 456,
                'round_plans': {}, 'excluded_players_by_round': {'5': ['Larry Bird']}}
        self.path.write_text(json.dumps({'schedules': [saved_east, west]}))
        west_scope = {**self.scope, 'channel_id': 100, 'worksheet_gid': 456}
        plan = prepare_scheduled_plan(self.path, self.rows, **west_scope)
        self.assertEqual([p['player'] for p in plan['players']], ['Kevin Durant'])
        mark_scheduled_applied(self.path, plan, 'H')
        document = load_plan(self.path)
        self.assertEqual(document['schedules'][0], saved_east)
        self.assertEqual(document['schedules'][1]['round_plans']['5']['status'], 'applied')
        self.assertEqual(prepare_scheduled_plan(self.path, self.rows, **self.scope), east)

    def test_duplicate_matching_schedules_fail_without_saving(self):
        self.path.write_text(json.dumps({'schedules': [self.schedule, self.schedule]}))
        before = self.path.read_text()
        with self.assertRaises(ValueError):
            prepare_scheduled_plan(self.path, self.rows, **self.scope)
        self.assertEqual(self.path.read_text(), before)

    def test_invalid_player_or_range_does_not_save_partial_draw(self):
        before = self.path.read_text()
        with self.assertRaises(ValueError):
            prepare_scheduled_plan(self.path, self.rows[:2], **self.scope)
        self.assertEqual(self.path.read_text(), before)
        with self.assertRaises(ValueError):
            prepare_scheduled_plan(self.path, self.rows, **{**self.scope, 'vol': 4})
        self.assertEqual(self.path.read_text(), before)
