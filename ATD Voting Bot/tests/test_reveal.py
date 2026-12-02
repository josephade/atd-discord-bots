import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from reveal import standings, record_text, gm_ids, comparison, ordinal, paired_standings, original_record_lines
from storage import Store


def rows():
    return [['Team', 'Wins'], ['decoy', '99'], [],
            ['', 'Team ', 'Wins', 'Losses', 'GM'],
            ['', '[Boston Celtics]', '49.4', '32.6', 'B'],
            ['', '[Iowa Hawkeyes]', '53.32721336', '28.67278664', 'A / B']]


class RevealTests(unittest.TestCase):
    def test_display_deductions_persist_and_are_scoped_to_draft_and_team(self):
        with TemporaryDirectory() as directory:
            path=directory+'/test.db';store=Store(path)
            store.set_reveal_deduction_note('115','Orlando Magic',16)
            store.set_reveal_deduction_note('115','Chicago Bulls',5)
            store.db.close();store=Store(path)
            self.assertEqual(store.reveal_deduction_note(115,'ORLANDO MAGIC'),'Win deduction: **−16 wins**.')
            self.assertEqual(store.reveal_deduction_note('115','Chicago Bulls'),'Win deduction: **−5 wins**.')
            self.assertIsNone(store.reveal_deduction_note('114','Orlando Magic'))
            self.assertIsNone(store.reveal_deduction_note('115','Los Angeles Lakers'))
            store.db.close()

    def test_paired_records_keep_original_owners_and_actual_records_after_rebalancing(self):
        before = [['Team', 'Wins', 'Losses', 'GM'], ['A', '51.5', '30.5', 'TR(25)'],
                  ['B', '45.4', '36.6', 'Kay(50)'], ['C', '40', '42', 'Other / Partner']]
        after = [['Team', 'Wins', 'Losses', 'GM'], ['C', '55', '27', 'WRONG GM'],
                 ['A', '29.07', '52.93', 'Other'], ['B', '0', '82', 'TR']]
        result = paired_standings(before, after)
        self.assertEqual([(r['team'], r['gm']) for r in result], [('C', 'Other / Partner'), ('A', 'TR'), ('B', 'Kay')])
        self.assertEqual(result[1]['original']['seed'], 1)
        self.assertEqual(result[1]['win_deduction'], 25)
        lines = original_record_lines(result[1], '114')
        self.assertIn('52-30 · 1st Seed', lines[0])
        self.assertIn('−25 wins', lines[1])
        self.assertNotIn('54-28', '\n'.join(lines))  # Final + deduction is not the original.
        self.assertIn('5-win deduction carries over to ATD 115', '\n'.join(original_record_lines(result[2], '114')))
        with TemporaryDirectory() as directory:
            store = Store(directory+'/test.db')
            store.set_reveal_sources('114', 'book', 1, 'book', 2)
            self.assertEqual(store.reveal_sources('114')['final_gid'], 2)
            self.assertIsNone(store.reveal_sources('113'))
            result[2]['gm_ids'] = [123]
            store.save_reveal_results('114', [result[2]], 'book', 2)
            saved = store.previous_reveal('115', 123)
            self.assertEqual(saved['carryover_wins'], 5)
            self.assertEqual(saved['original']['wins'], '45.4')
            store.db.close()

    def test_paired_tables_reject_missing_teams_and_preserve_non_numeric_nicknames(self):
        table = [['Team', 'Wins', 'Losses', 'GM'], ['A', '50', '32', 'Mk(Clips)']]
        self.assertEqual(paired_standings(table, table)[0]['gm'], 'Mk(Clips)')
        with self.assertRaisesRegex(ValueError, 'same teams'):
            paired_standings(table, [['Team', 'Wins', 'Losses', 'GM'], ['B', '50', '32', 'Mk']])

    def test_reusable_gm_aliases_preserve_history_and_do_not_change_voter_aliases(self):
        with TemporaryDirectory() as directory:
            store = Store(directory+'/test.db')
            store.set_gm_alias('KevTheDuck', 386543892356530177)
            store.set_gm_alias('Kev', 386543892356530177)
            self.assertEqual(gm_ids(dict(gm='KEV'), [], store.gm_aliases()), [386543892356530177])
            self.assertEqual(gm_ids(dict(gm='KevTheDuck'), [], store.gm_aliases()), [386543892356530177])
            store.set_reveal_mapping('113', 'Team', [123])
            self.assertEqual(store.reveal_mapping('113', 'Team'), [123])
            self.assertEqual(store.aliases(), {})
            store.db.close()

    def test_seed_ordinals_include_teens(self):
        self.assertEqual([ordinal(n) for n in (1, 2, 3, 11, 12, 13, 21, 22, 23, 29, 30, 32)],
                         ['1st', '2nd', '3rd', '11th', '12th', '13th', '21st', '22nd', '23rd', '29th', '30th', '32nd'])

    def test_final_table_sorted_by_unrounded_wins_not_decoy_or_display_rounding(self):
        result = standings(rows())
        self.assertEqual([(r['seed'], r['team']) for r in result], [(1, 'Iowa Hawkeyes'), (2, 'Boston Celtics')])
        self.assertEqual(result[0]['wins'], '53.32721336')
        self.assertEqual(record_text(result[0]), '53-29')

    def test_invalid_and_duplicate_tables_fail_instead_of_revealing_partial_results(self):
        for value in ('', '#REF!', 'NaN', 'Infinity', '-1'):
            data = rows(); data[-1][2] = value
            with self.assertRaises(ValueError): standings(data)
        with self.assertRaises(ValueError): standings(rows()+rows())
        with self.assertRaises(ValueError): standings(rows()+[rows()[-1]])

    def test_half_win_rounding_keeps_season_total(self):
        self.assertEqual(record_text(dict(wins='40.5', losses='41.5')), '41-41')

    def test_only_exact_complete_gm_mapping_credits_all_partners(self):
        members = [SimpleNamespace(id=i, name=name, display_name=name, global_name=None, bot=False)
                   for i, name in [(1, 'A'), (2, 'B'), (3, 'Long Name')]]
        self.assertEqual(gm_ids(dict(gm='A / B'), members, {}), [1, 2])
        self.assertEqual(gm_ids(dict(gm='Long Name'), members, {}), [3])
        self.assertEqual(gm_ids(dict(gm='A Unknown'), members, {}), [])
        self.assertEqual(gm_ids(dict(gm='A / Unknown'), members, {}), [])
        self.assertEqual(gm_ids(dict(gm='anything'), members, {}, [1, 2]), [1, 2])

    def test_live_verified_gm_overrides_stale_team_mapping(self):
        aliases={'cruz':742917574357942292,'masterpierround':187760619812945920}
        self.assertEqual(gm_ids(dict(gm='Cruz'),[],aliases,[187760619812945920]),[742917574357942292])

    def test_space_separated_cogms_require_every_identity(self):
        aliases={'mondon':1,'ccarp':2,'po':3}
        self.assertEqual(gm_ids(dict(gm='Mondon Ccarp Po'),[],aliases),[1,2,3])
        self.assertEqual(gm_ids(dict(gm='Mondon Unknown'),[],aliases),[])

    def test_history_idempotent_draft_specific_and_can_correct_mapping(self):
        with TemporaryDirectory() as directory:
            store = Store(directory+'/test.db')
            result = dict(team='Iowa Hawkeyes', wins='20', losses='62', gm='A', gm_ids=[1, 2])
            store.save_reveal_results('113', [result], 'sheet', 1)
            store.save_reveal_results('113', [result], 'sheet', 1)
            self.assertEqual(store.db.execute('SELECT COUNT(*) FROM reveal_results').fetchone()[0], 1)
            self.assertIsNone(store.previous_reveal('113', 1))
            previous = store.previous_reveal('114', 1)
            self.assertEqual(previous['wins'], '20')
            self.assertIn('improved by 30 wins', comparison(dict(wins='50'), previous, 1))
            store.set_reveal_mapping('113', 'Iowa Hawkeyes', [3])
            self.assertIsNone(store.previous_reveal('114', 1))
            self.assertIsNotNone(store.previous_reveal('114', 3))
            self.assertEqual(store.reveal_mapping('113', 'IOWA HAWKEYES'), [3])
            self.assertEqual(store.reveal_mapping('114', 'Iowa Hawkeyes'), [])
            store.db.close()
