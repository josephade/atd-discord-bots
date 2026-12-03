import ast
import copy
import re
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from test_gm_timer import state, draft
from test_negative_prices import extract_price

TREE = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))


def load(ns, *names):
    nodes = [copy.deepcopy(n) for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'bot.py', 'exec'), ns)


class BudgetPriceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ds = state()
        self.ds.mode = 'snake+budget'
        self.ds.save = Mock()
        self.ns = dict(DraftSession=object, discord=NS(Message=object), _extract_price=extract_price,
                       log=Mock(), _PICK_RE=re.compile(r'^(\d+)\.\s+(.+)$'),
                       _is_team_owner=lambda *args: True, TRUSTED_BOT_IDS=set(),
                       COMMISSIONER_ROLE='Commish', DRAFTER_ROLE='Drafter')
        load(self.ns, '_requires_pick_price', '_pick_format', '_try_process_pick')

    async def test_real_handler_rejects_missing_price_without_advancing_or_cancelling_clock(self):
        before = self.ds.overall_pick
        session = NS(draft=self.ds, processed_msg_ids=set(), processing_picks=set(), channel_id=1,
                     timer_task=Mock(), window_task=None)
        message = NS(id=123, content=f'{before}. :Lakers: Michael Jordan 1990-91',
                     author=NS(id=11, mention='@GM', roles=[], guild_permissions=NS(administrator=False)),
                     add_reaction=AsyncMock(), channel=NS(send=AsyncMock()))
        await self.ns['_try_process_pick'](session, message)
        self.assertEqual(self.ds.overall_pick, before)
        self.assertEqual(self.ds.teams[0].get('picks', []), [])
        self.ds.save.assert_not_called()
        session.timer_task.cancel.assert_not_called()
        self.assertEqual(session.processing_picks, set())
        self.assertIn('price', message.channel.send.call_args.args[0])

    async def test_zero_negative_and_regular_prices_pass_and_standard_draft_remains_optional(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_try_process_pick')
        gate = next(copy.deepcopy(n) for n in ast.walk(fn) if isinstance(n, ast.If) and ast.unparse(n.test).startswith('_requires_pick_price'))
        wrapper = ast.parse('async def check(s, message, pick_raw):\n    return True').body[0]
        wrapper.body.insert(0, gate)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])), 'gate', 'exec'), self.ns)
        for raw, expected in [('Player 1990-91', None), ('Player $0', True), ('Player $-1', True), ('Player $44', True)]:
            message = NS(author=NS(mention='@GM'), add_reaction=AsyncMock(), channel=NS(send=AsyncMock()))
            self.assertEqual(await self.ns['check'](NS(draft=self.ds), message, raw), expected)
        self.ds.mode = 'snake'
        self.assertFalse(self.ns['_requires_pick_price'](self.ds))
        self.ds.budget_max = 100
        self.assertTrue(self.ns['_requires_pick_price'](self.ds))

    async def test_budget_shortcut_normalizes_to_snake_budget(self):
        ctx = NS(send=AsyncMock())
        session = NS(draft=self.ds, channel_id=1)
        self.ds.mode = 'snake'
        self.ns.update(_resolve_command_session=AsyncMock(return_value=session),
                       _VALID_MODES=('snake', 'snake+budget'), _sbl_note=lambda s: '')
        load(self.ns, 'timermode')
        self.ds.pick_order = draft.build_snake_order(2)
        await self.ns['timermode'](ctx, 'budget')
        self.assertEqual(self.ds.mode, 'snake+budget')
        self.assertEqual(self.ds.pick_order[3:], draft.build_snake_order(2, flips=False)[3:])
        self.assertIn('$Price', self.ns['_pick_format'](session))

    async def test_budget_schedule_preserves_current_turn_and_uses_plain_snake(self):
        ds = draft.DraftState()
        ds.teams = [{'user_ids': [i]} for i in range(30)]
        ds.mode = 'snake+budget'
        ds.state = 'paused'
        ds.current_in_round = 8
        ds.pick_order = draft.build_snake_order(30)
        current = ds.current_team_idx
        ds.rebuild_budget_order()
        self.assertEqual(ds.current_team_idx, current)
        self.assertEqual(ds.pick_order, draft.build_snake_order(30, flips=False))
        self.assertEqual([r.index(1) + 1 + n * 30 for n, r in enumerate(ds.pick_order)],
                         [2, 59, 62, 119, 122, 179, 182, 239, 242, 299])

    async def test_load_repairs_legacy_budget_schedule(self):
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(draft, '_state_dir', tmp):
            ds = state()
            ds.mode = 'snake+budget'
            ds.current_round = 0
            ds.pick_order = draft.build_snake_order(2)
            ds.save(123)
            recovered = draft.DraftState.load(123)
            self.assertEqual(recovered.pick_order, draft.build_snake_order(2, flips=False))


if __name__ == '__main__':
    unittest.main()
