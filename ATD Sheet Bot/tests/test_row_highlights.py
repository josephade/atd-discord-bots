import copy
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import unittest

from row_highlights import MARKER, legacy_rule_cleanup_requests


class RowHighlightTests(unittest.TestCase):
    def metadata(self, ranges=None):
        rules = [{'gradientRule': {'minpoint': {'type': 'MIN'}}}]
        if ranges is not None:
            rules.append({'ranges': ranges, 'booleanRule': {
                'condition': {'type': 'CUSTOM_FORMULA',
                              'values': [{'userEnteredValue': MARKER}]},
                'format': {'backgroundColor': {'blue': 1}}}})
        return {'sheets': [{'properties': {'sheetId': 7}, 'conditionalFormats': rules}]}

    def test_no_new_conditional_rule_is_added(self):
        meta = self.metadata()
        original = copy.deepcopy(meta)
        self.assertEqual(legacy_rule_cleanup_requests(meta, 7), [])
        self.assertEqual(meta, original)

    def test_only_bot_rules_are_removed_and_indexes_are_deleted_in_reverse(self):
        meta = self.metadata([{'startRowIndex': 218, 'endRowIndex': 221}])
        meta['sheets'][0]['conditionalFormats'].append(copy.deepcopy(meta['sheets'][0]['conditionalFormats'][1]))
        original = copy.deepcopy(meta)
        self.assertEqual(legacy_rule_cleanup_requests(meta, 7), [
            {'deleteConditionalFormatRule': {'sheetId': 7, 'index': 2}},
            {'deleteConditionalFormatRule': {'sheetId': 7, 'index': 1}},
        ])
        self.assertEqual(meta, original)


class HighlightIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_apply_and_undo_change_only_background_and_managed_rule(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] /
                          'discord_sheet_highlighter.py').read_text(encoding='utf-8'))
        selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name in {'col_to_index', '_update_highlight', 'apply_highlight', 'clear_highlight'}]
        self.assertEqual(len(selected), 4)
        ns = dict(asyncio=asyncio, highlight_locks={}, ROW_START_COL='A', HIGHLIGHT_COLOR={'blue': 1},
                  legacy_rule_cleanup_requests=legacy_rule_cleanup_requests, batch_update_with_retry=AsyncMock())
        exec(compile(ast.Module(body=selected, type_ignores=[]), 'highlighter', 'exec'), ns)
        sheet = SimpleNamespace(id='book', fetch_sheet_metadata=Mock(return_value={
            'sheets': [{'properties': {'sheetId': 7}}]}))
        ws = SimpleNamespace(id=7)
        await ns['apply_highlight'](sheet, ws, 221, {'blue': 1})
        requests = ns['batch_update_with_retry'].call_args.args[1]['requests']
        self.assertFalse(any('addConditionalFormatRule' in r for r in requests))
        self.assertEqual(len(requests), 1)
        fill = requests[-1]['repeatCell']
        self.assertEqual(fill['fields'], 'userEnteredFormat.backgroundColor')
        self.assertNotIn('endColumnIndex', fill['range'])
        sheet.fetch_sheet_metadata.return_value = RowHighlightTests().metadata([
            {'startRowIndex': 220, 'endRowIndex': 221}])
        await ns['clear_highlight'](sheet, ws, 221)
        requests = ns['batch_update_with_retry'].call_args.args[1]['requests']
        self.assertEqual(requests[0], {'deleteConditionalFormatRule': {'sheetId': 7, 'index': 1}})
        self.assertEqual(requests[-1]['repeatCell']['cell'], {'userEnteredFormat': {}})
