import ast
from pathlib import Path
import re
import unittest


class MobilePickFormatTests(unittest.TestCase):
    def test_colon_prefix_trailing_year_and_dollar_sign(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
        nodes = [n for n in tree.body if
            isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('_PICK_RE', '_PRICE_RE') for t in n.targets)
            or isinstance(n, ast.FunctionDef) and n.name in ('_extract_price', '_extract_player_name')]
        ns = {'re': re}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'parser', 'exec'), ns)
        for prefix in ('46:', '46: ', '46.', '46. '):
            raw = prefix + "<:Cavs:123> Damian Lillard 20' 22$"
            match = ns['_PICK_RE'].match(raw)
            self.assertIsNotNone(match)
            self.assertEqual(int(match[1]), 46)
            self.assertEqual(ns['_extract_price'](match[2]), 22)
            self.assertEqual(ns['_extract_player_name'](match[2]), 'Damian Lillard')
