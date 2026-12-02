# db.py
# Sqlite persistence for ATD Draft Theme Bot.
#
# Picks (and everything else theme-specific) live only in this database —
# never in Google Sheets — until a GM's final roster is validated and
# written out by sheets.write_draft_results(). That's what keeps picks
# secret during the draft regardless of which theme is running.

import json
import os
import sqlite3
import re
import unicodedata
import math
from datetime import datetime, timezone
from contextlib import contextmanager

from config import DB_PATH

os.makedirs(os.path.dirname(DB_PATH) or '.', exist_ok=True)


@contextmanager
def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys = ON')
    try:
        with con:
            yield con
    finally:
        con.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db():
    with _conn() as con:
        con.execute('''
            CREATE TABLE IF NOT EXISTS drafts (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id         INTEGER,
                admin_channel_id INTEGER,
                theme            TEXT NOT NULL,
                name             TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'setup',
                settings_json    TEXT NOT NULL DEFAULT '{}',
                state_json       TEXT NOT NULL DEFAULT '{}',
                created_at       TEXT NOT NULL
            )
        ''')
        con.execute('''
            CREATE TABLE IF NOT EXISTS drafters (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id          INTEGER NOT NULL REFERENCES drafts(id),
                user_id           INTEGER NOT NULL,
                display_name      TEXT,
                seat_index        INTEGER,
                division          INTEGER,
                skip_count        INTEGER NOT NULL DEFAULT 0,
                roster_submitted  INTEGER NOT NULL DEFAULT 0,
                state_json        TEXT NOT NULL DEFAULT '{}',
                UNIQUE(draft_id, user_id)
            )
        ''')
        con.execute('''
            CREATE TABLE IF NOT EXISTS picks (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id      INTEGER NOT NULL REFERENCES drafts(id),
                drafter_id    INTEGER NOT NULL REFERENCES drafters(id),
                player        TEXT NOT NULL,
                round_number  INTEGER,
                pick_number   INTEGER,
                auto_pick     INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT NOT NULL
            )
        ''')
        con.execute('''
            CREATE TABLE IF NOT EXISTS relay_messages (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id         INTEGER NOT NULL REFERENCES drafts(id),
                from_drafter_id  INTEGER NOT NULL REFERENCES drafters(id),
                round_number     INTEGER,
                content          TEXT NOT NULL,
                created_at       TEXT NOT NULL
            )
        ''')
        con.execute('''
            CREATE TABLE IF NOT EXISTS suspect_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id INTEGER NOT NULL REFERENCES drafts(id),
                message_id INTEGER NOT NULL UNIQUE,
                guesser_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                logo TEXT NOT NULL,
                correct INTEGER NOT NULL,
                charged INTEGER NOT NULL,
                phase TEXT NOT NULL,
                penalty_kind TEXT,
                penalty_amount INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        ''')

        con.execute("""CREATE TABLE IF NOT EXISTS suspect_purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER NOT NULL REFERENCES drafts(id),
            message_id INTEGER NOT NULL UNIQUE,
            buyer_id INTEGER NOT NULL,
            team_users TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity > 0),
            cost INTEGER NOT NULL CHECK(cost > 0),
            status TEXT NOT NULL DEFAULT 'pending',
            expires_at REAL NOT NULL,
            created_at TEXT NOT NULL,
            confirmed_at TEXT
        )""")


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    if 'settings_json' in d:
        d['settings'] = json.loads(d.pop('settings_json') or '{}')
    if 'state_json' in d:
        d['state'] = json.loads(d.pop('state_json') or '{}')
    return d


# ── Drafts ────────────────────────────────────────────────────────────────────
def create_draft(guild_id: int, admin_channel_id: int | None, theme: str, name: str,
                  settings: dict) -> int:
    with _conn() as con:
        cur = con.execute(
            'INSERT INTO drafts (guild_id, admin_channel_id, theme, name, settings_json, state_json, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (guild_id, admin_channel_id, theme, name, json.dumps(settings), '{}', _now()),
        )
        return cur.lastrowid


def get_draft(draft_id: int) -> dict | None:
    with _conn() as con:
        return _row(con.execute('SELECT * FROM drafts WHERE id = ?', (draft_id,)).fetchone())


def record_suspect(draft_id, message_id, guesser_id, target_id, logo, correct,
                   phase, expected_state, consume_wrong=True, allow_repeat=False, attempt_user_ids=None,
                   caught_user_ids=None):
    """Atomically enforce attempt/catch limits and persist the penalty audit."""
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        previous = con.execute('SELECT id FROM suspect_attempts WHERE message_id=?', (message_id,)).fetchone()
        if previous:
            return {'status': 'replay'}
        draft = con.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone()
        if not draft or draft['status'] not in ('active', 'paused', 'complete'):
            return {'status': 'closed'}
        state = json.loads(draft['state_json'])
        if state.get('identities_revealed'):
            return {'status': 'revealed'}
        if state != expected_state:
            return {'status': 'changed'}
        users = sorted(set(attempt_user_ids or []) | {guesser_id})
        placeholders = ','.join('?' for _ in users)
        used = con.execute(f'SELECT COALESCE(SUM(charged),0) FROM suspect_attempts WHERE draft_id=? AND guesser_id IN ({placeholders})',
                           (draft_id, *users)).fetchone()[0]
        purchased = con.execute(f"SELECT COALESCE(SUM(quantity),0) FROM suspect_purchases WHERE draft_id=? AND buyer_id IN ({placeholders}) AND status='confirmed'", (draft_id, *users)).fetchone()[0]
        allowance = 1 + purchased
        targets = sorted(set(caught_user_ids or []) | {target_id})
        target_params = ','.join('?' for _ in targets)
        if not allow_repeat and con.execute(f'SELECT 1 FROM suspect_attempts WHERE draft_id=? AND target_id IN ({target_params}) AND correct=1',
                                           (draft_id, *targets)).fetchone():
            return {'status': 'caught', 'remaining': max(0, allowance - used)}
        target_guesses = con.execute(f'SELECT COUNT(*) FROM suspect_attempts WHERE draft_id=? AND target_id IN ({target_params}) AND charged=1',
                                     (draft_id, *targets)).fetchone()[0]
        if target_guesses >= 5:
            return {'status': 'target_limit', 'remaining': max(0, allowance - used)}
        if used >= allowance:
            return {'status': 'limit', 'remaining': 0}
        charged = bool(correct or consume_wrong)
        kind = ('wins' if phase == 'draft' else 'odds_percent') if correct else None
        amount = (5 if phase == 'draft' else 10) if correct else 0
        con.execute('''INSERT INTO suspect_attempts
            (draft_id,message_id,guesser_id,target_id,logo,correct,charged,phase,penalty_kind,penalty_amount,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
            (draft_id, message_id, guesser_id, target_id, logo, int(correct), int(charged), phase, kind, amount, _now()))
        return {'status': 'correct' if correct else 'wrong', 'remaining': max(0, allowance - used - int(charged)),
                'penalty_kind': kind, 'penalty_amount': amount,
                'target_limit_reached': target_guesses+int(charged) >= 5}


def suspect_attempts(draft_id):
    with _conn() as con:
        return [dict(row) for row in con.execute('SELECT * FROM suspect_attempts WHERE draft_id=? ORDER BY id', (draft_id,))]


def suspect_statistics(draft_id, include_gms=False):
    """Count spent guesses and confirmed purchases in one read snapshot."""
    with _conn() as con:
        con.execute('BEGIN')
        row = con.execute('''SELECT COUNT(*) AS used,
            COALESCE(SUM(correct), 0) AS correct
            FROM suspect_attempts WHERE draft_id=? AND charged=1''', (draft_id,)).fetchone()
        purchases = con.execute('''SELECT COALESCE(SUM(quantity), 0) AS bought,
            COALESCE(SUM(cost), 0) AS market_cost
            FROM suspect_purchases WHERE draft_id=? AND status='confirmed' ''', (draft_id,)).fetchone()
        result = dict(used=row['used'], correct=row['correct'],
                    wrong=row['used'] - row['correct'],
                    accuracy=100 * row['correct'] / row['used'] if row['used'] else 0,
                    bought=purchases['bought'], market_cost=purchases['market_cost'])
        if include_gms:
            gms = {r['user_id']: dict(user_id=r['user_id'], name=r['display_name'] or str(r['user_id']),
                                     used=0, correct=0, bought=0)
                   for r in con.execute('SELECT user_id,display_name FROM drafters WHERE draft_id=?', (draft_id,))}
            def gm(uid):
                return gms.setdefault(uid, dict(user_id=uid, name=str(uid), used=0, correct=0, bought=0))
            for r in con.execute('''SELECT guesser_id,COUNT(*) AS used,SUM(correct) AS correct
                                    FROM suspect_attempts WHERE draft_id=? AND charged=1 GROUP BY guesser_id''', (draft_id,)):
                gm(r['guesser_id']).update(used=r['used'], correct=r['correct'])
            for r in con.execute('''SELECT buyer_id,SUM(quantity) AS bought FROM suspect_purchases
                                    WHERE draft_id=? AND status='confirmed' GROUP BY buyer_id''', (draft_id,)):
                gm(r['buyer_id'])['bought'] = r['bought']
            result['gms'] = list(gms.values())
        return result


def suspect_remaining(draft_id, user_ids):
    """Read a team's shared free/purchased allowance, including replaced GMs."""
    with _conn() as con:
        users = _anonymous_ledger_users(con, draft_id, user_ids)
        if not users:
            return 0
        placeholders = ','.join('?' for _ in users)
        used = con.execute(
            f'SELECT COALESCE(SUM(charged),0) FROM suspect_attempts WHERE draft_id=? AND guesser_id IN ({placeholders})',
            (draft_id, *users)).fetchone()[0]
        bought = con.execute(
            f"SELECT COALESCE(SUM(quantity),0) FROM suspect_purchases WHERE draft_id=? AND buyer_id IN ({placeholders}) AND status='confirmed'",
            (draft_id, *users)).fetchone()[0]
        return max(0, 1 + bought - used)


def get_draft_by_name(name: str) -> dict | None:
    with _conn() as con:
        return _row(con.execute(
            'SELECT * FROM drafts WHERE lower(name) = lower(?) ORDER BY id DESC LIMIT 1', (name,)
        ).fetchone())


def list_drafts(guild_id: int | None = None, status: str | None = None) -> list[dict]:
    q = 'SELECT * FROM drafts WHERE 1=1'
    params: list = []
    if guild_id is not None:
        q += ' AND guild_id = ?'
        params.append(guild_id)
    if status is not None:
        q += ' AND status = ?'
        params.append(status)
    q += ' ORDER BY id DESC'
    with _conn() as con:
        return [_row(r) for r in con.execute(q, params).fetchall()]


def set_draft_status(draft_id: int, status: str):
    with _conn() as con:
        con.execute('UPDATE drafts SET status = ? WHERE id = ?', (status, draft_id))


def set_draft_state(draft_id: int, state: dict):
    with _conn() as con:
        con.execute('UPDATE drafts SET state_json = ? WHERE id = ?', (json.dumps(state), draft_id))


def update_draft_state(draft_id: int, patch: dict):
    draft = get_draft(draft_id)
    state = {**draft['state'], **patch}
    set_draft_state(draft_id, state)


def update_draft_settings(draft_id: int, patch: dict):
    draft = get_draft(draft_id)
    settings = {**draft['settings'], **patch}
    with _conn() as con:
        con.execute('UPDATE drafts SET settings_json = ? WHERE id = ?', (json.dumps(settings), draft_id))


# ── Drafters ──────────────────────────────────────────────────────────────────
def add_drafter(draft_id: int, user_id: int, display_name: str, seat_index: int | None = None,
                 division: int | None = None) -> int:
    with _conn() as con:
        cur = con.execute(
            'INSERT INTO drafters (draft_id, user_id, display_name, seat_index, division, state_json) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (draft_id, user_id, display_name, seat_index, division, '{}'),
        )
        return cur.lastrowid


def get_drafter(drafter_id: int) -> dict | None:
    with _conn() as con:
        return _row(con.execute('SELECT * FROM drafters WHERE id = ?', (drafter_id,)).fetchone())


def get_drafter_by_user(draft_id: int, user_id: int) -> dict | None:
    with _conn() as con:
        row = _row(con.execute(
            'SELECT * FROM drafters WHERE draft_id = ? AND user_id = ?', (draft_id, user_id)
        ).fetchone())
        return row if row and not row['state'].get('membership_removed') else None


def get_active_drafters_for_user(user_id: int) -> list[dict]:
    """All drafter rows for this user whose draft is currently setup/active/paused —
    used to route a bare DM to the right draft. Normally exactly one."""
    with _conn() as con:
        rows = con.execute('''
            SELECT drafters.* FROM drafters
            JOIN drafts ON drafts.id = drafters.draft_id
            WHERE drafters.user_id = ? AND drafts.status IN ('setup', 'active', 'paused')
        ''', (user_id,)).fetchall()
        return [_row(r) for r in rows if not json.loads(r['state_json']).get('membership_removed')]


def get_drafters_for_user(user_id: int, statuses: tuple[str, ...]) -> list[dict]:
    """Like get_active_drafters_for_user, but with a caller-chosen status
    set — for the rare command that needs to reach a draft outside the
    normal setup/active/paused window (e.g. Auto Draft's `!makeup` claims,
    which must still work after the draft is marked 'complete')."""
    with _conn() as con:
        placeholders = ','.join('?' for _ in statuses)
        rows = con.execute(f'''
            SELECT drafters.* FROM drafters
            JOIN drafts ON drafts.id = drafters.draft_id
            WHERE drafters.user_id = ? AND drafts.status IN ({placeholders})
        ''', (user_id, *statuses)).fetchall()
        return [_row(r) for r in rows if not json.loads(r['state_json']).get('membership_removed')]


def list_drafters(draft_id: int) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            'SELECT * FROM drafters WHERE draft_id = ? ORDER BY seat_index IS NULL, seat_index, id', (draft_id,)
        ).fetchall()
        return [_row(r) for r in rows if not json.loads(r['state_json']).get('membership_removed')]


def set_drafter_state(drafter_id: int, state: dict):
    with _conn() as con:
        con.execute('UPDATE drafters SET state_json = ? WHERE id = ?', (json.dumps(state), drafter_id))


def set_drafter_seat(drafter_id: int, seat_index: int):
    with _conn() as con:
        con.execute('UPDATE drafters SET seat_index = ? WHERE id = ?', (seat_index, drafter_id))


def set_drafter_division(drafter_id: int, division: int):
    with _conn() as con:
        con.execute('UPDATE drafters SET division = ? WHERE id = ?', (division, drafter_id))


def list_drafters_in_division(draft_id: int, division: int) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            'SELECT * FROM drafters WHERE draft_id = ? AND division = ? ORDER BY seat_index IS NULL, seat_index, id',
            (draft_id, division),
        ).fetchall()
        return [_row(r) for r in rows]


def update_drafter_state(drafter_id: int, patch: dict):
    drafter = get_drafter(drafter_id)
    state = {**drafter['state'], **patch}
    set_drafter_state(drafter_id, state)


def increment_skip(drafter_id: int) -> int:
    with _conn() as con:
        con.execute('UPDATE drafters SET skip_count = skip_count + 1 WHERE id = ?', (drafter_id,))
        return con.execute('SELECT skip_count FROM drafters WHERE id = ?', (drafter_id,)).fetchone()[0]


def set_roster_submitted(drafter_id: int, submitted: bool = True):
    with _conn() as con:
        con.execute('UPDATE drafters SET roster_submitted = ? WHERE id = ?', (int(submitted), drafter_id))


# ── Picks ─────────────────────────────────────────────────────────────────────
def record_pick(draft_id: int, drafter_id: int, player: str, round_number: int | None = None,
                 pick_number: int | None = None, auto_pick: bool = False) -> int:
    with _conn() as con:
        cur = con.execute(
            'INSERT INTO picks (draft_id, drafter_id, player, round_number, pick_number, auto_pick, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (draft_id, drafter_id, player, round_number, pick_number, int(auto_pick), _now()),
        )
        return cur.lastrowid


def commit_partner_pick(draft_id: int, pair_index: int, round_index: int, player: str, auto_pick: bool, state: dict, expected_state: dict) -> bool:
    """Commit both partners' picks and scheduler state in one transaction."""
    def key(value):
        folded = ''.join(c for c in unicodedata.normalize('NFKD', value).casefold() if not unicodedata.combining(c))
        return re.sub(r'[^a-z0-9]', '', folded)
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        draft = con.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone()
        if not draft or draft['status'] != 'active' or draft['theme'] != 'partner_draft':
            return False
        old = json.loads(draft['state_json'])
        if old != expected_state:
            return False
        pair = old['pairs'][pair_index]
        if round_index in pair.get('completed_rounds', []):
            return False
        turn = old['turns'][old['turn_index']] if old['turn_index'] < len(old['turns']) else None
        if round_index not in pair.get('owed_rounds', []) and turn != {'pair': pair_index, 'round': round_index}:
            return False
        if any(key(row[0]) == key(player) for row in con.execute('SELECT player FROM picks WHERE draft_id=?', (draft_id,))):
            return False
        for member_id in (pair['a'], pair['b']):
            if con.execute('SELECT 1 FROM picks WHERE draft_id=? AND drafter_id=? AND round_number=?',
                           (draft_id, member_id, round_index + 1)).fetchone():
                return False
        try:
            prices = {key(name): float(value) for name, value in old['prices'].items()}
            budget = float(json.loads(draft['settings_json']).get('budget', 100))
            spent = sum(prices[key(row[0])] for row in con.execute('SELECT player FROM picks WHERE draft_id=? AND drafter_id=?', (draft_id, pair['a'])))
            price = prices[key(player)]
            if not all(math.isfinite(value) and value >= 0 for value in (budget, spent, price)) or spent + price > budget:
                return False
        except (KeyError, TypeError, ValueError):
            return False
        for member_id in (pair['a'], pair['b']):
            con.execute('INSERT INTO picks (draft_id,drafter_id,player,round_number,pick_number,auto_pick,created_at) VALUES (?,?,?,?,?,?,?)',
                        (draft_id, member_id, player, round_index + 1, round_index + 1, int(auto_pick), _now()))
        con.execute('UPDATE drafts SET state_json=? WHERE id=?', (json.dumps(state, allow_nan=False), draft_id))
        return True


def get_picks(draft_id: int, drafter_id: int) -> list[str]:
    with _conn() as con:
        rows = con.execute(
            'SELECT player FROM picks WHERE draft_id = ? AND drafter_id = ? ORDER BY id', (draft_id, drafter_id)
        ).fetchall()
        return [r[0] for r in rows]


def get_pick_numbers(draft_id, drafter_id):
    with _conn() as con:
        return [r[0] for r in con.execute('SELECT pick_number FROM picks WHERE draft_id=? AND drafter_id=? AND pick_number IS NOT NULL',
                                        (draft_id, drafter_id)).fetchall()]


def get_pick_timestamps(draft_id: int, drafter_id: int) -> list[datetime]:
    """created_at for every pick, in draft order — used to derive an
    average time-between-picks stat (e.g. `!theme reveal <draft> <emoji>`)."""
    with _conn() as con:
        rows = con.execute(
            'SELECT created_at FROM picks WHERE draft_id = ? AND drafter_id = ? ORDER BY id', (draft_id, drafter_id)
        ).fetchall()
        return [datetime.fromisoformat(r[0]) for r in rows]


def get_all_picks(draft_id: int) -> dict[int, list[str]]:
    with _conn() as con:
        rows = con.execute(
            'SELECT drafter_id, player FROM picks WHERE draft_id = ? ORDER BY id', (draft_id,)
        ).fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        out.setdefault(r['drafter_id'], []).append(r['player'])
    return out


def get_taken_players(draft_id: int) -> set[str]:
    with _conn() as con:
        rows = con.execute('SELECT player FROM picks WHERE draft_id = ?', (draft_id,)).fetchall()
        return {r[0].lower() for r in rows}


# ── Relay messages (e.g. Anonymous Partner Draft's partner chat) ───────────────
def add_relay_message(draft_id: int, from_drafter_id: int, round_number: int, content: str) -> int:
    with _conn() as con:
        cur = con.execute(
            'INSERT INTO relay_messages (draft_id, from_drafter_id, round_number, content, created_at) '
            'VALUES (?, ?, ?, ?, ?)',
            (draft_id, from_drafter_id, round_number, content, _now()),
        )
        return cur.lastrowid


def relay_message_stats(draft_id: int, from_drafter_id: int) -> tuple[int, int]:
    """Returns (message_count, total_chars) sent by this drafter across the whole draft."""
    with _conn() as con:
        rows = con.execute(
            'SELECT content FROM relay_messages WHERE draft_id = ? AND from_drafter_id = ?',
            (draft_id, from_drafter_id),
        ).fetchall()
        return len(rows), sum(len(r[0]) for r in rows)


def suspect_purchases(draft_id):
    with _conn() as con:
        return [dict(row) for row in con.execute('SELECT * FROM suspect_purchases WHERE draft_id=? ORDER BY id', (draft_id,))]


def _check_suspect_purchase_limit(con, draft_id, team_users, quantity):
    users = _anonymous_ledger_users(con, draft_id, team_users)
    placeholders = ','.join('?' for _ in users)
    bought = con.execute(f"SELECT COALESCE(SUM(quantity),0) FROM suspect_purchases WHERE draft_id=? AND buyer_id IN ({placeholders}) AND status='confirmed'",
                         (draft_id, *users)).fetchone()[0]
    remaining = max(0, 10-bought)
    if quantity > remaining:
        raise ValueError(f'Your team can buy at most 10 extra suspect guesses per draft, shared by both partners. You have already bought {bought}; you can buy {remaining} more. No wins were charged.')


def create_suspect_purchase(draft_id, message_id, buyer_id, team_users, quantity):
    import time
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 10:
        raise ValueError('Buy between 1 and 10 extra suspect guesses. The maximum is 10 per team per draft, shared by partners.')
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        previous = con.execute('SELECT * FROM suspect_purchases WHERE message_id=?', (message_id,)).fetchone()
        if previous:
            return dict(previous)
        _check_suspect_purchase_limit(con, draft_id, team_users, quantity)
        cur = con.execute("""INSERT INTO suspect_purchases
            (draft_id,message_id,buyer_id,team_users,quantity,cost,expires_at,created_at)
            VALUES (?,?,?,?,?,?,?,?)""", (draft_id, message_id, buyer_id, json.dumps(sorted(team_users)), quantity, quantity*5, time.time()+300, _now()))
        return dict(con.execute('SELECT * FROM suspect_purchases WHERE id=?', (cur.lastrowid,)).fetchone())


def finish_suspect_purchase(purchase_id, buyer_id, team_users, confirm=True):
    import time
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT * FROM suspect_purchases WHERE id=?', (purchase_id,)).fetchone()
        if not row or row['buyer_id'] != buyer_id:
            raise ValueError('Only the GM who requested this purchase can confirm it.')
        if row['status'] != 'pending':
            return dict(row)
        if row['expires_at'] <= time.time():
            status = 'expired'
        elif not confirm:
            status = 'cancelled'
        else:
            draft = con.execute('SELECT * FROM drafts WHERE id=?', (row['draft_id'],)).fetchone()
            if not draft or draft['status'] not in ('active', 'paused', 'complete') or json.loads(draft['state_json']).get('identities_revealed'):
                raise ValueError('Suspect purchases are closed for this draft. No wins were charged.')
            if sorted(team_users) != json.loads(row['team_users']):
                raise ValueError('Your team assignment changed. Start a new purchase. No wins were charged.')
            _check_suspect_purchase_limit(con, row['draft_id'], team_users, row['quantity'])
            status = 'confirmed'
        con.execute('UPDATE suspect_purchases SET status=?,confirmed_at=? WHERE id=?', (status, _now() if status == 'confirmed' else None, purchase_id))
        return dict(con.execute('SELECT * FROM suspect_purchases WHERE id=?', (purchase_id,)).fetchone())


def anonymous_ledger_users(draft_id, user_ids):
    with _conn() as con:
        return _anonymous_ledger_users(con, draft_id, user_ids)


def _anonymous_ledger_users(con, draft_id, user_ids):
    users = set(user_ids)
    for row in con.execute('SELECT user_id,state_json FROM drafters WHERE draft_id=?', (draft_id,)):
        if row['user_id'] in users:
            users.update(json.loads(row['state_json']).get('former_user_ids', []))
    return sorted(users)


def remove_anonymous_member(draft_id, expected_state, user_id, actor_id):
    """Revoke membership, retaining historical rows and all team deductions."""
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        draft = con.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone()
        if not draft or draft['theme'] not in ('anon_draft', 'anon_budget_draft') or draft['status'] not in ('setup', 'active', 'paused', 'complete'):
            raise ValueError('Choose an Anonymous Draft or Anonymous Budget draft that is not cancelled.')
        state = json.loads(draft['state_json'])
        if state != expected_state:
            raise ValueError('The draft changed. Try again; no membership was changed.')
        old = con.execute('SELECT * FROM drafters WHERE draft_id=? AND user_id=?', (draft_id, user_id)).fetchone()
        matches = [i for i, t in enumerate(state.get('teams', [])) if old and old['id'] in t['member_ids']]
        if len(matches) != 1:
            raise ValueError('That GM is not currently assigned to a team in this draft.')
        index = matches[0]
        team = state['teams'][index]
        if len(team['member_ids']) < 2:
            raise ValueError('You cannot remove the last GM. Add or replace a GM instead.')
        team['member_ids'].remove(old['id'])
        keeper = con.execute('SELECT * FROM drafters WHERE id=?', (team['member_ids'][0],)).fetchone()
        keeper_state = json.loads(keeper['state_json'])
        old_state = json.loads(old['state_json'])
        keeper_state['former_user_ids'] = sorted(set(keeper_state.get('former_user_ids', [])) | set(old_state.get('former_user_ids', [])) | {user_id})
        con.execute('UPDATE drafters SET state_json=? WHERE id=?', (json.dumps(keeper_state), keeper['id']))
        con.execute('UPDATE drafters SET state_json=? WHERE id=?', (json.dumps({'membership_removed': True, 'removed_at': _now()}), old['id']))
        cleared = False
        for entry in team.get('open_picks', []):
            if entry.get('proposal'):
                cleared = True
                entry.update(proposal=None, pending_from=[], proposal_deadline=None)
                entry.pop('paused_proposal_seconds', None)
        state.setdefault('membership_changes', []).append(dict(actor_id=actor_id, team=index, old_user=user_id, new_user=None, action='remove', created_at=_now()))
        con.execute('UPDATE drafts SET state_json=? WHERE id=?', (json.dumps(state), draft_id))
        return dict(team_index=index, cleared_proposal=cleared)


def edit_anonymous_member(draft_id, expected_state, index, new_user, display_name, actor_id, replace_user=None):
    """Change membership atomically without moving a team's seat or picks."""
    with _conn() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT * FROM drafts WHERE id=?', (draft_id,)).fetchone()
        if not row or row['theme'] not in ('anon_draft', 'anon_budget_draft') or row['status'] not in ('setup', 'active', 'paused'):
            raise ValueError('Choose an Anonymous Draft or Anonymous Budget draft that has not finished.')
        state = json.loads(row['state_json'])
        if state != expected_state:
            raise ValueError('The draft changed. Try again; no membership was changed.')
        team = state['teams'][index]
        old = con.execute('SELECT * FROM drafters WHERE draft_id=? AND user_id=?', (draft_id, replace_user)).fetchone() if replace_user else None
        if replace_user and (not old or old['id'] not in team['member_ids']):
            raise ValueError('The GM being replaced is not on that team.')
        if new_user == replace_user:
            raise ValueError('Choose a different GM as the replacement.')
        existing = con.execute('SELECT * FROM drafters WHERE draft_id=? AND user_id=?', (draft_id, new_user)).fetchone()
        if existing and any(existing['id'] in t['member_ids'] for t in state['teams']):
            raise ValueError('That GM is already assigned to a team in this draft. No changes made.')
        if existing and con.execute('SELECT 1 FROM picks WHERE drafter_id=?', (existing['id'],)).fetchone():
            raise ValueError('That GM already has picks in this draft; their history cannot be merged automatically.')
        for member in con.execute('SELECT id,state_json FROM drafters WHERE draft_id=?', (draft_id,)):
            if new_user in json.loads(member['state_json']).get('former_user_ids', []) and (not old or member['id'] != old['id']):
                raise ValueError('That GM previously held a seat in this draft. Contact the owner to review the history before reassigning them.')
        if not replace_user and len(team['member_ids']) >= 3:
            raise ValueError('This team already has the maximum of 3 GMs.')
        if old:
            former = sorted((set(json.loads(old['state_json']).get('former_user_ids', [])) | {replace_user}) - {new_user})
            new_state = dict(team_index=index, former_user_ids=former)
            if existing:
                if con.execute('SELECT 1 FROM relay_messages WHERE from_drafter_id=?', (existing['id'],)).fetchone():
                    raise ValueError('That unassigned GM has existing draft history. Review it before merging their registration.')
                con.execute('DELETE FROM drafters WHERE id=?', (existing['id'],))
            con.execute('UPDATE drafters SET user_id=?,display_name=?,state_json=? WHERE id=?',
                        (new_user, display_name, json.dumps(new_state), old['id']))
            mid = old['id']
        else:
            if existing:
                mid = existing['id']
                con.execute('UPDATE drafters SET state_json=? WHERE id=?', (json.dumps({'team_index': index}), mid))
            else:
                mid = con.execute('INSERT INTO drafters (draft_id,user_id,display_name,state_json) VALUES (?,?,?,?)',
                                  (draft_id, new_user, display_name, json.dumps({'team_index': index}))).lastrowid
            source = team['member_ids'][0]
            con.execute("""INSERT INTO picks (draft_id,drafter_id,player,round_number,pick_number,auto_pick,created_at)
                         SELECT draft_id,?,player,round_number,pick_number,auto_pick,created_at FROM picks WHERE draft_id=? AND drafter_id=?""", (mid, draft_id, source))
            team['member_ids'].append(mid)
        cleared = False
        for entry in team.get('open_picks', []):
            if entry.get('proposal'):
                cleared = True
                entry.update(proposal=None, pending_from=[], proposal_deadline=None)
                entry.pop('paused_proposal_seconds', None)
        state.setdefault('membership_changes', []).append(dict(actor_id=actor_id, team=index, old_user=replace_user, new_user=new_user, created_at=_now()))
        con.execute('UPDATE drafts SET state_json=? WHERE id=?', (json.dumps(state), draft_id))
        return dict(member_id=mid, cleared_proposal=cleared)
