"""Final sheet standings and conservative Discord GM attribution."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from votes import normalize, resolve_member


def standings(rows, allow_negative_wins=False):
    tables = []
    for index, row in enumerate(rows):
        for col, value in enumerate(row):
            if normalize(value) == 'team' and [normalize(c) for c in row[col+1:col+4]] == ['wins', 'losses', 'gm']:
                tables.append((index, col))
    if len(tables) != 1:
        raise ValueError('Expected one final standings table headed Team, Wins, Losses, GM in the voting tab.')
    index, col = tables[0]
    result, seen = [], set()
    for row in rows[index+1:]:
        cells = [(row[i].strip() if i < len(row) else '') for i in range(col, col+4)]
        if not any(cells):
            break
        team, wins, losses, gm = cells
        team = team.strip('[] ')
        try:
            w, l = Decimal(wins), Decimal(losses)
        except InvalidOperation:
            raise ValueError(f'Final standings for {team or "an unnamed team"} have missing or invalid wins/losses.') from None
        if not team or not w.is_finite() or not l.is_finite() or l < 0 or (w < 0 and not allow_negative_wins):
            raise ValueError('Final standings contain an invalid team or record.')
        if w < 0 and w + l != 82:
            raise ValueError(f'{team}: negative wins must retain an 82-game season total in the sheet.')
        if normalize(team) in seen:
            raise ValueError(f'Duplicate standings entry for {team}.')
        seen.add(normalize(team))
        result.append(dict(team=team, wins=str(w), losses=str(l), gm=gm))
    if not result:
        raise ValueError('The final standings table has no teams yet.')
    # Exact formula values determine seeds; sheet order breaks exact ties.
    result.sort(key=lambda r: Decimal(r['wins']), reverse=True)
    return [dict(r, seed=i+1) for i, r in enumerate(result)]


def record_text(row):
    # Keep displayed records consistent with the formula's season total.
    wins, losses = Decimal(row['wins']), Decimal(row['losses'])
    w = max(0, int(wins.quantize(Decimal('1'), rounding=ROUND_HALF_UP)))
    total = wins+losses
    l = int(total)-w if total == total.to_integral_value() else int(losses.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return f'{w}-{l}'


def paired_standings(original_rows, final_rows):
    """Join explicit before/after tables by team, never by seed or GM row order."""
    originals = {normalize(r['team']): r for r in standings(original_rows)}
    finals = standings(final_rows, allow_negative_wins=True)
    if set(originals) != {normalize(r['team']) for r in finals}:
        raise ValueError('Original and final standings must contain exactly the same teams. Nothing was revealed.')
    for result in finals:
        original = dict(originals[normalize(result['team'])])
        # Only the numeric annotation at the end is a deduction; other
        # parenthetical GM nicknames remain intact.
        match = re.search(r'\s*\(\s*(\d+)\s*\)\s*$', original['gm'])
        deduction = int(match.group(1)) if match else 0
        if match:
            original['gm'] = original['gm'][:match.start()].strip()
        if not original['gm']:
            raise ValueError(f'{original["team"]}: the original standings need a GM label.')
        result.update(gm=original['gm'], original=original, win_deduction=deduction,
                      record_source='paired_standings')
    return finals


def original_record_lines(result, draft):
    """Report the measured original record, not final wins plus a deduction."""
    original = result['original']
    lines = [f'Before deductions and balancing: **{record_text(original)} · {ordinal(original["seed"])} Seed**.']
    deduction = result['win_deduction']
    if deduction:
        lines.append(f'Win deduction: **−{deduction} wins**.')
    lines.append('Final record includes league balancing. The voting image shows the original voter selections.')
    from penalties import carryover_details
    carry = carryover_details(result, draft)
    if carry:
        lines.append(f'The remaining **{carry["carryover_wins"]}-win deduction carries over to ATD {carry["carryover_to_draft"]}**.')
    return lines


def ordinal(number):
    suffix = 'th' if 10 <= number % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return f'{number}{suffix}'


def gm_parts(row, members, aliases):
    """[(sheet name, Discord ID or None)] for each GM named in the cell."""
    def identify(name):
        # Confirmed IDs remain valid historical identities after leaving a guild.
        if normalize(name) in aliases:
            return int(aliases[normalize(name)])
        member = resolve_member(name, members, aliases)
        return member.id if member else None

    whole = identify(row['gm'])
    if whole:
        return [(row['gm'], whole)]
    parts = re.split(r'\s*(?:/|,|&|\band\b)\s*', row['gm'], flags=re.I)
    if len(parts) == 1:
        # Some standings use "Cruz Hayden" instead of "Cruz / Hayden".
        # Split only when every individual token has a verified identity;
        # never guess a partial name or silently drop a co-GM.
        words = row['gm'].split()
        resolved = [(name, identify(name)) for name in words]
        if len(words) > 1 and all(uid for _, uid in resolved):
            return resolved
    return [(p, identify(p)) for p in parts if p.strip()]


def gm_ids(row, members, aliases, explicit=()):
    resolved = [uid for _, uid in gm_parts(row, members, aliases)]
    # A complete verified live GM label takes priority over an old team
    # override, which may belong to a previous version of the standings.
    if resolved and all(resolved):
        return list(dict.fromkeys(resolved))
    if explicit:
        return list(dict.fromkeys(explicit))
    # Never partially credit an ambiguous co-GM cell.
    return list(dict.fromkeys(resolved)) if resolved and all(resolved) else []


def comparison(current, previous, user_id):
    delta = max(Decimal(0), Decimal(current['wins']))-max(Decimal(0), Decimal(previous['wins']))
    amount = format(abs(delta).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP), 'f').removesuffix('.0')
    change = f'improved by {amount}' if delta > 0 else f'decreased by {amount}' if delta < 0 else 'unchanged at the same number of'
    return f"<@{user_id}>: {change} wins compared with ATD {previous['draft']} (formula values)."
