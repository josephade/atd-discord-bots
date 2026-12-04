import ast
import re
import unittest
from pathlib import Path


def load(*names):
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {'re': re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'bot.py', 'exec'), ns)
    return ns


ROSTER = [
    ['Charlotte Hornets', 'Year', '', 'New Orleans Pelicans', 'Year'],
    ['Derrick Rose', '2010-11', '', 'Chris Paul', '2008-09'],
    ['Larry Johnson', '1992-93', '', '', ''],
]


class RosterLookupTests(unittest.TestCase):
    def setUp(self):
        self.ns = load('_find_team_roster', '_find_team_roster_with_pos')

    def test_full_name_match(self):
        name, players = self.ns['_find_team_roster'](ROSTER, 'New Orleans Pelicans')
        self.assertEqual(name, 'New Orleans Pelicans')
        self.assertEqual([p['name'] for p in players], ['Chris Paul'])

    def test_nickname_fallback_finds_other_city(self):
        name, players = self.ns['_find_team_roster'](ROSTER, 'New Orleans Hornets')
        self.assertEqual(name, 'Charlotte Hornets')
        self.assertEqual([p['name'] for p in players], ['Derrick Rose', 'Larry Johnson'])
        self.assertEqual(self.ns['_find_team_roster_with_pos'](ROSTER, 'New Orleans Hornets')[2:], (1, 1))

    def test_ambiguous_nickname_is_not_guessed(self):
        tab = [['LSU Tigers', 'Year', 'Memphis Tigers', 'Year'], ['A', '1', 'B', '2']]
        self.assertEqual(self.ns['_find_team_roster'](tab, 'Auburn Tigers'), (None, []))


class DrafterParsingTests(unittest.TestCase):
    def setUp(self):
        self.parse = load('_parse_lotto_drafters')['_parse_lotto_drafters']

    def test_unresolved_mention_leftovers_are_dropped(self):
        self.assertEqual(self.parse('@Crispy  <@1178791705747652678>'), ['Crispy'])
        self.assertEqual(self.parse('<@733486022343655518> @Sorslab'), ['Sorslab'])

    def test_normal_names_kept(self):
        self.assertEqual(self.parse('@Soapz @CCarp'), ['Soapz', 'CCarp'])
        self.assertEqual(self.parse('@Clips(mk)'), ['Clips'])


if __name__ == '__main__':
    unittest.main()
