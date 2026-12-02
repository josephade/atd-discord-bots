import ast
from pathlib import Path
import re
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock


class BudgetGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_price_does_not_reserve_player_then_corrected_pick_writes_once(self):
        tree = ast.parse(Path(__file__).with_name('avg_draft_position.py').read_text(encoding='utf-8'))
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'on_message')
        fn.decorator_list = []
        fn.args.args[0].annotation = None
        ws = Mock()
        ws.acell.return_value.value = None
        ns = dict(discord=NS(Message=object), channel_to_col_index={1: 5, 2: 6}, re=re,
                  PRICE_REQUIRED_CHANNEL_IDS={1},
                  log=Mock(), ws=ws, try_parse_picknum=lambda raw: 11,
                  find_best_match=Mock(return_value=('Player', 2, 100)), rowcol_to_a1=lambda r,c: 'E2')
        price = next(n for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'PICK_PRICE_RE' for t in n.targets))
        exec(compile(ast.Module(body=[price, fn], type_ignores=[]), 'handler', 'exec'), ns)
        message = NS(author=NS(bot=False), channel=NS(id=1), content='11. :Team: Player 1990-91',
                     add_reaction=AsyncMock(), reply=AsyncMock())
        await ns['on_message'](message)
        ws.acell.assert_not_called()
        ws.update.assert_not_called()
        message.reply.assert_not_called()
        message.content += ' ($44)'
        await ns['on_message'](message)
        ws.update.assert_called_once_with('E2', [[11]])
        message.reply.assert_not_called()
        for price in ('$0', '$-1', '22$', '-1$', '($44)'):
            ws.reset_mock()
            message.content = '11. :Team: Player ' + price
            await ns['on_message'](message)
            ws.update.assert_called_once()
        ws.reset_mock()
        message.channel.id = 2
        message.content = '11. :Team: Player'
        await ns['on_message'](message)
        ws.update.assert_called_once()


if __name__ == '__main__':
    unittest.main()
