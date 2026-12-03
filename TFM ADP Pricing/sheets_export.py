"""Rebuild the separate results spreadsheet. This never touches the live ADP sheet."""
import json

import gspread
import results

SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
SUMMARY_HEADER_ROW = 3
LOOKUP_HEADER_ROW = 3
LOOKUP_ROWS = 110
TAB_NAMES = ['Combined ADP', 'Summary', 'Biggest Gaps', 'Player Lookup', 'Votes', 'Voters']
FORMAT_VERSION = 3
DIFFERENCE_COLOR_MARKER = 'TFM Combined ADP median difference'


def configured(settings):
    return bool(settings.export_spreadsheet_id and (settings.service_account_json or settings.service_account_file))


def _blank(value):
    return '' if value is None else value


def lookup_formula():
    # Double quotes around the name keep players like Shaquille O'Neal working.
    return (
        '=QUERY(Votes!A:E,"select D, count(D) where B = """&B1&""" and D is not null '
        'group by D order by D label D \'Price\', count(D) \'Votes\'",1)'
    )


def build_tabs(players, gaps, votes, voters, exported_at):
    """Plain rows for each tab. Written as raw values, so a username can't become a formula."""
    ranked = results.combined_adp(players, [])['players']
    ranked.sort(key=lambda row: (row['median_rank'] is None, row['median_rank'] or 0, row['name'].casefold()))
    combined = [['Rank', 'Player', 'Median price', 'Average price', 'Current price',
                 'Median minus current', 'Average minus current', 'Price votes', 'Coverage', 'Average rank']]
    for row in ranked:
        combined.append([
            _blank(row['median_rank']), row['name'], _blank(row['median']), _blank(row['average']),
            row['current_price'], _blank(row['gap']),
            '' if row['average'] is None else round(row['average'] - row['current_price'], 2),
            row['votes'], 'No price votes' if row['votes'] == 0 else 'Early: fewer than 5' if row['votes'] < 5 else '5+ price votes',
            _blank(row['average_rank']),
        ])
    summary = [
        ['Exported at', exported_at, 'These figures describe votes. They are not new prices.'],
        [],
        ['Player', 'Current price', 'Price votes', "Don't know", 'Median', 'Average', 'Low', 'High', 'Median minus current'],
    ]
    for row in sorted(players, key=lambda r: (-r['current_price'], r['id'])):
        summary.append([
            row['name'], row['current_price'], row['votes'], row['dont_know'], _blank(row['median']),
            _blank(row['average']), _blank(row['low']), _blank(row['high']), _blank(row['gap']),
        ])

    biggest = [['Direction', 'Player', 'Current price', 'Median', 'Median minus current', 'Price votes']]
    for label, rows in (('Most overpriced', gaps['overpriced']), ('Most underpriced', gaps['underpriced'])):
        for row in rows:
            biggest.append([label, row['name'], row['current_price'], row['median'], row['gap'], row['votes']])

    default_player = players[0]['name'] if players else ''
    lookup = [['Player', default_player, 'Pick a player from the dropdown in B1.']]

    vote_rows = [['Username', 'Player', 'Answer type', 'Price', 'Time']]
    for row in votes:
        vote_rows.append([row['username'], row['player'], row['answer_type'], _blank(row['price']), row['time']])

    voter_rows = [['Username', 'Answered', 'Votes in results', "Don't know", 'Finished', 'Flags']]
    for row in voters:
        voter_rows.append([
            row['username'], row['answered'], row['votes_in_results'], row['dont_know'],
            'Yes' if row['finished'] else 'No', ', '.join(flag['label'] for flag in row['flags']),
        ])

    return {
        'Combined ADP': combined,
        'Summary': summary,
        'Biggest Gaps': biggest,
        'Player Lookup': lookup,
        'Votes': vote_rows,
        'Voters': voter_rows,
    }


def replace_tabs_requests(existing, tabs):
    """Atomically swap old tabs for new ones, so the file always keeps at least one sheet."""
    requests = []
    old_ids = []
    for sheet in existing:
        props = sheet['properties']
        if props['title'] in TAB_NAMES:
            old_ids.append(props['sheetId'])
            requests.append({'updateSheetProperties': {
                'properties': {'sheetId': props['sheetId'], 'title': f"_old_{props['sheetId']}"},
                'fields': 'title',
            }})
    for index, name in enumerate(TAB_NAMES):
        rows = max(len(tabs[name]) + 10, LOOKUP_ROWS if name == 'Player Lookup' else 0)
        columns = max(26 if name in {'Biggest Gaps', 'Player Lookup'} else 0, 12)
        requests.append({'addSheet': {'properties': {
            'title': name,
            'index': index,
            'gridProperties': {'rowCount': rows, 'columnCount': columns},
        }}})
    for sheet_id in old_ids:
        requests.append({'deleteSheet': {'sheetId': sheet_id}})
    return requests


def _source(sheet_id, start_row, end_row, column):
    return {'sourceRange': {'sources': [{
        'sheetId': sheet_id, 'startRowIndex': start_row, 'endRowIndex': end_row,
        'startColumnIndex': column, 'endColumnIndex': column + 1,
    }]}}


def _chart(sheet_id, title, chart_type, domain, series, anchor_column, axis_titles):
    bottom_title, left_title = axis_titles
    return {'addChart': {'chart': {
        'spec': {
            'title': title,
            'basicChart': {
                'chartType': chart_type,
                'legendPosition': 'NO_LEGEND',
                'headerCount': 1,
                'axis': [
                    {'position': 'BOTTOM_AXIS', 'title': bottom_title},
                    {'position': 'LEFT_AXIS', 'title': left_title},
                ],
                'domains': [{'domain': domain}],
                'series': [{'series': series, 'targetAxis': 'BOTTOM_AXIS' if chart_type == 'BAR' else 'LEFT_AXIS'}],
            },
        },
        'position': {'overlayPosition': {
            'anchorCell': {'sheetId': sheet_id, 'rowIndex': 1, 'columnIndex': anchor_column},
            'widthPixels': 760,
            'heightPixels': 760 if chart_type == 'BAR' else 420,
        }},
    }}}


def format_requests(sheet_ids, tabs, initialize_names=None):
    gaps_id = sheet_ids['Biggest Gaps']
    lookup_id = sheet_ids['Player Lookup']
    summary_players = len(tabs['Summary']) - SUMMARY_HEADER_ROW
    gap_rows = len(tabs['Biggest Gaps'])

    requests = []
    header_rows = {'Combined ADP': 1, 'Summary': SUMMARY_HEADER_ROW, 'Biggest Gaps': 1, 'Player Lookup': LOOKUP_HEADER_ROW, 'Votes': 1, 'Voters': 1}
    for name, header_row in header_rows.items():
        # Style a new tab once. Subsequent syncs preserve the owner's fonts,
        # bold text, column widths, fills and frozen rows.
        if initialize_names is not None and name not in initialize_names:
            continue
        requests.append({'updateSheetProperties': {
            'properties': {'sheetId': sheet_ids[name], 'gridProperties': {'frozenRowCount': header_row}},
            'fields': 'gridProperties.frozenRowCount',
        }})
        requests.append({'repeatCell': {
            'range': {
                'sheetId': sheet_ids[name], 'startRowIndex': header_row - 1, 'endRowIndex': header_row,
            },
            'cell': {'userEnteredFormat': {'textFormat': {'bold': True}}},
            'fields': 'userEnteredFormat.textFormat.bold',
        }})
        requests.append({'autoResizeDimensions': {'dimensions': {
            'sheetId': sheet_ids[name], 'dimension': 'COLUMNS', 'startIndex': 0, 'endIndex': 10 if name == 'Combined ADP' else 9,
        }}})

    requests.append({'setDataValidation': {
        'range': {'sheetId': lookup_id, 'startRowIndex': 0, 'endRowIndex': 1, 'startColumnIndex': 1, 'endColumnIndex': 2},
        'rule': {
            'condition': {'type': 'ONE_OF_RANGE', 'values': [{
                'userEnteredValue': f'=Summary!$A${SUMMARY_HEADER_ROW + 1}:$A${SUMMARY_HEADER_ROW + summary_players}',
            }]},
            'showCustomUi': True,
            'strict': True,
        },
    }})
    requests.append(_chart(
        gaps_id, 'Biggest gaps: median vote minus current price ($)', 'BAR',
        _source(gaps_id, 0, gap_rows, 1), _source(gaps_id, 0, gap_rows, 4), 7,
        ('Median minus current price ($)', 'Player'),
    ))
    requests.append(_chart(
        lookup_id, 'Votes at each price', 'COLUMN',
        _source(lookup_id, LOOKUP_HEADER_ROW - 1, LOOKUP_ROWS, 0),
        _source(lookup_id, LOOKUP_HEADER_ROW - 1, LOOKUP_ROWS, 1), 3,
        ('Price ($)', 'Votes'),
    ))
    return requests


def difference_color_requests(sheet, column):
    """Change only conditional font colour, leaving bold and other styles intact."""
    sheet_id = sheet['properties']['sheetId']
    rules = sheet.get('conditionalFormats', [])
    managed = [i for i, rule in enumerate(rules)
               if any(DIFFERENCE_COLOR_MARKER in value.get('userEnteredValue', '')
                      for value in rule.get('booleanRule', {}).get('condition', {}).get('values', []))]
    requests = [{'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': i}}
                for i in reversed(managed)]
    letter = gspread.utils.rowcol_to_a1(1, column + 1).rstrip('1')
    for index, (operator, color) in enumerate([
            ('<', {'red': .85, 'green': .15, 'blue': .15}),
            ('>', {'red': .08, 'green': .58, 'blue': .25})]):
        requests.append({'addConditionalFormatRule': {'index': index, 'rule': {
            'ranges': [{'sheetId': sheet_id, 'startRowIndex': 1,
                        'startColumnIndex': column, 'endColumnIndex': column + 1}],
            'booleanRule': {'condition': {'type': 'CUSTOM_FORMULA', 'values': [{
                'userEnteredValue': f'=AND(N("{DIFFERENCE_COLOR_MARKER}")=0,ISNUMBER(${letter}2),${letter}2{operator}0)'}]},
                'format': {'textFormat': {'foregroundColor': color}}},
        }}})
    return requests


def client_for(settings):
    if settings.service_account_json:
        client = gspread.service_account_from_dict(json.loads(settings.service_account_json), scopes=SCOPES)
    else:
        client = gspread.service_account(filename=settings.service_account_file, scopes=SCOPES)
    client.set_timeout(30)
    return client


def refresh_tabs_requests(existing, tabs):
    """Refresh managed cells in place, preserving tab IDs and unrelated tabs."""
    requests = []
    titles = {s['properties']['title']: s for s in existing}
    for name in TAB_NAMES:
        row_count = max(len(tabs[name]) + 10, LOOKUP_ROWS if name == 'Player Lookup' else 0)
        columns = 26 if name in {'Biggest Gaps', 'Player Lookup'} else 12
        sheet = titles.get(name)
        if sheet is None:
            requests.append({'addSheet': {'properties': {'title': name, 'gridProperties': {
                'rowCount': row_count, 'columnCount': columns}}}})
            continue
        props = sheet['properties']
        grid = props.get('gridProperties', {})
        requests.append({'updateSheetProperties': {'properties': {
            'sheetId': props['sheetId'], 'gridProperties': {
                'rowCount': max(row_count, grid.get('rowCount', 0)),
                'columnCount': max(columns, grid.get('columnCount', 0))}},
            'fields': 'gridProperties.rowCount,gridProperties.columnCount'}})
        # Leave the lookup selector alone; refresh only its formula below.
        if name != 'Player Lookup':
            region = {'sheetId': props['sheetId'], 'startColumnIndex': 0,
                      'endColumnIndex': max(map(len, tabs[name]))}
            if name == 'Combined ADP':
                # The commissioner can append players below the voting pool.
                region['endRowIndex'] = len(tabs[name])
            requests.append({'updateCells': {'range': region, 'fields': 'userEnteredValue'}})
        for chart in sheet.get('charts', []):
            if chart.get('spec', {}).get('title') in {
                    'Biggest gaps: median vote minus current price ($)', 'Votes at each price'}:
                requests.append({'deleteEmbeddedObject': {'objectId': chart['chartId']}})
    return requests


def export_to_sheets(settings, tabs):
    """Blocking export: call it from a worker thread. Returns the spreadsheet's URL."""
    spreadsheet = client_for(settings).open_by_key(settings.export_spreadsheet_id)
    existing = spreadsheet.fetch_sheet_metadata()['sheets']
    initialize_names = set(TAB_NAMES) - {s['properties']['title'] for s in existing}
    lookup_exists = any(s['properties']['title'] == 'Player Lookup' for s in existing)
    spreadsheet.batch_update({'requests': refresh_tabs_requests(existing, tabs)})
    updated = spreadsheet.fetch_sheet_metadata()['sheets']
    sheet_ids = {s['properties']['title']: s['properties']['sheetId']
                 for s in updated if s['properties']['title'] in TAB_NAMES}

    # RAW keeps usernames as plain text. Only the fixed lookup formula is entered as a formula.
    spreadsheet.values_batch_update({
        'valueInputOption': 'RAW',
        'data': [{'range': f"'{name}'!A1", 'values': rows} for name, rows in tabs.items()
                 if name != 'Player Lookup' or not lookup_exists],
    })
    spreadsheet.values_update(
        f"'Player Lookup'!A{LOOKUP_HEADER_ROW}",
        params={'valueInputOption': 'USER_ENTERED'},
        body={'values': [[lookup_formula()]]},
    )
    combined_sheet = next(s for s in updated if s['properties']['title'] == 'Combined ADP')
    row_count = combined_sheet['properties']['gridProperties']['rowCount']
    spreadsheet.values_update(
        f"'Combined ADP'!A2:A{row_count}",
        params={'valueInputOption': 'USER_ENTERED'},
        body={'values': [[f'=IF(B{row}="","",COUNTA($B$2:B{row}))']
                         for row in range(2, row_count + 1)]},
    )
    requests = format_requests(sheet_ids, tabs, initialize_names)
    requests += difference_color_requests(combined_sheet, tabs['Combined ADP'][0].index('Median minus current'))
    spreadsheet.batch_update({'requests': requests})
    return f"{spreadsheet.url}#gid={sheet_ids['Combined ADP']}"
