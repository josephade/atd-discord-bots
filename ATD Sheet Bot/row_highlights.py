"""Remove legacy highlight rules so ordinary cell fills remain editable."""
MARKER = '=N("ATD Sheet Bot drafted rows")=0'


def legacy_rule_cleanup_requests(metadata, sheet_id):
    sheet = next(s for s in metadata['sheets'] if s['properties']['sheetId'] == sheet_id)
    managed = []
    for index, rule in enumerate(sheet.get('conditionalFormats', [])):
        condition = rule.get('booleanRule', {}).get('condition', {})
        if condition.get('type') == 'CUSTOM_FORMULA' and condition.get('values') == [
                {'userEnteredValue': MARKER}]:
            managed.append(index)
    return [{'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': index}}
            for index in reversed(managed)]
