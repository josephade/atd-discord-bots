import json
import sqlite3
import time
from pathlib import Path


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS tracks (
                draft TEXT PRIMARY KEY, sheet TEXT NOT NULL, gid INTEGER NOT NULL,
                tiers INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS aliases (name TEXT PRIMARY KEY, user_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS gm_aliases (name TEXT PRIMARY KEY, user_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS deliveries (
                draft TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                next_try REAL NOT NULL DEFAULT 0, message_id INTEGER,
                PRIMARY KEY (draft, key));
            CREATE TABLE IF NOT EXISTS reveal_gms (
                draft TEXT NOT NULL, team TEXT NOT NULL, user_ids TEXT NOT NULL,
                PRIMARY KEY (draft, team));
            CREATE TABLE IF NOT EXISTS reveal_results (
                draft TEXT NOT NULL, team TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (draft, team));
            CREATE TABLE IF NOT EXISTS reveal_penalty_links (
                draft TEXT PRIMARY KEY, theme_draft_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS reveal_sources (
                draft TEXT PRIMARY KEY, original_sheet TEXT NOT NULL, original_gid INTEGER NOT NULL,
                final_sheet TEXT NOT NULL, final_gid INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS receipt_recipients (
                draft TEXT NOT NULL, user_id INTEGER NOT NULL, ballot_key TEXT NOT NULL,
                status TEXT NOT NULL, PRIMARY KEY(draft,user_id));
            CREATE TABLE IF NOT EXISTS reveal_deduction_notes (
                draft TEXT NOT NULL, team TEXT NOT NULL, wins INTEGER NOT NULL CHECK(wins>0),
                PRIMARY KEY(draft,team));
        ''')
        # Preserve prior deliveries across upgrades; uncertain sends must not spam.
        with self.db:
            for row in self.db.execute("SELECT draft,key,status,detail FROM deliveries WHERE status IN ('sent','sending','uncertain')").fetchall():
                if row['detail'].isdecimal():
                    self.db.execute('INSERT OR IGNORE INTO receipt_recipients VALUES (?,?,?,?)',
                                    (row['draft'],int(row['detail']),row['key'],row['status']))

    def has_receipt(self, draft, uid):
        return self.db.execute('SELECT 1 FROM receipt_recipients WHERE draft=? AND user_id=?',(draft,uid)).fetchone() is not None

    def note_receipt(self, draft, uid, key, status='sent'):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO receipt_recipients VALUES (?,?,?,?)',(draft,uid,key,status))

    def clear_receipt_attempt(self, draft, uid):
        with self.db:
            self.db.execute("DELETE FROM receipt_recipients WHERE draft=? AND user_id=? AND status='sending'",(draft,uid))

    def tracks(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM tracks WHERE active=1')]

    def penalty_link(self, draft):
        row = self.db.execute('SELECT theme_draft_id FROM reveal_penalty_links WHERE draft=?', (str(draft),)).fetchone()
        return row[0] if row else None

    def set_reveal_deduction_note(self, draft, team, wins):
        """Display-only annotation; never subtract from the sheet record."""
        from votes import normalize
        if not str(draft).isdigit() or not normalize(team) or type(wins) is not int or wins<=0:
            raise ValueError('Use a numeric draft, team name and positive whole-win deduction.')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO reveal_deduction_notes VALUES (?,?,?)',
                            (str(draft),normalize(team),wins))

    def reveal_deduction_note(self, draft, team):
        from votes import normalize
        row=self.db.execute('SELECT wins FROM reveal_deduction_notes WHERE draft=? AND team=?',
                            (str(draft),normalize(team))).fetchone()
        return f'Win deduction: **−{row[0]} wins**.' if row else None

    def reveal_sources(self, draft):
        row = self.db.execute('SELECT * FROM reveal_sources WHERE draft=?', (str(draft),)).fetchone()
        return dict(row) if row else None

    def set_reveal_sources(self, draft, original_sheet, original_gid, final_sheet, final_gid):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO reveal_sources VALUES (?,?,?,?,?)',
                            (str(draft), original_sheet, int(original_gid), final_sheet, int(final_gid)))

    def set_penalty_link(self, draft, theme_draft_id):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO reveal_penalty_links VALUES (?,?)',
                            (str(draft), int(theme_draft_id)))

    def reveal_mapping(self, draft, team):
        from votes import normalize
        row = self.db.execute('SELECT user_ids FROM reveal_gms WHERE draft=? AND team=?', (draft, normalize(team))).fetchone()
        return json.loads(row[0]) if row else []

    def gm_aliases(self):
        return self.aliases() | dict(self.db.execute('SELECT name,user_id FROM gm_aliases'))

    def set_gm_alias(self, name, user_id):
        from votes import normalize
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO gm_aliases VALUES (?,?)', (normalize(name), user_id))

    def set_reveal_mapping(self, draft, team, ids):
        from votes import normalize
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO reveal_gms VALUES (?,?,?)', (draft, normalize(team), json.dumps(ids)))
            row = self.db.execute('SELECT payload FROM reveal_results WHERE draft=? AND team=?', (draft, normalize(team))).fetchone()
            if row:
                payload = json.loads(row[0]); payload['gm_ids'] = ids
                self.db.execute('UPDATE reveal_results SET payload=? WHERE draft=? AND team=?', (json.dumps(payload), draft, normalize(team)))

    def save_reveal_results(self, draft, rows, sheet, gid, replace=False):
        from votes import normalize
        from penalties import carryover_details
        with self.db:
            if replace:
                self.db.execute('DELETE FROM reveal_results WHERE draft=?', (str(draft),))
            for row in rows:
                payload = dict(row, draft=str(draft), sheet=sheet, gid=gid, saved_at=time.time())
                for key in ('carryover_wins', 'carryover_raw_wins', 'carryover_to_draft'):
                    payload.pop(key, None)
                payload.update(carryover_details(row, draft))
                self.db.execute('INSERT OR REPLACE INTO reveal_results VALUES (?,?,?)', (str(draft), normalize(row['team']), json.dumps(payload)))

    def previous_reveal(self, draft, user_id):
        candidates = [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM reveal_results')]
        candidates = [r for r in candidates if r['draft'].isdigit() and int(r['draft']) < int(draft) and user_id in r.get('gm_ids', [])]
        if not candidates:
            return None
        latest = max(int(r['draft']) for r in candidates)
        matches = [r for r in candidates if int(r['draft']) == latest]
        return matches[0] if len(matches) == 1 else None

    def register(self, draft, sheet, gid, tiers, ballots, active=True):
        with self.db:
            self.db.execute('INSERT INTO tracks VALUES (?,?,?,?,?)', (draft, sheet, gid, tiers, int(active)))
            for ballot in ballots:
                self._insert(draft, ballot, 'historical')

    def _insert(self, draft, ballot, status):
        from dataclasses import asdict
        self.db.execute('INSERT OR IGNORE INTO deliveries(draft,key,payload,status) VALUES(?,?,?,?)',
                        (draft, ballot.key, json.dumps(asdict(ballot)), status))

    def ingest(self, draft, ballots):
        with self.db:
            for ballot in ballots:
                self._insert(draft, ballot, 'invalid' if ballot.error else 'pending')

    def ready(self, draft):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM deliveries WHERE draft=? AND status IN ('pending','retry','unmatched') AND next_try<=?",
            (draft, time.time()))]

    def set_status(self, draft, key, status, detail='', delay=0, message_id=None):
        with self.db:
            self.db.execute('UPDATE deliveries SET status=?,detail=?,next_try=?,message_id=? WHERE draft=? AND key=?',
                            (status, detail, time.time()+delay, message_id, draft, key))

    def aliases(self):
        return dict(self.db.execute('SELECT name,user_id FROM aliases').fetchall())

    def alias(self, name, uid):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO aliases VALUES (?,?)', (name, uid))
            self.db.execute("UPDATE deliveries SET next_try=0 WHERE status='unmatched'")

    def counts(self):
        return list(self.db.execute('SELECT draft,status,COUNT(*) AS n FROM deliveries GROUP BY draft,status'))

    def retry(self, draft):
        with self.db:
            self.db.execute("UPDATE deliveries SET status='pending',next_try=0 WHERE draft=? AND status IN ('blocked','retry','unmatched')", (draft,))

    def latest(self, draft, uid):
        return self.db.execute("SELECT * FROM deliveries WHERE draft=? AND status='sent' AND detail=? ORDER BY rowid DESC LIMIT 1", (draft, str(uid))).fetchone()

    def receipt_candidates(self, draft):
        return self.db.execute("SELECT * FROM deliveries WHERE draft=? ORDER BY rowid DESC", (draft,)).fetchall()

    def tier_count(self, draft):
        row = self.db.execute('SELECT tiers FROM tracks WHERE draft=?', (draft,)).fetchone()
        return row['tiers'] if row else 10
