import ast
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
NODES = [n for n in TREE.body if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_PRICE_RE' for t in n.targets)) or (isinstance(n, ast.FunctionDef) and n.name == '_extract_price')]
NSPACE = {'re': re}
exec(compile(ast.Module(body=NODES, type_ignores=[]), 'bot.py', 'exec'), NSPACE)
extract_price = NSPACE['_extract_price']


class NegativePriceTests(unittest.IsolatedAsyncioTestCase):
    def test_signed_prices_and_zero(self):
        for text in ['$-1', '-$1', '(-1)', '-1$', '($-1)', '(-$1)', '$-1', '-$1', '-1$']:
            with self.subTest(text=text):
                self.assertEqual(extract_price('Player 1991-92 ' + text), -1)
        for text, expected in [('$0', 0), ('$12', 12), ('(12)', 12), ('12$', 12), ('no price 1991-92', None)]:
            self.assertEqual(extract_price(text), expected)

    async def test_real_budget_gate_allows_refunds_and_still_rejects_overspending(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_try_process_pick')
        gate = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and ast.unparse(n.test) == 's.draft.budget_max is not None')
        wrapper = ast.parse('async def check(s, message, team, pick_raw, player_name):\n    return True').body[0]
        wrapper.body.insert(0, gate)
        ns = {'_extract_price': extract_price, 'log': Mock()}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), 'budget', 'exec'), ns)
        for raw, spent, expected in [('$-1', 95, True), ('-1$', 95, True), ('$0', 95, True), ('$1', 95, None), ('$1', 94, True)]:
            message = NS(author=NS(mention='@GM'), add_reaction=AsyncMock(), channel=NS(send=AsyncMock()))
            s = NS(draft=NS(budget_max=95), channel_id=1)
            self.assertEqual(await ns['check'](s, message, {'money_spent': spent, 'name': 'Team'}, raw, 'Player'), expected)

    async def test_makeup_pick_credits_negative_prices(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_try_process_roundless_makeup')
        start = next(i for i,n in enumerate(fn.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'price_dollars' for t in n.targets))
        wrapper = ast.parse('def credit(team, pick_raw):\n    pass').body[0]
        wrapper.body = fn.body[start:start+2]
        ns = {'_extract_price': extract_price}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), 'makeup', 'exec'), ns)
        for raw in ['$-1', '-$1', '-1$']:
            team = {'money_spent': 95}
            ns['credit'](team, raw)
            self.assertEqual(team['money_spent'], 94)
