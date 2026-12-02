"""Independent one-turn lists, bound to a round, channel and team emoji."""
import re


def split_round_header(text):
    lines = text.strip().splitlines()
    if not lines or not re.match(r'^round\b', lines[0], re.I):
        return None, text
    match = re.fullmatch(r'round\s+(\d+)', lines[0], re.I)
    if not match or not 1 <= int(match[1]) <= 10:
        raise ValueError('Use `!setlist round 5` followed by players on separate lines. Round must be 1–10.')
    return str(int(match[1])), '\n'.join(lines[1:])


def select_list(entry, turn=None):
    turn = turn or {}
    key = str(turn.get('round', ''))
    slot = entry.get('round_lists', {}).get(key)
    if slot and not turn.get('team_emoji'):
        return [], key, None  # Never guess between a GM's two teams.
    def matches(emoji, channel):
        return (not turn.get('team_emoji') or emoji == turn['team_emoji']) and (
            not channel or not turn.get('channel_id') or channel == turn['channel_id'])
    if slot and matches(slot.get('emoji'), slot.get('channel_id')):
        return slot.get('picks', []), key, slot.get('emoji')
    if matches(entry.get('emoji'), None):
        return entry.get('picks', []), None, entry.get('emoji')
    return [], None, None


def consume_list(entry, key, saved):
    if key is None:
        if entry.get('picks') is saved:
            entry['picks'] = []
            return True
    else:
        slot = entry.get('round_lists', {}).get(key)
        if slot and slot.get('picks') is saved:
            del entry['round_lists'][key]
            return True
    return False


def track_scheduled(entry, channel_id, turn, author_id, content):
    """Clear only the completed round; remove taken options from future lists."""
    changed, notices = False, []
    if turn.get('price_required') and not re.search(r'\$\s*[-−]?\d|[-−]?\d+\$|\([-−]?\d+\)', content):
        return changed, notices
    for key, slot in list(entry.get('round_lists', {}).items()):
        if slot.get('channel_id') != channel_id:
            continue
        owner = slot.get('emoji') and slot['emoji'] in content
        if owner and turn.get('round') == int(key):
            changed |= consume_list(entry, key, slot.get('picks'))
            continue
        for option in list(slot.get('picks', [])):
            if option['player'].casefold() in content.casefold():
                slot['picks'].remove(option)
                changed = True
                notices.append((key, option['player']))
    return changed, notices
