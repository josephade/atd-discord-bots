"""Single PNG reports for private owner suspect statistics and penalties."""
from io import BytesIO
from pathlib import Path
import math
import re
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont


def font(size, bold=False):
    filename = 'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    for path in (Path('/usr/share/fonts/truetype/dejavu') / filename,
                 Path('C:/Windows/Fonts') / ('arialbd.ttf' if bold else 'arial.ttf')):
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def render_report(draft_name, stats):
    rows = sorted(stats['gms'], key=lambda r: (-r['correct'], -r['used'], r['name'].casefold(), r['user_id']))
    columns = 2 if len(rows) > 16 else 1
    per_column = max(1, math.ceil(len(rows) / columns))
    width, margin, gap = 1600, 48, 28
    panel_width = (width - 2 * margin - gap * (columns - 1)) // columns
    row_height, table_y = 46, 382
    height = table_y + 68 + per_column * row_height + 122
    canvas = Image.new('RGB', (width, height), '#0b111b')
    draw = ImageDraw.Draw(canvas)
    white, muted, accent, green, red = '#f0f4fa', '#9caec4', '#f5bd58', '#67d8b0', '#f49b9b'

    def text(x, y, value, size=24, color=white, bold=False, anchor=None):
        draw.text((x, y), str(value), font=font(size, bold), fill=color, anchor=anchor)

    def fit(value, max_width, size=23):
        value = re.sub(r'<a?:[^:<>]+:\d+>', '', str(value)).replace('\n', ' ').strip()
        original = value
        while draw.textlength(value, font=font(size)) > max_width and value:
            value = value[:-1]
        return value + '…' if value != original else value

    draw.rectangle((0, 0, width, 7), fill=accent)
    text(margin, 35, 'ATD  /  SUSPECT REPORT', 22, accent, True)
    text(margin, 80, fit(draft_name, width - 2 * margin, 42), 42, bold=True)
    text(margin, 143, 'Every GM. Every used guess. Market purchases included.', 24, muted)

    metrics = [('GUESSES USED', stats['used'], white), ('CORRECT', stats['correct'], green),
               ('INCORRECT', stats['wrong'], red), ('ACCURACY', f'{stats["accuracy"]:.1f}%', accent),
               ('EXTRA GUESSES BOUGHT', stats['bought'], white), ('MARKET WIN COST', stats['market_cost'], accent)]
    tile_width = (width - 2 * margin - 5 * 14) // 6
    for i, (label, value, color) in enumerate(metrics):
        x = margin + i * (tile_width + 14)
        draw.rounded_rectangle((x, 211, x + tile_width, 327), radius=15, fill='#172231')
        text(x + 17, 229, label, 16, muted, True)
        text(x + 17, 258, value, 40, color, True)
    text(margin, 349, 'GM BREAKDOWN', 18, muted, True)
    text(width-margin, 349, 'Correct guesses first  ·  Partners listed individually', 18, muted, anchor='ra')
    for col in range(columns):
        x = margin + col * (panel_width + gap)
        draw.rounded_rectangle((x, table_y, x + panel_width, height - 108), radius=16, fill='#131e2c')
        # Name uses the flexible space; all numeric columns have aligned right edges.
        positions = [x + panel_width - offset for offset in (340, 250, 155, 30)]
        text(x + 20, table_y + 21, 'GM', 18, muted, True)
        for px, label in zip(positions, ('USED', 'RIGHT', 'WRONG', 'BOUGHT')):
            text(px, table_y + 21, label, 17, muted, True, anchor='ra')
        for index, row in enumerate(rows[col * per_column:(col + 1) * per_column]):
            y = table_y + 62 + index * row_height
            if index % 2 == 0:
                draw.rectangle((x + 2, y - 4, x + panel_width - 2, y + row_height - 4), fill='#192637')
            text(x + 20, y + 4, fit(row['name'], panel_width - 400), 23)
            for px, value, color in zip(positions, (row['used'], row['correct'], row['used'] - row['correct'], row['bought']),
                                         (white, green if row['correct'] else muted, red if row['used'] > row['correct'] else muted, accent if row['bought'] else muted)):
                text(px, y + 4, value, 23, color, bold=True, anchor='ra')
    if not rows:
        text(margin + 22, table_y + 66, 'No GMs registered.', color=muted)
    text(margin, height - 81, 'Used = submitted guesses only. Rejected guesses are excluded. Bought = confirmed purchases credited to the buyer.', 18, muted)
    text(margin, height - 49, 'Duo allowances are shared; no team ownership is shown.', 18, muted)
    text(width - margin, height - 49, datetime.now(timezone.utc).strftime('Updated %d %b %Y · %H:%M UTC'), 18, muted, anchor='ra')
    output = BytesIO()
    canvas.save(output, format='PNG', optimize=True)
    output.seek(0)
    return output


async def load_catch_logos(catches):
    """Fetch only Discord CDN emojis; unavailable logos never block the report."""
    import asyncio
    import aiohttp
    ids = {match.group(1) for row in catches
           if (match := re.fullmatch(r'<a?:[^:<>]+:(\d+)>', row['logo']))}
    if not ids:
        return {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
        async def fetch(emoji_id):
            try:
                async with session.get(f'https://cdn.discordapp.com/emojis/{emoji_id}.png?size=96') as response:
                    if response.status == 200:
                        return emoji_id, await response.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            return emoji_id, None
        return dict(await asyncio.gather(*(fetch(emoji_id) for emoji_id in ids)))


def render_penalties(draft_name, data, logos=None):
    summary, catches = data['summary'], data['catches']
    logos = logos or {}
    width, margin, row_height = 1600, 48, 72
    table_y = 352
    catches_y = table_y + 64 + max(1, len(summary)) * row_height + 50
    height = catches_y + 76 + max(1, len(catches)) * 90 + 90
    image = Image.new('RGB', (width, height), '#0b111b')
    draw = ImageDraw.Draw(image)
    white, muted, accent, red, green = '#f0f4fa', '#9caec4', '#f5bd58', '#f49b9b', '#67d8b0'

    def text(x, y, value, size=24, color=white, bold=False, anchor=None):
        draw.text((x, y), str(value), font=font(size, bold), fill=color, anchor=anchor)

    def fitted(x, y, value, max_width, size=25, color=white, bold=False):
        value = re.sub(r'<a?:[^:<>]+:\d+>', '', str(value)).replace('\n', ' ').strip()
        while size > 18 and draw.textlength(value, font=font(size, bold)) > max_width:
            size -= 1
        if draw.textlength(value, font=font(size, bold)) > max_width:
            while value and draw.textlength(value + '…', font=font(size, bold)) > max_width:
                value = value[:-1]
            value += '…'
        text(x, y, value, size, color, bold)

    draw.rectangle((0, 0, width, 7), fill=accent)
    text(margin, 34, 'ATD  /  SUSPECT PENALTIES', 22, accent, True)
    fitted(margin, 78, draft_name, width - 2 * margin, 42, bold=True)
    text(margin, 142, 'Wins lost, market purchases and the GMs behind every correct guess.', 24, muted)
    metrics = [('TOTAL WINS LOST', sum(r['total_wins'] for r in summary)),
               ('LOST TO CORRECT GUESSES', sum(r['caught_wins'] for r in summary)),
               ('LOST TO MARKET PURCHASES', sum(r['market_wins'] for r in summary)),
               ('EXTRA GUESSES BOUGHT', sum(r['bought_guesses'] for r in summary))]
    tile_width = (width - 2 * margin - 3 * 20) // 4
    for i, (label, value) in enumerate(metrics):
        x = margin + i * (tile_width + 20)
        draw.rounded_rectangle((x, 207, x + tile_width, 316), radius=14, fill='#172231')
        text(x + 20, 225, label, 17, muted, True)
        text(x + 20, 251, value, 39, accent, True)

    text(margin, table_y - 25, 'WIN DEDUCTIONS', 18, muted, True)
    end = table_y + 62 + max(1, len(summary)) * row_height
    draw.rounded_rectangle((margin, table_y, width - margin, end), radius=14, fill='#131e2c')
    text(margin + 20, table_y + 18, 'GM / CO-GMs', 19, muted, True)
    numeric = [(820, 'CAUGHT'), (1055, 'MARKET'), (1295, 'GUESSES BOUGHT'), (1528, 'TOTAL LOST')]
    for x, label in numeric:
        text(x, table_y + 18, label, 18, muted, True, 'ra')
    for i, row in enumerate(summary):
        y = table_y + 58 + i * row_height
        if i % 2 == 0:
            draw.rectangle((margin + 2, y, width - margin - 2, y + row_height), fill='#192637')
        names = row['names']
        if len(names) <= 1:
            fitted(margin + 20, y + 21, ' / '.join(names), 590)
        else:
            fitted(margin + 20, y + 5, ' / '.join(names[:1]), 590, 24)
            fitted(margin + 20, y + 36, ' / '.join(names[1:]), 590, 24)
        for (x, _), value, color in zip(numeric,
                (f'−{row["caught_wins"]}W' if row['caught_wins'] else '—',
                 f'−{row["market_wins"]}W' if row['market_wins'] else '—',
                 row['bought_guesses'], f'−{row["total_wins"]}W'),
                (red if row['caught_wins'] else muted, accent if row['market_wins'] else muted, white, red)):
            text(x, y + 21, value, 25, color, True, 'ra')
    if not summary:
        text(margin + 20, table_y + 82, 'No win deductions recorded.', color=muted)

    text(margin, catches_y - 26, 'CORRECT GUESSES  /  WHO CAUGHT WHO', 18, muted, True)
    draw.rounded_rectangle((margin, catches_y, width - margin, height - 76), radius=14, fill='#131e2c')
    for x, label in [(68, 'GM CAUGHT'), (460, 'THEIR TEAM'), (980, 'CAUGHT BY'), (1325, 'PENALTY')]:
        text(x, catches_y + 18, label, 18, muted, True)
    for i, row in enumerate(catches):
        y = catches_y + 61 + i * 90
        if i % 2 == 0:
            draw.rectangle((margin + 2, y, width - margin - 2, y + 90), fill='#192637')
        fitted(68, y + 27, row['target_name'], 360)
        match = re.fullmatch(r'<a?:[^:<>]+:(\d+)>', row['logo'])
        raw = logos.get(match.group(1)) if match else None
        team_x = 460
        if raw:
            try:
                logo = Image.open(BytesIO(raw)).convert('RGBA')
                logo.thumbnail((50, 50))
                image.paste(logo, (460, y + 19), logo)
                team_x += 65
            except (OSError, ValueError):
                pass
        fitted(team_x, y + 27, row['team'], 950 - team_x, 24)
        fitted(980, y + 27, row['guesser_name'], 315, 24, green)
        if row['penalty_kind'] == 'odds_percent':
            text(1325, y + 16, f'−{row["penalty_amount"]}pp odds', 23, red, True)
            text(1325, y + 49, 'Next matchup', 18, muted)
        else:
            text(1325, y + 27, f'−{row["penalty_amount"]} wins', 25, red, True)
    if not catches:
        text(68, catches_y + 88, 'No correct guesses recorded.', color=muted)
    text(margin, height - 48, 'Duo deductions count once per team. Market = 5 wins per extra guess. Playoff odds penalties are separate from wins.', 18, muted)
    output = BytesIO()
    image.save(output, format='PNG', optimize=True)
    output.seek(0)
    return output
