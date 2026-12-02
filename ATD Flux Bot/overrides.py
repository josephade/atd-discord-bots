"""Scoped, one-time commissioner price overrides applied before Flux is frozen."""
import json
import math
import os
import secrets
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


def load_plan(path):
    file = Path(path)
    return json.loads(file.read_text(encoding='utf-8')) if file.exists() else None


def normalize(name):
    return ''.join(c for c in unicodedata.normalize('NFD', name).casefold() if c.isalnum())


def select_plan(document, *, channel_id, spreadsheet_id, worksheet_gid, round_number):
    if not document:
        return None
    scope = (str(channel_id), str(spreadsheet_id), str(worksheet_gid), round_number)
    matches = [p for p in document.get('plans', [document]) if p.get('status') == 'pending' and
               (str(p['channel_id']), str(p['spreadsheet_id']), str(p['worksheet_gid']), p['round']) == scope]
    if len(matches) > 1:
        raise ValueError('Multiple fixed price plans match this conference and round.')
    return matches[0] if matches else None


def plan_values(plan, rows, *, channel_id, spreadsheet_id, worksheet_gid, round_number, vol):
    if not plan or plan.get('status') != 'pending':
        return {}
    scope = (str(channel_id), str(spreadsheet_id), str(worksheet_gid), round_number)
    target = (str(plan['channel_id']), str(plan['spreadsheet_id']), str(plan['worksheet_gid']), plan['round'])
    if scope != target:
        return {}
    if vol != plan['vol']:
        raise ValueError('The queued price overrides require !flux %s.' % plan['vol'])
    header = rows[0]
    player_col = header.index('Player')
    previous_header = 'Value' if round_number == 2 else 'Round %s' % (round_number - 1)
    previous_col = header.index(previous_header)
    result = {}
    for item in plan['players']:
        matches = [(i, row) for i, row in enumerate(rows[1:], start=1)
                   if len(row) > player_col and normalize(row[player_col]) == normalize(item['player'])]
        if len(matches) != 1:
            raise ValueError('Override player must match exactly one sheet row: ' + item['player'])
        index, row = matches[0]
        if index in result:
            raise ValueError('Duplicate player in queued price overrides.')
        previous = float(str(row[previous_col]).replace('$', '').replace(',', '').strip())
        if math.floor(previous + .5) != item['previous_price']:
            raise ValueError('Round %s price changed for %s; check queued overrides before Flux.' % (round_number - 1, item['player']))
        value = float(item['value'])
        if not math.isfinite(value) or value < 0 or value.is_integer() or math.floor(value + .5) != item['target_price']:
            raise ValueError('Invalid queued decimal price for ' + item['player'])
        # Signed drop: negative values represent requested increases.
        if item['previous_price'] - item['target_price'] != item['drop'] or abs(item['drop']) > vol:
            raise ValueError('Invalid queued price change for ' + item['player'])
        result[index] = value
    return result


def mark_applied(path, plan, column):
    document = load_plan(path)
    matches = [p for p in document.get('plans', [document]) if p.get('id') == plan['id']] if document else []
    if len(matches) != 1:
        raise ValueError('The queued override plan changed while Flux was running.')
    current = matches[0]
    current.update(status='applied', applied_column=column, applied_at=datetime.now(timezone.utc).isoformat())
    file = Path(path)
    temp = file.with_suffix('.tmp')
    temp.write_text(json.dumps(document, indent=2), encoding='utf-8')
    os.replace(temp, file)


def _schedules(document):
    if not document:
        return []
    return document.get('schedules', [document])


def prepare_scheduled_plan(path, rows, *, channel_id, spreadsheet_id, worksheet_gid, round_number, vol):
    document = load_plan(path)
    scope = (str(channel_id), str(spreadsheet_id), str(worksheet_gid))
    matches = [s for s in _schedules(document)
               if round_number in s.get('rounds', []) and scope ==
               (str(s['channel_id']), str(s['spreadsheet_id']), str(s['worksheet_gid']))]
    if len(matches) > 1:
        raise ValueError('Multiple Flux schedules match this conference and round.')
    if not matches:
        return None
    schedule = matches[0]
    if vol != schedule['vol']:
        raise ValueError('The scheduled price increases require !flux %s.' % schedule['vol'])
    plans = schedule.setdefault('round_plans', {})
    existing = plans.get(str(round_number))
    if existing:
        return existing
    minimum, maximum = schedule['min_increase'], schedule['max_increase']
    if not 1 <= minimum <= maximum <= vol:
        raise ValueError('Scheduled increases must be between $1 and the Flux range.')
    header = rows[0]
    player_col = header.index('Player')
    previous_col = header.index('Value' if round_number == 2 else 'Round %s' % (round_number - 1))
    players = []
    for name in schedule['players']:
        if normalize(name) in {normalize(n) for n in schedule.get('excluded_players_by_round', {}).get(str(round_number), [])}:
            continue
        matches = [row for row in rows[1:] if len(row) > player_col and normalize(row[player_col]) == normalize(name)]
        if len(matches) != 1:
            raise ValueError('Scheduled player must match exactly one sheet row: ' + name)
        row = matches[0]
        previous = math.floor(float(str(row[previous_col]).replace('$', '').replace(',', '').strip()) + .5)
        increase = minimum + secrets.randbelow(maximum - minimum + 1)
        target_price = previous + increase
        players.append(dict(player=row[player_col], previous_price=previous, target_price=target_price,
                            drop=-increase, value=round(target_price + .05 + secrets.randbelow(300000000000) / 1000000000000, 12)))
    plan = dict(id='%s-round-%s' % (schedule['id'], round_number), status='pending', channel_id=channel_id,
                spreadsheet_id=spreadsheet_id, worksheet_gid=worksheet_gid, round=round_number, vol=vol, players=players)
    plan_values(plan, rows, channel_id=channel_id, spreadsheet_id=spreadsheet_id,
                worksheet_gid=worksheet_gid, round_number=round_number, vol=vol)
    plans[str(round_number)] = plan
    file = Path(path)
    temp = file.with_suffix('.tmp')
    temp.write_text(json.dumps(document, indent=2), encoding='utf-8')
    os.replace(temp, file)
    return plan


def mark_scheduled_applied(path, plan, column):
    document = load_plan(path)
    matches = [s.get('round_plans', {}).get(str(plan['round'])) for s in _schedules(document)]
    matches = [p for p in matches if p and p.get('id') == plan['id']]
    if len(matches) != 1:
        raise ValueError('The scheduled increase plan changed while Flux was running.')
    current = matches[0]
    current.update(status='applied', applied_column=column, applied_at=datetime.now(timezone.utc).isoformat())
    file = Path(path)
    temp = file.with_suffix('.tmp')
    temp.write_text(json.dumps(document, indent=2), encoding='utf-8')
    os.replace(temp, file)
