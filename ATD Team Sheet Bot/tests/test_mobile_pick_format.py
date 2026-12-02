import ast
from pathlib import Path
import re
import unittest


class MobilePickFormatTests(unittest.TestCase):
    def test_colon_prefix_price_and_trailing_apostrophe_year(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
        names = {'_PICK_RE', '_PRICE_RE', '_YEAR_RE', '_CUSTOM_EMOJI_RE', '_BENCH_POS_RE', '_BENCH_RE', '_POSITION_RE'}
        nodes = [n for n in tree.body if
            isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)
            or isinstance(n, ast.FunctionDef) and n.name in ('_normalize_year', 'parse_message')]
        ns = {'re': re, 'EMOJI_TEAM_MAP': {'Cavs': 'Cleveland Cavaliers'}, 'UNICODE_EMOJI_MAP': {}}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'parser', 'exec'), ns)
        for prefix in ('46:', '46: ', '46.', '46. '):
            data, error = ns['parse_message'](prefix + "<:Cavs:123> Damian Lillard 20' 22$")
            self.assertIsNone(error)
            self.assertEqual(data['player'], 'Damian Lillard')
            self.assertEqual(data['price'], '$22')
            self.assertEqual(data['year'], '2019-20')
