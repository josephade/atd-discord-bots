import ast
import copy
from pathlib import Path
from types import SimpleNamespace as NS
import unittest


class BudgetPriceGateTests(unittest.TestCase):
    def test_missing_price_returns_before_roster_write_and_zero_negative_pass(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
        handler = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'on_message')
        gate_index, gate = next((i,n) for i,n in enumerate(handler.body)
            if isinstance(n, ast.If) and 'PRICE_REQUIRED_CHANNEL_IDS' in ast.unparse(n.test))
        write_index = next(i for i,n in enumerate(handler.body) if 'manager.add_player' in ast.unparse(n))
        self.assertLess(gate_index, write_index)
        fn = ast.parse('def check(message, data):\n    return "write"').body[0]
        fn.body.insert(0, copy.deepcopy(gate))
        ns = {'PRICE_REQUIRED_CHANNEL_IDS': {1}}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), 'gate', 'exec'), ns)
        self.assertIsNone(ns['check'](NS(channel=NS(id=1)), {'price': None}))
        for price in ('$0', '$-1', '$44'):
            self.assertEqual(ns['check'](NS(channel=NS(id=1)), {'price': price}), 'write')
        self.assertEqual(ns['check'](NS(channel=NS(id=2)), {'price': None}), 'write')
