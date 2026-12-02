"""Keep the four live ADP position views at exactly their populated size."""
import re

CATEGORIES = ('Guard', 'Wing', 'Forward', 'Big')


def player_counts(rows):
    if not rows or len(rows[0]) < 2 or rows[0][1].strip().lower() != 'player':
        raise ValueError('The ADP Player column must be column B.')
    counts = dict.fromkeys(CATEGORIES, 0)
    for row in rows[1:]:
        if len(row) < 2 or not str(row[1]).strip():
            continue
        broad = re.sub(r'\([^)]*\)', '', str(row[0]))
        labels = {part.strip().casefold() for part in broad.split('/')}
        for category in CATEGORIES:
            counts[category] += category.casefold() in labels
    return counts


def resize_requests(metadata, counts, formulas):
    sheets = {s['properties']['title']: s['properties'] for s in metadata['sheets']}
    source = sheets['ADP']
    requests = []
    for category in CATEGORIES:
        props = sheets[category]
        formula = formulas.get(category, '').replace("'ADP'", 'ADP')
        if not formula.startswith('=QUERY(ADP!A:D,') or "contains '" + category.lower() + "'" not in formula:
            raise ValueError(f'{category} is not the managed live ADP view; no rows changed.')
        current = props['gridProperties']['rowCount']
        desired = counts[category] + 1  # Include the header; no spare blank rows.
        if current > desired:
            requests.append({'deleteDimension': {'range': {
                'sheetId': props['sheetId'], 'dimension': 'ROWS',
                'startIndex': desired, 'endIndex': current}}})
        elif current < desired:
            requests.append({'appendDimension': {
                'sheetId': props['sheetId'], 'dimension': 'ROWS', 'length': desired-current}})
            requests.append({'copyPaste': {
                'source': {'sheetId': source['sheetId'], 'startRowIndex': 1,
                           'endRowIndex': 2, 'startColumnIndex': 0, 'endColumnIndex': 4},
                'destination': {'sheetId': props['sheetId'], 'startRowIndex': current,
                                'endRowIndex': desired, 'startColumnIndex': 0, 'endColumnIndex': 4},
                'pasteType': 'PASTE_FORMAT'}})
    return requests


def sync_position_tabs(book):
    # One snapshot supplies values, QUERY formulas, dimensions and fills.
    # Separate reads previously consumed four times the shared API quota.
    grid = book.fetch_sheet_metadata(params={
        'ranges': [f"'{name}'!A:D" for name in ('ADP',) + CATEGORIES],
        'includeGridData': True,
        'fields': 'sheets(properties(sheetId,title,gridProperties(rowCount)),data(startRow,startColumn,rowData(values(formattedValue,userEnteredValue(formulaValue),effectiveFormat(backgroundColor),userEnteredFormat(backgroundColor,backgroundColorStyle)))))'})
    sheets = {s['properties']['title']: s for s in grid['sheets']}
    source = grid_cells(sheets['ADP'])
    rows = [[row.get(c, {}).get('formattedValue', '') for c in range(2)]
            for index, row in sorted(source.items())]
    counts = player_counts(rows)
    formulas = {category: grid_cells(sheets[category]).get(0, {}).get(0, {})
                .get('userEnteredValue', {}).get('formulaValue', '') for category in CATEGORIES}
    requests = resize_requests(grid, counts, formulas)
    limits = {sheets[category]['properties']['sheetId']: counts[category] + 1 for category in CATEGORIES}
    requests += [request for request in highlight_requests(grid)
                 if request['repeatCell']['range']['endRowIndex'] <=
                 limits[request['repeatCell']['range']['sheetId']]]
    if requests:
        book.batch_update({'requests': requests})
    return counts, bool(requests)


def grid_cells(sheet):
    result = {}
    for block in sheet.get('data', []):
        for offset, row in enumerate(block.get('rowData', [])):
            index = block.get('startRow', 0) + offset
            result.setdefault(index, {}).update({block.get('startColumn', 0) + c: value
                for c, value in enumerate(row.get('values', []))})
    return result


def highlight_requests(metadata):
    """Mirror player highlight fills by name; keep independent colour-scale rules."""
    sheets = {s['properties']['title']: s for s in metadata['sheets']}
    white = {'red': 1, 'green': 1, 'blue': 1}

    def color(cell):
        fmt = cell.get('userEnteredFormat', {})
        style = fmt.get('backgroundColorStyle', {})
        if 'rgbColor' in style:
            return style['rgbColor']
        if 'themeColor' in style:
            return cell.get('effectiveFormat', {}).get('backgroundColor', white)
        return fmt.get('backgroundColor', white)

    def rgb(value):
        return tuple(round(value.get(k, 0), 6) for k in ('red', 'green', 'blue'))

    source = {}
    for index, row in grid_cells(sheets['ADP']).items():
        name = row.get(1, {}).get('formattedValue', '').strip().casefold()
        if index and name:
            if name in source:
                raise ValueError('Duplicate ADP player names; highlights were not changed.')
            source[name] = [color(row.get(c, {})) for c in range(4)]

    requests = []
    for category in CATEGORIES:
        sheet = sheets[category]
        for index, row in grid_cells(sheet).items():
            name = row.get(1, {}).get('formattedValue', '').strip().casefold()
            if not index or name not in source:
                continue
            for c, desired in enumerate(source[name]):
                if rgb(color(row.get(c, {}))) == rgb(desired):
                    continue
                requests.append({'repeatCell': {
                    'range': {'sheetId': sheet['properties']['sheetId'],
                              'startRowIndex': index, 'endRowIndex': index + 1,
                              'startColumnIndex': c, 'endColumnIndex': c + 1},
                    'cell': {'userEnteredFormat': {'backgroundColor': desired}},
                    'fields': 'userEnteredFormat.backgroundColor,userEnteredFormat.backgroundColorStyle'}})
    return requests
