"""Mode-specific live Google Sheets reports, separate from the pricing export."""
import json

from gspread.utils import rowcol_to_a1
from sheets_export import client_for

MODE_TABS = {'add': 'Players to Add', 'remove': 'Players to Remove', 'confirm': 'Players to confirm Price'}
FORMAT_VERSION = 1
RANGE_KEY = 'tfm_review_sync_range'


def build_tabs(store):
    tabs = {}
    for mode, title in MODE_TABS.items():
        voters = store.mode_voters(mode)
        votes = store.confirm_votes() if mode == 'confirm' else store.mode_review_votes(mode)
        players = list(store.review_candidates(mode))
        if mode == 'confirm':
            players += store.confirm_drafts()
            players.sort(key=lambda p: (p['position'], p['id']))
        first_voter = 11 if mode == 'confirm' else 6
        width = first_voter + max(1, len(voters))
        end_column = rowcol_to_a1(1, width).rstrip('1')
        voter_column = rowcol_to_a1(1, first_voter + 1).rstrip('1')
        last_row = max(6, len(players) + 5)
        count_column = 'H' if mode == 'confirm' else 'E'
        values = [[title, '', 'Last synced (UTC)', ''],
                  ['Voters', len(voters), 'Players', len(players), 'Responses', len(votes)],
                  ['Latest saved response per voter; blank = not reviewed; deleted voters excluded.'],
                  ['Draft players are not open for voting until three prices are saved.'] if mode == 'confirm' else [], []]
        header = (['Player', 'Option 1', 'Votes 1', 'Option 2', 'Votes 2', 'Option 3', 'Votes 3',
                   'Total votes', 'Leading price', 'Status', 'Leading share'] if mode == 'confirm' else
                  ['Player', 'Yes', 'No', 'Not sure', 'Total votes', 'Yes share'])
        values[4] = header + [v['discord_username'] for v in voters]
        formulas = [{'range': f"'{title}'!A2:F2", 'values': [[
            'Voters', f'=COUNTA({voter_column}5:{end_column}5)', 'Players', f'=COUNTA(A6:A{last_row})',
            'Responses', f'=SUM({count_column}6:{count_column}{last_row})']]}]
        by_pair = {(v['candidate_id'], v['voter_id']): v['price'] if mode == 'confirm' else
                   {'yes': 'Yes', 'no': 'No', 'unsure': 'Not sure'}[v['choice']] for v in votes}
        for number, player in enumerate(players, 6):
            choices = [by_pair.get((player['id'], v['id']), '') for v in voters]
            area = f'{voter_column}{number}:{end_column}{number}'
            if mode == 'confirm':
                prices = player['prices']
                status = 'Ready' if player['active'] == 1 else 'Draft'
                row = [player['name'], *sum(([prices[i] if i < len(prices) else '', ''] for i in range(3)), []),
                       '', '', status, '', *choices]
                maximum = f'MAX(C{number},E{number},G{number})'
                leading = ','.join(f'IF({count}{number}={maximum},TEXT({price}{number},"$0"),"")'
                                   for price, count in [('B','C'),('D','E'),('F','G')])
                calculated = []
                for index, price_column in enumerate(['B','D','F']):
                    calculated += [prices[index] if index < len(prices) else '',
                                   f'=IF(ISNUMBER({price_column}{number}),COUNTIFS({area},"<>",{area},{price_column}{number}),"")']
                calculated += [f'=SUM(C{number},E{number},G{number})',
                               f'=IF(H{number}=0,"",TEXTJOIN(" / ",TRUE,{leading}))', status,
                               f'=IF(H{number}=0,"",{maximum}/H{number})']
                formulas.append({'range': f"'{title}'!B{number}:K{number}", 'values': [calculated]})
            else:
                row = [player['name'], '', '', '', '', '', *choices]
                formulas.append({'range': f"'{title}'!B{number}:F{number}", 'values': [[
                    f'=COUNTIF({area},"Yes")', f'=COUNTIF({area},"No")', f'=COUNTIF({area},"Not sure")',
                    f'=SUM(B{number}:D{number})', f'=IF(E{number}=0,"",B{number}/E{number})']]})
            values.append(row)
        tabs[title] = dict(mode=mode, values=values, formulas=formulas, width=width,
                           expected_voters=len(voters), expected_players=len(players), expected_responses=len(votes))
    return tabs


def export_to_sheets(settings, tabs):
    """Update only supplied mode tabs, preserving their IDs and existing formatting."""
    spreadsheet = client_for(settings).open_by_key(settings.export_spreadsheet_id)
    existing = spreadsheet.fetch_sheet_metadata(params={'fields': 'sheets(properties,developerMetadata)'})['sheets']
    by_name = {s['properties']['title']: s for s in existing}
    new_names = set(tabs) - set(by_name)
    requests = []
    for name, tab in tabs.items():
        old = by_name.get(name)
        needed_rows, needed_columns = max(100, len(tab['values']) + 10), max(12, tab['width'])
        if old is None:
            requests.append({'addSheet': {'properties': {'title': name, 'gridProperties': {
                'rowCount': needed_rows, 'columnCount': needed_columns}}}})
        else:
            props = old['properties'];grid = props.get('gridProperties', {})
            prior = next((json.loads(m['metadataValue']) for m in old.get('developerMetadata', []) if m.get('metadataKey')==RANGE_KEY), {})
            requests.append({'updateSheetProperties': {'properties': {'sheetId': props['sheetId'], 'gridProperties': {
                'rowCount': max(needed_rows, grid.get('rowCount', 0), prior.get('rows',0)),
                'columnCount': max(needed_columns, grid.get('columnCount', 0), prior.get('columns',0))}},
                'fields': 'gridProperties.rowCount,gridProperties.columnCount'}})
    if requests:
        spreadsheet.batch_update({'requests': requests})
    sheets = spreadsheet.fetch_sheet_metadata(params={'fields':'sheets(properties,developerMetadata)'})['sheets']
    by_name = {s['properties']['title']: s for s in sheets}
    requests = []
    for name, tab in tabs.items():
        sheet = by_name[name];sid = sheet['properties']['sheetId']
        metadata = next((m for m in sheet.get('developerMetadata', []) if m.get('metadataKey') == RANGE_KEY), None)
        previous = json.loads(metadata['metadataValue']) if metadata else {}
        requests.append({'updateCells': {'range': {'sheetId': sid,
            'endRowIndex': max(len(tab['values']), previous.get('rows', 0)),
            'endColumnIndex': max(tab['width'], previous.get('columns', 0))}, 'fields': 'userEnteredValue'}})
        value = json.dumps({'rows': len(tab['values']), 'columns': tab['width']})
        if metadata:
            requests.append({'updateDeveloperMetadata': {'dataFilters':[{'developerMetadataLookup':{'metadataId':metadata['metadataId']}}],
                'developerMetadata': {'metadataValue':value}, 'fields':'metadataValue'}})
        else:
            requests.append({'createDeveloperMetadata': {'developerMetadata': {'metadataKey':RANGE_KEY, 'metadataValue':value,
                'location':{'sheetId':sid}, 'visibility':'DOCUMENT'}}})
        if name in new_names:
            requests += initial_format(sid, tab)
    spreadsheet.batch_update({'requests': requests})
    # User names are always RAW; only the fixed summary formulas use USER_ENTERED.
    spreadsheet.values_batch_update({'valueInputOption':'RAW', 'data':[
        {'range':f"'{name}'!A1", 'values':tab['values']} for name,tab in tabs.items()]})
    spreadsheet.values_batch_update({'valueInputOption':'USER_ENTERED', 'data':[
        formula for tab in tabs.values() for formula in tab['formulas']]})
    return {tab['mode']:f"{spreadsheet.url}#gid={by_name[name]['properties']['sheetId']}" for name,tab in tabs.items()}


def initial_format(sid, tab):
    color = {'red': .08, 'green': .20, 'blue': .30}
    return [
        {'updateSheetProperties':{'properties':{'sheetId':sid,'gridProperties':{'frozenRowCount':5,'frozenColumnCount':1}},'fields':'gridProperties.frozenRowCount,gridProperties.frozenColumnCount'}},
        {'repeatCell':{'range':{'sheetId':sid,'startRowIndex':4,'endRowIndex':5,'endColumnIndex':tab['width']},'cell':{'userEnteredFormat':{'backgroundColor':color,'textFormat':{'bold':True,'foregroundColor':{'red':1,'green':1,'blue':1}},'wrapStrategy':'WRAP'}},'fields':'userEnteredFormat'}},
        {'repeatCell':{'range':{'sheetId':sid,'endRowIndex':1,'endColumnIndex':1},'cell':{'userEnteredFormat':{'textFormat':{'bold':True,'fontSize':14}}},'fields':'userEnteredFormat.textFormat'}},
        {'updateDimensionProperties':{'range':{'sheetId':sid,'dimension':'COLUMNS','endIndex':1},'properties':{'pixelSize':230},'fields':'pixelSize'}},
        {'updateDimensionProperties':{'range':{'sheetId':sid,'dimension':'COLUMNS','startIndex':1,'endIndex':tab['width']},'properties':{'pixelSize':120},'fields':'pixelSize'}},
        {'repeatCell':{'range':{'sheetId':sid,'startRowIndex':5,'startColumnIndex':10 if tab['mode']=='confirm' else 5,'endColumnIndex':11 if tab['mode']=='confirm' else 6},'cell':{'userEnteredFormat':{'numberFormat':{'type':'PERCENT','pattern':'0.0%'}}},'fields':'userEnteredFormat.numberFormat'}},
        *([{'repeatCell':{'range':{'sheetId':sid,'startRowIndex':5,'startColumnIndex':i,'endColumnIndex':i+1},'cell':{'userEnteredFormat':{'numberFormat':{'type':'CURRENCY','pattern':'$0'}}},'fields':'userEnteredFormat.numberFormat'}} for i in [1,3,5]] if tab['mode']=='confirm' else []),
    ]
