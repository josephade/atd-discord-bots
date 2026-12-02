import copy
import unittest
from unittest.mock import Mock

from position_tabs import CATEGORIES, player_counts, resize_requests, sync_position_tabs, highlight_requests


def metadata(rows=1000):
    return {'sheets': [{'properties': {'title': name, 'sheetId': i,
            'gridProperties': {'rowCount': rows}}}
            for i, name in enumerate(('ADP',) + CATEGORIES)]}


def formulas():
    return {cat: f'=QUERY(ADP!A:D,"select A,B,C,D where lower(A) contains \'{cat.lower()}\' and B is not null",1)'
            for cat in CATEGORIES}


class PositionTabTests(unittest.TestCase):
    def highlight_grid(self, highlighted=True):
        def row(name, color):
            return {'values': [dict(formattedValue=v, effectiveFormat={'backgroundColor': color},
                                   userEnteredFormat={'backgroundColor': color})
                               for v in ('Forward/Big', name, '100', '$5')]}
        white = dict(red=1, green=1, blue=1)
        blue = dict(red=.2, green=.4, blue=.8)
        result = metadata(3)
        for sheet in result['sheets']:
            title = sheet['properties']['title']
            sheet['data'] = [{'rowData': [row('Player', white),
                row('Other' if title == 'ADP' else 'Target', white),
                row('Target' if title == 'ADP' else 'Other', blue if title == 'ADP' and highlighted else white)]}]
        return result

    def test_highlight_follows_name_in_every_view_not_source_row_number(self):
        result = highlight_requests(self.highlight_grid())
        self.assertEqual(len(result), 16)
        self.assertEqual({r['repeatCell']['range']['sheetId'] for r in result}, {1,2,3,4})
        self.assertTrue(all(r['repeatCell']['range']['startRowIndex'] == 1 for r in result))
        self.assertTrue(all(r['repeatCell']['fields'] ==
            'userEnteredFormat.backgroundColor,userEnteredFormat.backgroundColorStyle' for r in result))

    def test_unhighlight_restores_source_color_without_resetting_bold_or_borders(self):
        grid = self.highlight_grid()
        first = highlight_requests(grid)
        for sheet in grid['sheets'][1:]:
            sheet['data'][0]['rowData'][1]['values'] = copy.deepcopy(grid['sheets'][0]['data'][0]['rowData'][2]['values'])
            sheet['data'][0]['rowData'][1]['values'][1]['formattedValue'] = 'Target'
        self.assertEqual(highlight_requests(grid), [])
        grid['sheets'][0]['data'][0]['rowData'][2] = self.highlight_grid(False)['sheets'][0]['data'][0]['rowData'][2]
        result = highlight_requests(grid)
        self.assertEqual(len(result), len(first))
        self.assertTrue(all(r['repeatCell']['cell']['userEnteredFormat']['backgroundColor'] ==
                           dict(red=1,green=1,blue=1) for r in result))

    def test_duplicate_source_names_fail_without_applying_ambiguous_highlight(self):
        grid = self.highlight_grid()
        grid['sheets'][0]['data'][0]['rowData'][1]['values'][1]['formattedValue'] = 'Target'
        with self.assertRaises(ValueError):
            highlight_requests(grid)

    def test_colour_scale_differences_do_not_rewrite_highlight_fills(self):
        grid = self.highlight_grid(False)
        grid['sheets'][1]['data'][0]['rowData'][1]['values'][2]['effectiveFormat']['backgroundColor'] = {'red': .5}
        self.assertEqual(highlight_requests(grid), [])

    def test_combined_labels_count_in_both_views_and_ignore_bot_annotation(self):
        counts = player_counts([['Position', 'Player'], ['Guard/Wing(PG/SF)', 'A'],
                               ['Forward / Big(PF/C)', 'B'], ['', 'C'], ['Guard', '']])
        self.assertEqual(counts, dict.fromkeys(CATEGORIES, 1))

    def test_trims_physical_rows_not_just_formatting(self):
        before = metadata()
        result = resize_requests(before, dict.fromkeys(CATEGORIES, 10), formulas())
        self.assertEqual(len(result), 4)
        self.assertTrue(all(r['deleteDimension']['range']['startIndex'] == 11 for r in result))
        self.assertTrue(all(r['deleteDimension']['range']['endIndex'] == 1000 for r in result))
        self.assertEqual(before, metadata())

    def test_moving_guard_to_big_shrinks_one_and_grows_other(self):
        counts = dict.fromkeys(CATEGORIES, 1)
        counts.update(Guard=0, Big=2)
        result = resize_requests(metadata(2), counts, formulas())
        self.assertEqual(result[0]['deleteDimension']['range'],
                         dict(sheetId=1, dimension='ROWS', startIndex=1, endIndex=2))
        self.assertEqual(result[1]['appendDimension'], dict(sheetId=4, dimension='ROWS', length=1))
        self.assertEqual(result[2]['copyPaste']['pasteType'], 'PASTE_FORMAT')

    def test_unchanged_counts_do_not_write(self):
        self.assertEqual(resize_requests(metadata(2), dict.fromkeys(CATEGORIES, 1), formulas()), [])

    def test_nonmanaged_view_blocks_all_changes(self):
        altered = formulas()
        altered['Big'] = 'Manual data'
        with self.assertRaises(ValueError):
            resize_requests(metadata(), dict.fromkeys(CATEGORIES, 1), altered)
        with self.assertRaises(ValueError):
            player_counts([['Wrong', 'Layout']])

    def test_sync_only_changes_grid_dimensions(self):
        book = Mock()
        grid=metadata()
        for sheet in grid['sheets']:
            title=sheet['properties']['title']
            sheet['data']=[{'rowData':[{'values':[{'formattedValue':'Position'}, {'formattedValue':'Player'}]}]}]
            if title=='ADP':
                sheet['data'][0]['rowData'].append({'values':[{'formattedValue':'Guard'},{'formattedValue':'A'}]})
            else:
                sheet['data'][0]['rowData'][0]['values'][0]['userEnteredValue']={'formulaValue':formulas()[title]}
        book.fetch_sheet_metadata.return_value = grid
        counts, changed = sync_position_tabs(book)
        self.assertTrue(changed)
        self.assertEqual(counts['Guard'], 1)
        self.assertTrue(all('deleteDimension' in r for r in book.batch_update.call_args.args[0]['requests']))
        book.fetch_sheet_metadata.assert_called_once()
        book.values_get.assert_not_called()
        book.values_batch_get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
