"""Historical owner labels must agree with linked-profile merchant queries."""
import unittest

from aliases import DRAFTER_ALIASES
from test_wins import command_namespace


class MerchantOwnerAliasesTests(unittest.TestCase):
    def setUp(self):
        self.ns = command_namespace()
        self.ns['DRAFTER_ALIASES'] = DRAFTER_ALIASES
        self.drafters = [{'name': name} for name in
                         ('TelluricSolid31', 'CeoKelvin', 'CEOOfKobeFans', 'Other GM')]

    def test_solid_historical_titles_resolve_to_linked_identity(self):
        resolve = self.ns['_make_drafter_resolver'](self.drafters)
        for label in ('Solid(Telluric)', 'Solid31 (#1 Military Fellow)',
                      'Solid31(#1 Veteran Fellow)', 'TelluricSolid31'):
            self.assertEqual(resolve(label), 'TelluricSolid31')

    def test_ambiguous_parentheses_remain_unmerged(self):
        resolve = self.ns['_make_drafter_resolver'](self.drafters)
        label = 'Solid(Other GM)'
        self.assertEqual(resolve(label), label)

    def test_actual_sheet_identity_takes_precedence(self):
        resolve = self.ns['_make_drafter_resolver'](
            self.drafters + [{'name': 'Solid(Other GM)'}])
        self.assertEqual(resolve('Solid(Other GM)'), 'Solid(Other GM)')

    def test_case_sensitive_ceo_identity_is_preserved(self):
        resolve = self.ns['_make_drafter_resolver'](self.drafters)
        self.assertEqual(resolve('CEO'), 'CEOOfKobeFans')
        self.assertEqual(resolve('CEO(Old title)'), 'CEOOfKobeFans')

    def test_kawhi_combines_aliases_without_duplicate_cogm_credit(self):
        history = {
            'ATD 100': {'Team A': {'drafters': ['Solid(Telluric)', 'Solid31'],
                                  'players': [{'name': 'Kawhi Leonard'}]}},
            'ATD 101': {'Team B': {'drafters': ['TelluricSolid31'],
                                  'players': [{'name': 'Kawhi Leonard'}]}},
        }
        index = self.ns['_build_player_drafter_index'](self.drafters, history)
        self.assertEqual(index['kawhileonard']['counts'], {'TelluricSolid31': 2})
        self.assertEqual(self.ns['_get_drafter_players'](
            'TelluricSolid31', history, self.drafters), {'Kawhi Leonard': 2})

    def test_unique_decorations_and_typographic_quotes(self):
        resolve = self.ns['_make_drafter_resolver']([
            {'name': name} for name in ('DQ', 'Sam', 'M.', 'Boneless', 'Cruz', 'Hash')])
        for label, expected in [('DQ🦆', 'DQ'), ("Sam'", 'Sam'), ('m•', 'M.'),
                                ('Ashrith’s dirt', 'Boneless'), ('Aura Cruz', 'Cruz'),
                                ('! Ha Sh', 'Hash')]:
            self.assertEqual(resolve(label), expected)

    def test_normalized_collision_and_emoji_only_remain_unknown(self):
        resolve = self.ns['_make_drafter_resolver']([
            {'name': 'A-B'}, {'name': 'AB'}, {'name': 'CeoKelvin'},
            {'name': 'CEOOfKobeFans'}])
        self.assertEqual(resolve('A.B'), 'A.B')
        self.assertEqual(resolve('🦆'), '🦆')
        self.assertEqual(resolve('C.E.O.'), 'C.E.O.')
        self.assertEqual(resolve('CEO'), 'CEOOfKobeFans')
        self.assertEqual(resolve('Ceo'), 'CeoKelvin')

    def test_numeric_owner_needs_verified_link_and_supports_old_label(self):
        resolve = self.ns['_make_drafter_resolver'](
            self.drafters, {'123456789012345678': {'sheet_name': 'Solid(Telluric)'}})
        for label in ('123456789012345678>', '<@123456789012345678>',
                      '<@!123456789012345678>'):
            self.assertEqual(resolve(label), 'TelluricSolid31')
        self.assertEqual(resolve('999999999999999999>'), '999999999999999999>')

    def test_owner_confirmed_historical_names(self):
        resolve = self.ns['_make_drafter_resolver']([
            {'name': name} for name in ('Esan', 'Vishawn', 'Rick')])
        for label, expected in [('fan', 'Esan'), ('Fan(Esan)', 'Esan'),
                                ('ASoapz', 'Vishawn'), ('ASoapz 💫', 'Vishawn'),
                                ('Dark Rick', 'Rick'), ('myst imo', 'Myst')]:
            self.assertEqual(resolve(label), expected)

    def test_mk_reversed_name_preserves_all_history_without_duplicate_credit(self):
        drafters=[{'name':'Mk(Clips)','draft_wins':{112:41,114:54}}]
        history={
            'ATD 112':{'Houston Rockets':{'drafters':['Mk','Clips(mk)','Mk(Clips)'],
                                        'players':[{'name':'Kawhi Leonard'}]}},
            'ATD 114':{'Charlotte Hornets':{'drafters':['Clips(mk)'],
                                          'players':[{'name':'Kawhi Leonard'}]}}
        }
        expected=[('ATD 112','Houston Rockets'),('ATD 114','Charlotte Hornets')]
        for name in ['Mk','Clips(mk)','Mk(Clips)']:
            self.assertEqual(self.ns['_drafter_team_history'](name,history,drafters),expected)
            self.assertTrue(self.ns['_drafter_match'](name,['Clips(mk)']))
        index=self.ns['_build_player_drafter_index'](drafters,history)
        self.assertEqual(index['kawhileonard']['counts'],{'Mk(Clips)':2})
        self.assertEqual(self.ns['_compute_seeds'](drafters,history)['Mk(Clips)'][114],(1,1))

    def test_rounded_win_ties_follow_official_seed_order(self):
        drafters=[{'name':'Ccarp','draft_wins':{114:55}},{'name':'Shadows','draft_wins':{114:55}},{'name':'Bony','draft_wins':{114:54}}]
        history={'ATD 114':{'Los Angeles Lakers':{'drafters':['Ccarp']},'Portland Trail Blazers':{'drafters':['Shadows']},
                            'Dallas Mavericks':{'drafters':['Bony']}}}
        seeds=self.ns['_compute_seeds'](drafters,history)
        self.assertEqual((seeds['Shadows'][114],seeds['Ccarp'][114],seeds['Bony'][114]),((1,3),(2,3),(3,3)))

    def test_history_matches_merchant_registry_and_leaves_ambiguous_names_separate(self):
        drafters=self.drafters+[{'name':'Hash'},{'name':'M.'}]
        history={'ATD 114':{
            'Team A':{'drafters':['Solid(Telluric)','Solid31','TelluricSolid31']},
            'Team B':{'drafters':['! Ha Sh']},
            'Team C':{'drafters':['m•']},
            'Ambiguous':{'drafters':['Solid(Other GM)']},
            'CEO team':{'drafters':['CEO']},
            'Ceo team':{'drafters':['Ceo']}
        }}
        for name,team in [('TelluricSolid31','Team A'),('Hash','Team B'),('M.','Team C'),
                          ('CEOOfKobeFans','CEO team'),('CeoKelvin','Ceo team')]:
            self.assertEqual(self.ns['_drafter_team_history'](name,history,drafters),[('ATD 114',team)])
