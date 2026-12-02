import discord
from discord.ext import commands
import gspread
from oauth2client.service_account import ServiceAccountCredentials
import re
import asyncio
import time
import json
import os
import io
import threading
from functools import wraps
from datetime import datetime
import requests
import requests.exceptions
import fitz  # PyMuPDF — rasterizes the sheet's own PDF export for !matchup
from PIL import Image, ImageChops
from config import DISCORD_TOKEN, DISCORD_CHANNEL_ID, SPREADSHEET_ID, SERVICE_ACCOUNT_FILE, WORKSHEET_NAME, PRICE_REQUIRED, DRAFT_LIST_BOT_ID, TEAM_BUDGET, TIMER_BOT_ID, FLUX_BOT_ID, TRUSTED_BOT_IDS
from config import PRICE_REQUIRED_CHANNEL_IDS
from player_positions import PLAYER_POSITIONS
from draft_history import load_history, player_key
import budget_rules
import owner_store
from roster_prices import read_prices
from emoji_map import EMOJI_TEAM_MAP, UNICODE_EMOJI_MAP

# Shared reference spreadsheet (same one ATD Draft List Bot and ATD Win Bot
# read) — its "ADP" tab colors a player's name cell near-black once ATD
# Sheet Bot has recognized them as drafted. Used as a second "already taken"
# source for !available, alongside this channel's own team sheet — catches
# a pick the team-sheet scan might miss (wrong column, name typo, etc.),
# same dual-source pattern Draft List Bot already relies on for its own
# auto-pick availability check.
_ADP_SPREADSHEET_ID = "1mMhFPnoye0hAObNyntMLv4IGBS5_6ZVGVCNpQDHndJ4"
_ADP_TAB_NAME        = "ADP"


def _friendly_sheet_error(exc: Exception) -> str:
    """Log the full exception server-side and return a short, safe message for Discord."""
    print(f"[SheetError] {exc}")
    if isinstance(exc, discord.errors.HTTPException):
        return "❌ Discord's API is temporarily unavailable. Please try again in a moment."
    text = str(exc)
    if "<html" in text.lower() or "500" in text or "502" in text or "503" in text:
        return "❌ Sheet error: Google Sheets is temporarily unavailable. Please try again in a moment."
    return f"❌ Sheet error: {text.splitlines()[0][:200]}"


# ── Persistent storage
_CONFIG_FILE  = "/data/sheet_config.json"
_UNDO_FILE    = "/data/undo_stack.json"
_AUDIT_FILE   = "/data/audit.json"
_OWNERS_FILE  = "/data/team_owners.json"


def _load_config() -> dict:
    try:
        with open(_CONFIG_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_config(cfg: dict):
    os.makedirs(os.path.dirname(_CONFIG_FILE), exist_ok=True)
    with open(_CONFIG_FILE, "w") as f:
        json.dump(cfg, f)


def _load_undo() -> dict:
    try:
        with open(_UNDO_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _persist_undo(channel_id: int, stack: list):
    data = _load_undo()
    data[str(channel_id)] = stack
    os.makedirs(os.path.dirname(_UNDO_FILE), exist_ok=True)
    with open(_UNDO_FILE, "w") as f:
        json.dump(data, f)


def _load_audit() -> list:
    try:
        with open(_AUDIT_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _log_audit(entry: dict):
    log = _load_audit()
    log.append(entry)
    os.makedirs(os.path.dirname(_AUDIT_FILE), exist_ok=True)
    with open(_AUDIT_FILE, "w") as f:
        json.dump(log, f)


def _load_owners() -> dict:
    """Load team ownership: {user_id_str: team_name}"""
    try:
        with open(_OWNERS_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_owners(owners: dict):
    os.makedirs(os.path.dirname(_OWNERS_FILE), exist_ok=True)
    with open(_OWNERS_FILE, "w") as f:
        json.dump(owners, f)


_owner_data = owner_store.normalize(_load_owners())


def _owners_for_channel(channel_id):
    return owner_store.for_draft(_owner_data, _channel_sheet_map.get(channel_id))


_config = _load_config()

# channel_sheet_map: {channel_id (int): {"tab": str, "sheet_id": str}}
def _migrate_entry(v):
    """Migrate old string-value entries to the new dict format."""
    if isinstance(v, str):
        return {"tab": v, "sheet_id": SPREADSHEET_ID}
    return v

_channel_sheet_map: dict[int, dict] = {
    int(k): _migrate_entry(v) for k, v in _config.get("channel_sheet_map", {}).items()
}
# Backward compat: seed from legacy single-sheet config
if not _channel_sheet_map and DISCORD_CHANNEL_ID:
    _channel_sheet_map[DISCORD_CHANNEL_ID] = {
        "tab": _config.get("worksheet_name") or WORKSHEET_NAME,
        "sheet_id": SPREADSHEET_ID,
    }

# Per-channel SheetManager instances (lazy-initialised on first use)
_channel_managers: dict[int, "SheetManager"] = {}


def _persist_channel_map():
    cfg = _load_config()
    cfg["channel_sheet_map"] = {str(k): v for k, v in _channel_sheet_map.items()}
    _save_config(cfg)


def _set_channel_sheet(channel_id: int, tab: str, spreadsheet_id: str = None):
    _channel_sheet_map[channel_id] = {
        "tab": tab,
        "linked_at": datetime.utcnow().isoformat(),
        "sheet_id": spreadsheet_id or SPREADSHEET_ID,
    }
    _channel_managers.pop(channel_id, None)
    _persist_channel_map()


def _remove_channel_sheet(channel_id: int):
    _channel_sheet_map.pop(channel_id, None)
    _channel_managers.pop(channel_id, None)
    _persist_channel_map()


# The "active draft" — a single tab/sheet pointer that general/utility
# channels (not themselves a specific draft's home channel) can follow, so
# switching drafts doesn't require re-running !setsheet in every one of
# them individually. Real per-draft channels keep managing their own
# _channel_sheet_map entry directly and are unaffected by this.
_active_draft: dict | None = _config.get("active_draft")
_active_draft_channels: set[int] = {int(c) for c in _config.get("active_draft_channels", [])}


def _persist_active_draft():
    cfg = _load_config()
    cfg["active_draft"] = _active_draft
    cfg["active_draft_channels"] = list(_active_draft_channels)
    _save_config(cfg)


# Per-team dollar budget shown on !roster, applies across every channel this
# bot manages. Overridable at runtime via !setbudget; falls back to the
# TEAM_BUDGET config default until set.
_budget_override: int | None = _config.get("budget")

# Per-channel budget base (e.g. a draft with its own rules, like Rising
# Budget Flux) — overrides the global default above for that channel only.
# Set via !setchannelbudget, run in the channel it should apply to.
_channel_budgets: dict[int, int] = {int(k): v for k, v in _config.get("channel_budgets", {}).items()}

# Rising Budget Flux: base budget increases by this much each time ATD Flux
# Bot's !flux command finishes a round, tracked per channel since only
# specific drafts run this rule.
RISING_BUDGET_BUMP = 6
_channel_budget_bumps: dict[int, int] = {int(k): v for k, v in _config.get("channel_budget_bumps", {}).items()}
# Legacy per-channel bumps are retained only for explicit cleanup. They must
# never carry into a new draft when a channel is reused.
_rising_budget_rules: dict = _config.get('rising_budget_rules', {})

# Channels where !roster shouldn't show a Budget field at all — e.g. a plain
# snake draft with no pricing. Set via !setnobudget; !setbudget/!setchannelbudget
# clear it again since setting a real budget number means you want it shown.
_no_budget_channels: set[int] = {int(c) for c in _config.get("no_budget_channels", [])}


def _persist_no_budget_channels():
    cfg = _load_config()
    cfg["no_budget_channels"] = list(_no_budget_channels)
    _save_config(cfg)


def _channel_has_budget(channel_id: int) -> bool:
    return channel_id not in _no_budget_channels


# Channels that are sheet-mapped (so !roster/!matchup/etc. work there) but
# aren't where picks actually get made — budget-mirror siblings, general/
# matchup-lookup channels, team-emoji reference posts, and the like. Being
# mapped to a draft only means "this channel's commands read that tab"; it
# doesn't mean every message here should be parsed as an attempted pick the
# way it is in the real picks channel (e.g. #atd-selections). Persisted
# (like _channel_sheet_map) so a commissioner can silence/unsilence a
# channel at runtime with !silencepicks / !unsilencepicks instead of this
# needing a code change + redeploy every time it comes up.
_SILENT_PICK_ERROR_CHANNELS: set[int] = {
    int(c) for c in _config.get(
        "silent_pick_error_channels",
        [934052158532378634, 1471629828208988314, 934054851485270016],
    )
}


def _persist_silent_channels():
    cfg = _load_config()
    cfg["silent_pick_error_channels"] = sorted(_SILENT_PICK_ERROR_CHANNELS)
    _save_config(cfg)


def _get_budget(channel_id: int = None) -> int:
    base = _budget_override if _budget_override is not None else TEAM_BUDGET
    if channel_id is not None:
        base = _channel_budgets.get(channel_id, base)
        base += budget_rules.budget_bump(_rising_budget_rules, _channel_sheet_map.get(channel_id))
    return base


def _set_budget(amount: int):
    global _budget_override
    _budget_override = amount
    cfg = _load_config()
    cfg["budget"] = amount
    _save_config(cfg)


def _set_channel_budget(channel_id: int, amount: int):
    _channel_budgets[channel_id] = amount
    _no_budget_channels.discard(channel_id)  # setting a real number means budget is back on
    cfg = _load_config()
    channel_budgets = cfg.setdefault("channel_budgets", {})
    channel_budgets[str(channel_id)] = amount
    cfg["no_budget_channels"] = list(_no_budget_channels)
    _save_config(cfg)


def _persist_rising_budget_rules():
    cfg = _load_config()
    cfg['rising_budget_rules'] = _rising_budget_rules
    _save_config(cfg)


async def _handle_flux_budget_update(message):
    if not FLUX_BOT_ID or message.author.id != FLUX_BOT_ID or not message.author.bot:
        return
    text = message.content.replace('*', '').strip()
    if not re.fullmatch(r'✅\s*Round\s+\d+\s+Flux is done', text, re.I):
        return
    entry = _channel_sheet_map.get(message.channel.id)
    if budget_rules.apply_flux(_rising_budget_rules, entry, message.id, RISING_BUDGET_BUMP) is None:
        return
    _persist_rising_budget_rules()
    count = sum(budget_rules.draft_key(e) == budget_rules.draft_key(entry) for e in _channel_sheet_map.values())
    await message.channel.send(
        f'💰 **Rising Budget Flux** — per-team budget bumped by **${RISING_BUDGET_BUMP}**, '
        f'now **${_get_budget(message.channel.id)}** '
        f'(applied across {count} channel{"s" if count != 1 else ""} on this sheet).')


def _get_manager(channel_id: int) -> "SheetManager | None":
    """Return the SheetManager for a channel, creating it lazily if needed."""
    if channel_id not in _channel_sheet_map:
        return None
    if channel_id not in _channel_managers:
        entry = _channel_sheet_map[channel_id]
        try:
            ws = connect_sheets(entry["tab"], entry["sheet_id"])
            _channel_managers[channel_id] = SheetManager(ws, entry["sheet_id"], channel_id)
        except Exception as e:
            print(f"[Setup] ❌ Cannot connect to '{entry['tab']}' for channel {channel_id}: {e}")
            return None
    return _channel_managers.get(channel_id)


async def _get_manager_async(channel_id: int) -> "SheetManager | None":
    """Async wrapper — runs the blocking _get_manager in a thread pool."""
    if channel_id not in _channel_sheet_map:
        return None
    if channel_id in _channel_managers:
        return _channel_managers[channel_id]
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, _get_manager, channel_id)


def _extract_spreadsheet_id(args: str) -> tuple:
    """
    Parse an optional spreadsheet ID or Google Sheets URL from the start of args.
    Returns (spreadsheet_id_or_None, remaining_tab_name).
    """
    url_match = re.search(r'/spreadsheets/d/([a-zA-Z0-9_-]{20,})', args)
    if url_match:
        sid = url_match.group(1)
        remaining = re.sub(r'https?://\S+', '', args).strip()
        return sid, remaining
    # Bare ID: first token is 30+ alphanumeric chars (won't match any tab name)
    first, _, rest = args.partition(' ')
    if re.fullmatch(r'[a-zA-Z0-9_-]{30,}', first):
        return first, rest.strip()
    return None, args


# =============================================================================
# GOOGLE SHEETS
# =============================================================================

def connect_sheets(sheet_name: str, spreadsheet_id: str = None):
    scope = [
        'https://spreadsheets.google.com/feeds',
        'https://www.googleapis.com/auth/spreadsheets',
        'https://www.googleapis.com/auth/drive',
    ]
    sid = spreadsheet_id or SPREADSHEET_ID
    creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_FILE, scope)
    client = gspread.authorize(creds)
    client.session.timeout = 15
    ws = client.open_by_key(sid).worksheet(sheet_name)
    print(f"✅ Connected to worksheet: '{sheet_name}' (spreadsheet: {sid})")
    return ws


def _list_worksheet_titles(spreadsheet_id: str = None) -> list[str]:
    """All tab names in the spreadsheet — used to resolve 'ATD <num>' shorthand
    without requiring the tab to already be mapped to some channel."""
    scope = [
        'https://spreadsheets.google.com/feeds',
        'https://www.googleapis.com/auth/spreadsheets',
        'https://www.googleapis.com/auth/drive',
    ]
    sid = spreadsheet_id or SPREADSHEET_ID
    creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_FILE, scope)
    client = gspread.authorize(creds)
    return [ws.title for ws in client.open_by_key(sid).worksheets()]


# =============================================================================
# POSITION → ROW OFFSETS
# Row offsets relative to the team header row.
# e.g. if "Milwaukee Bucks" is in row 5, PG starter is row 6, PG bench is row 11.
#
# Layout:
#   +0  Team Name  (header — user fills this in)
#   +1  Starting PG
#   +2  Starting SG
#   +3  Starting SF
#   +4  Starting PF
#   +5  Starting C
#   +6  Bench PG
#   +7  Bench SG
#   +8  Bench SF
#   +9  Bench PF
#   +10 Bench C
# =============================================================================

POSITION_OFFSETS = {
    'PG': (1, 6),
    'SG': (2, 7),
    'SF': (3, 8),
    'PF': (4, 9),
    'C':  (5, 10),
}


# =============================================================================
# SHEET MANAGER
# =============================================================================

_sheet_write_locks = {}
_sheet_write_locks_guard = threading.Lock()


def _serialized_sheet_write(method):
    """Keep each tab's read/check/write together, including across channels."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._write_lock:
            return method(self, *args, **kwargs)
    return wrapped


class SheetManager:
    def __init__(self, ws, spreadsheet_id: str = None, channel_id: int = None):
        self.ws = ws
        self._spreadsheet_id = spreadsheet_id or SPREADSHEET_ID
        self._channel_id = channel_id
        key = budget_rules.draft_key({'sheet_id': self._spreadsheet_id, 'tab': ws.title})
        self._conferences = _load_config().get('conference_groups', {}).get(key, {})
        with _sheet_write_locks_guard:
            self._write_lock = _sheet_write_locks.setdefault(
                (self._spreadsheet_id, ws.id), threading.RLock()
            )
        undo_data = _load_undo()
        self._undo_stack = undo_data.get(str(channel_id), []) if channel_id else []

    def _call(self, method_name, *args, retries=4, **kwargs):
        """
        Call a gspread worksheet method by name, retrying up to `retries` times
        on transient errors. Reconnects the worksheet between attempts.
        """
        for attempt in range(1, retries + 1):
            try:
                return getattr(self.ws, method_name)(*args, **kwargs)
            except Exception as e:
                if attempt == retries:
                    raise
                delay = 2 ** attempt  # 2s, 4s, 8s…
                print(f"[Sheets] Error (attempt {attempt}/{retries}): {type(e).__name__}: {e} — reconnecting in {delay}s…")
                time.sleep(delay)
                try:
                    self.ws = connect_sheets(self.ws.title, self._spreadsheet_id)
                except Exception:
                    pass

    def _find_team_cell(self, team_name, data=None):
        """
        Scan every cell in the sheet for the team name.
        Returns (row, col) as 1-indexed integers, or (None, None).
        Supports any grid layout — teams can be anywhere.
        If data is provided, uses it instead of fetching from the API.
        """
        if data is None:
            print(f"[Sheet] Fetching sheet data to locate '{team_name}'…")
            data = self._call('get_all_values')
        name_lower = team_name.lower().strip()

        # Exact match first
        for row_idx, row in enumerate(data):
            for col_idx, cell in enumerate(row):
                if cell.strip().lower() == name_lower:
                    print(f"[Sheet] Team '{team_name}' found at row={row_idx+1} col={col_idx+1} (exact)")
                    return row_idx + 1, col_idx + 1

        # Partial match fallback
        for row_idx, row in enumerate(data):
            for col_idx, cell in enumerate(row):
                if name_lower in cell.strip().lower():
                    print(f"[Sheet] Team '{team_name}' found at row={row_idx+1} col={col_idx+1} (partial match on '{cell.strip()}')")
                    return row_idx + 1, col_idx + 1

        print(f"[Sheet] ❌ Team '{team_name}' not found in sheet")
        return None, None

    def _tab_has_price_column(self, all_data) -> bool:
        """Whether THIS TAB reserves a 3rd (price) column per team, or whether
        teams are packed Name+Year only with the next team's block starting
        immediately after — no-budget/plain-snake tabs (e.g. "ATD 109 -
        Standard") only have Name+Year per team, so column+2 there is really
        the START OF THE NEXT TEAM'S BLOCK, not a price cell. Reading or
        writing it as price would silently corrupt (or misreport) the next
        team's player.

        A price column's header can be blank, "Price", or even a dollar
        figure like "$100" (some budget tabs label it with the cap) — so
        peeking at that one cell isn't reliable. Instead this checks, for
        every team header found in the tab, whether the cell *two* columns
        over is itself immediately followed by "Year": every team block
        starts Name→Year, so if col+3 says "Year", col+2 must be the next
        team's name — meaning no price column. Decided once per tab (not
        per team) and cached, since a tab is consistently one layout or the
        other; a team with nothing after it (last in its row) can't settle
        the question either way and is skipped. Explicit price headers take
        priority; the result is recalculated because demo layouts can change.
        """
        known_teams_lower = {v.strip().lower() for v in EMOJI_TEAM_MAP.values()}
        votes = []
        for row in all_data:
            for col_idx, cell in enumerate(row):
                if cell.strip().lower() not in known_teams_lower:
                    continue
                peek = row[col_idx + 2].strip() if (col_idx + 2) < len(row) else ""
                after_peek = row[col_idx + 3].strip() if (col_idx + 3) < len(row) else ""
                year = row[col_idx + 1].strip().lower() if col_idx + 1 < len(row) else ''
                if year == 'year' and (peek.lower() in ('price', 'cost', 'salary') or re.fullmatch(r'\$\s*[\d,.]+', peek)):
                    return True
                if not peek and not after_peek:
                    continue  # last team in its row — nothing to compare against
                votes.append(after_peek.lower() != "year")

        result = (sum(votes) > len(votes) / 2) if votes else True
        return result

    def _conference_teams(self, team_name=None):
        """Return this pick's conference teams, or the channel's conference for queries."""
        for conference in self._conferences.values():
            teams = {name.strip().lower() for name in conference['teams']}
            if team_name is not None:
                if team_name.strip().lower() in teams:
                    return teams
            elif str(self._channel_id) == str(conference.get('channel_id')):
                return teams
        return None

    def _team_above(self, row_idx, col_idx, all_data):
        known = {v.lower(): v for v in EMOJI_TEAM_MAP.values()}
        for row in reversed(all_data[:row_idx]):
            candidate = row[col_idx].strip().lower() if col_idx < len(row) else ''
            if candidate in known:
                return known[candidate]
        return None

    def _find_existing_player(self, player_name, all_data, team_name=None):
        """
        Scan all_data for an existing entry matching player_name.
        Returns the team name string if found, or None.

        Strategy: find the cell, then walk upward in the same column until we
        hit a cell whose value matches a known team name from EMOJI_TEAM_MAP.
        """
        name_lower = player_key(player_name)
        conference = self._conference_teams(team_name)

        for row_idx, row in enumerate(all_data):
            for col_idx, cell in enumerate(row):
                if name_lower and player_key(cell) == name_lower:
                    existing_team = self._team_above(row_idx, col_idx, all_data)
                    if conference is not None:
                        if existing_team and existing_team.lower() in conference:
                            return existing_team
                        continue
                    if existing_team:
                        return existing_team
                    return "another team"  # found player but couldn't identify team

        return None

    def _get_positions(self, player_name, override=None):
        """
        Return an ordered list of positions for a player (e.g. ['PF', 'SF']).
        override (single position string) takes full precedence if provided.
        """
        if override:
            pos = override.upper().strip()
            if pos in POSITION_OFFSETS:
                return [pos]
            return []

        name_lower = player_name.lower().strip()
        pos_str = None

        # Exact match
        for stored, p in PLAYER_POSITIONS.items():
            if stored.lower() == name_lower:
                pos_str = p
                break

        # Partial match fallback
        if pos_str is None:
            for stored, p in PLAYER_POSITIONS.items():
                if name_lower in stored.lower() or stored.lower() in name_lower:
                    pos_str = p
                    break

        if pos_str is None:
            return []

        # Return all positions in order, filtering to valid ones only
        return [p.strip().upper() for p in pos_str.split('/') if p.strip().upper() in POSITION_OFFSETS]

    @_serialized_sheet_write
    def add_player(self, team_name, player_name, year=None, price=None, position_override=None, bench_only=False):
        """
        Find the team in the sheet, determine the correct row for the player's
        position, and write the player data.

        Column layout for each team section (starting at the team's column):
          col+0: Player Name  (team name is in row 0 of this section)
          col+1: Year
          col+2: Price

        Position fallback: tries each of the player's positions in order
        (e.g. PF → SF) until an open slot is found.
        bench_only=True skips all starter slots and only tries bench rows.
        """
        if player_name.casefold() == 'og anunoby':
            player_name = 'OG Anunoby'
        elif player_name.casefold() == 'pj brown':
            player_name = 'PJ Brown'
        player_name = re.sub(r"(?i)\bamar(['’])e\b", r"Amar\1e", player_name)
        print(f"\n{'─'*50}")
        print(f"[Pick] {player_name} → {team_name} | year={year} price={price} pos_override={position_override} bench_only={bench_only}")

        # 1. Fetch sheet data once for team lookup, duplicate check, and slot scan
        all_data = self._call('get_all_values')

        team_row, team_col = self._find_team_cell(team_name, data=all_data)
        if not team_row:
            print(f"[Pick] ❌ Team not found — aborting")
            return False, (
                f"Team **{team_name}** was not found in the sheet.\n"
                f"Make sure the name in `emoji_map.py` matches exactly what's in the sheet."
            )

        # 2. Reject duplicates before selecting a slot or writing any cells.
        # Seasons do not change player identity: each player belongs to one team.
        existing_team = self._find_existing_player(player_name, all_data, team_name)
        if existing_team:
            print(f"[Pick] ❌ Duplicate — '{player_name}' already on '{existing_team}'")
            return False, (
                f"**{player_name}** is already on **{existing_team}**. "
                f"Pick someone else; nothing was written to the sheet."
            )

        # 3. Get all positions for the player (in priority order)
        positions = self._get_positions(player_name, position_override)
        print(f"[Pick] Positions to try: {positions}")
        if not positions:
            print(f"[Pick] ❌ No position found for '{player_name}'")
            return False, (
                f"Position unknown for **{player_name}**.\n"
                f"Add their position at the end of your message (e.g. `PG`, `SG`, `SF`, `PF`, `C`), "
                f"or add them to `player_positions.py`."
            )

        # 4. Try slots in this order: all starters first, then all bench.
        #    e.g. for PF/SF: PF Starter → SF Starter → PF Bench → SF Bench
        target_row = None
        slot_label = None
        used_position = None
        col_idx = team_col - 1  # 0-indexed

        start_slot = 1 if bench_only else 0
        print(f"[Pick] Scanning slots (team header at row={team_row} col={team_col})… bench_only={bench_only}")
        for slot_idx in range(start_slot, 2):  # 0 = starter, 1 = bench
            slot_name = "Starter" if slot_idx == 0 else "Bench"
            for position in positions:
                offset = POSITION_OFFSETS[position][slot_idx]
                r = (team_row - 1) + offset  # 0-indexed

                if r >= len(all_data):
                    print(f"[Pick]   {slot_name} {position} (row {team_row + offset}) → empty (row beyond data)")
                    target_row = team_row + offset
                    slot_label = slot_name
                    used_position = position
                    break

                row_data = all_data[r]
                current = row_data[col_idx] if col_idx < len(row_data) else ""

                if not current.strip():
                    print(f"[Pick]   {slot_name} {position} (row {team_row + offset}) → empty ✅")
                    target_row = team_row + offset
                    slot_label = slot_name
                    used_position = position
                    break
                else:
                    print(f"[Pick]   {slot_name} {position} (row {team_row + offset}) → taken by '{current.strip()}'")

            if target_row is not None:
                break

        if target_row is None:
            tried = " / ".join(positions)
            print(f"[Pick] ❌ All slots full for {tried}")
            return False, (
                f"No open slots found for **{player_name}** ({tried}) on **{team_name}**.\n"
                f"All matching position slots are filled."
            )

        # 5. Write to sheet (batch to minimise API calls)
        name_col  = team_col
        year_col  = team_col + 1
        has_price_col = self._tab_has_price_column(all_data)
        price_col = team_col + 2 if has_price_col else None

        updates = [
            {
                'range': gspread.utils.rowcol_to_a1(target_row, name_col),
                'values': [[player_name]],
            }
        ]
        if year:
            updates.append({
                'range': gspread.utils.rowcol_to_a1(target_row, year_col),
                'values': [[year]],
            })
        if price and price_col:
            # Strip "$" and write as a number so SUM formulas work in Sheets
            try:
                price_num = float(re.sub(r'[^\d.-]', '', price))
                if price_num.is_integer():
                    price_num = int(price_num)
            except (ValueError, TypeError):
                price_num = price
            updates.append({
                'range': gspread.utils.rowcol_to_a1(target_row, price_col),
                'values': [[price_num]],
            })
        elif price and not price_col:
            print(f"[Pick] ⚠️ Price '{price}' given for {player_name} but this tab has no price "
                  f"column (team block is Name+Year only) — price not written, avoided corrupting "
                  f"the next team's block.")

        print(f"[Pick] Writing to sheet: row={target_row} col={team_col} → '{player_name}' | year={year} price={price}")
        self._call('batch_update', updates)
        print(f"[Pick] ✅ Done — {player_name} ({used_position} {slot_label}) → {team_name} row {target_row}")

        # Record for undo
        self._undo_stack.append({
            'player':   player_name,
            'team':     team_name,
            'row':      target_row,
            'name_col': name_col,
            'year_col': year_col if year else None,
            'price_col': price_col if price else None,
            'slot':     f"{used_position} — {slot_label}",
        })
        if self._channel_id:
            _persist_undo(self._channel_id, self._undo_stack)

        return True, (
            f"**{player_name}** ({used_position} — {slot_label}) added to "
            f"**{team_name}** (row {target_row})"
        )

    def _find_player_cell(self, player_name, all_data):
        """Scan all_data for player_name (exact then partial), return (row, col)
        1-indexed, or (None, None). col is the player-name column."""
        name_lower = player_name.lower().strip()
        conference = self._conference_teams()
        for row_idx, row in enumerate(all_data):
            for col_idx, cell in enumerate(row):
                if conference is not None and (self._team_above(row_idx, col_idx, all_data) or '').lower() not in conference:
                    continue
                if cell.strip().lower() == name_lower:
                    return row_idx + 1, col_idx + 1
        for row_idx, row in enumerate(all_data):
            for col_idx, cell in enumerate(row):
                if conference is not None and (self._team_above(row_idx, col_idx, all_data) or '').lower() not in conference:
                    continue
                if name_lower in cell.strip().lower():
                    return row_idx + 1, col_idx + 1
        return None, None

    @_serialized_sheet_write
    def remove_player(self, player_name):
        """SBL block: clear a player's name/year/price cells wherever they currently sit."""
        all_data = self._call('get_all_values')
        row, col = self._find_player_cell(player_name, all_data)
        if not row:
            return False, f"**{player_name}** was not found on any roster."

        updates = [
            {'range': gspread.utils.rowcol_to_a1(row, col), 'values': [['']]},
            {'range': gspread.utils.rowcol_to_a1(row, col + 1), 'values': [['']]},
        ]
        # Only clear col+2 if this tab actually has a price column — on a
        # no-price tab (teams packed Name+Year only) it's the NEXT team's name
        # cell, and clearing it would silently wipe that team's player instead.
        if self._tab_has_price_column(all_data):
            updates.append({'range': gspread.utils.rowcol_to_a1(row, col + 2), 'values': [['']]})
        self._call('batch_update', updates)
        print(f"[SBL] Removed {player_name} (row {row})")
        return True, None

    @_serialized_sheet_write
    def steal_player(self, player_name, new_team_name):
        """SBL steal: move a player's row to an open slot on new_team_name, keeping year/price."""
        all_data = self._call('get_all_values')
        row, col = self._find_player_cell(player_name, all_data)
        if not row:
            return False, f"**{player_name}** was not found on any roster."

        row_data  = all_data[row - 1]
        col_idx   = col - 1  # 0-indexed name column
        year_cell  = row_data[col_idx + 1] if (col_idx + 1) < len(row_data) else ""

        has_price_col = self._tab_has_price_column(all_data)
        price_cell = (row_data[col_idx + 2] if (col_idx + 2) < len(row_data) else "") if has_price_col else ""

        updates = [
            {'range': gspread.utils.rowcol_to_a1(row, col), 'values': [['']]},
            {'range': gspread.utils.rowcol_to_a1(row, col + 1), 'values': [['']]},
        ]
        if has_price_col:
            updates.append({'range': gspread.utils.rowcol_to_a1(row, col + 2), 'values': [['']]})
        self._call('batch_update', updates)
        print(f"[SBL] Stole {player_name} — clearing old slot (row {row}) before re-adding to {new_team_name}")

        return self.add_player(
            new_team_name, player_name,
            year=year_cell.strip() or None,
            price=price_cell.strip() or None,
        )

    def get_roster(self, team_name):
        """
        Read the 10 roster slots (5 starters + 5 bench) for a team.
        Returns (team_name, roster_list) or (None, error_str).
        """
        all_data = self._call('get_all_values')
        team_row, team_col = self._find_team_cell(team_name, data=all_data)
        if not team_row:
            return None, f"Team **{team_name}** was not found in the sheet."
        col_idx = team_col - 1  # 0-indexed
        has_price_col = self._tab_has_price_column(all_data)

        SLOTS = [
            ("PG", "Starter", 1),
            ("SG", "Starter", 2),
            ("SF", "Starter", 3),
            ("PF", "Starter", 4),
            ("C",  "Starter", 5),
            ("PG", "Bench",   6),
            ("SG", "Bench",   7),
            ("SF", "Bench",   8),
            ("PF", "Bench",   9),
            ("C",  "Bench",  10),
        ]

        roster = []
        for pos, slot_type, offset in SLOTS:
            r = (team_row - 1) + offset  # 0-indexed row
            player = year = price = ""
            if r < len(all_data):
                row_data = all_data[r]
                player = row_data[col_idx].strip() if col_idx < len(row_data) else ""
                year = row_data[col_idx + 1].strip() if (col_idx + 1) < len(row_data) else ""
                if has_price_col:
                    price = row_data[col_idx + 2].strip() if (col_idx + 2) < len(row_data) else ""
            roster.append({
                "position": pos,
                "slot": slot_type,
                "player": player,
                "year": year,
                "price": price,
            })

        return team_name, roster

    def find_team_position(self, team_name):
        """Public wrapper around _find_team_cell for callers (like !matchup)
        that need the team's (row, col) without re-reading the whole roster."""
        return self._find_team_cell(team_name)

    def _hidden_columns(self) -> set:
        """1-indexed column numbers hidden by the user on this tab. Many tabs
        hide the price column between teams — Google's PDF export doesn't
        just skip a hidden column when it's part of the requested range, it
        substitutes the next *visible* column to fill the gap, silently
        pulling in the neighboring team's block. So any hidden column must
        never be included in an export range.

        Fetched fresh on every call, deliberately not cached: a SheetManager
        instance is long-lived (reused across many commands via
        _channel_managers), and a commissioner hiding/unhiding a column
        after the first fetch would otherwise leave this permanently stale —
        exactly what caused a since-hidden column to get included in a
        !teamshot/!matchup range and bleed the neighboring team's block into
        the export. !teamshot/!matchup aren't high-frequency commands, so
        the extra metadata call each time is cheap insurance."""
        try:
            meta = self.ws.spreadsheet.fetch_sheet_metadata(
                params={'fields': 'sheets(properties(sheetId),data(columnMetadata))'})
        except Exception as e:
            print(f"[matchup] Could not fetch column metadata: {e}")
            return set()
        hidden = set()
        for s in meta.get('sheets', []):
            if s['properties']['sheetId'] != self.ws.id:
                continue
            for i, col in enumerate(s.get('data', [{}])[0].get('columnMetadata', []), start=1):
                if col.get('hiddenByUser'):
                    hidden.add(i)
        return hidden

    def get_matchup_range(self, team_row: int, col_idx_1based: int):
        """Return (spreadsheet_id, gid, a1_range) covering a team's header row
        + 10 roster rows across its name/year (+price, if used) columns —
        used by !matchup to export a real image of exactly this block of the
        sheet.

        Different tabs lay teams out differently: some have a blank spacer
        column between teams, some have a price column, some have neither and
        butt team blocks directly against each other. So the end column is
        computed several ways at once:
          1. Stop *before* any column whose header cell is itself a known
             team name — otherwise we'd swallow the next team's block whole
             (happens on tabs with zero gap between teams).
          2. Never include a column that's entirely blank — Sheets' PDF
             export doesn't clip cleanly there, it bleeds into whatever comes
             after it instead of stopping (happens on tabs with a blank
             spacer column between teams).
          3. Never include a column hidden by the user (e.g. a hidden price
             column) — see _hidden_columns()."""
        header_row = self._call('row_values', team_row)
        known_teams = {v.strip().lower() for v in EMOJI_TEAM_MAP.values()}
        hidden_cols = self._hidden_columns()

        def _cell(col):
            return header_row[col - 1].strip() if 0 < col <= len(header_row) else ''

        last_col = col_idx_1based + 1  # name + year always included
        for c in range(col_idx_1based + 2, col_idx_1based + 6):
            val = _cell(c)
            if not val:
                break
            # Every team block is immediately followed by a "Year" column —
            # a far more reliable next-team signal than matching this cell's
            # text against the static EMOJI_TEAM_MAP name list, which doesn't
            # cover every spelling/label used across 100+ draft tabs. If the
            # NEXT cell reads "Year", this cell is almost certainly the next
            # team's name column, not something that belongs to this block.
            if val.lower() in known_teams or _cell(c + 1).lower() == 'year':
                break
            if c not in hidden_cols:
                last_col = c

        start_a1 = gspread.utils.rowcol_to_a1(team_row, col_idx_1based)
        end_a1   = gspread.utils.rowcol_to_a1(team_row + 10, last_col)
        return self._spreadsheet_id, self.ws.id, f"{start_a1}:{end_a1}"

    @_serialized_sheet_write
    def undo_last(self):
        """
        Clear the cells written by the most recent successful add_player call.
        Returns (success, message).
        """
        if not self._undo_stack:
            return False, "Nothing to undo."

        entry = self._undo_stack.pop()
        player   = entry['player']
        team     = entry['team']
        row      = entry['row']
        slot     = entry['slot']

        # Build list of A1 ranges to clear
        ranges = [gspread.utils.rowcol_to_a1(row, entry['name_col'])]
        if entry['year_col']:
            ranges.append(gspread.utils.rowcol_to_a1(row, entry['year_col']))
        if entry['price_col']:
            ranges.append(gspread.utils.rowcol_to_a1(row, entry['price_col']))

        print(f"[Undo] Clearing {ranges} for '{player}' on '{team}'")
        self._call('batch_clear', ranges)
        if self._channel_id:
            _persist_undo(self._channel_id, self._undo_stack)
        print(f"[Undo] ✅ Removed {player} ({slot}) from {team} row {row}")

        return True, f"**{player}** ({slot}) removed from **{team}** (row {row})"


# =============================================================================
# MESSAGE PARSER
# =============================================================================

_CUSTOM_EMOJI_RE = re.compile(r'<a?:([\w~]+):(\d+)>')
_UNICODE_FLAG_RE = re.compile('|'.join(re.escape(k) for k in UNICODE_EMOJI_MAP))
_MENTION_EMOJI_PAIR_RE = re.compile(
    r'<@!?(\d+)>\s*(?:<a?:([\w~]+):\d+>|(' + '|'.join(re.escape(k) for k in UNICODE_EMOJI_MAP) + r'))'
)
_YEAR_RE         = re.compile(r"'?(\d{2})-(\d{2})\b|(\d{4})-(\d{4})\b|(\d{4})-(\d{2})\b|\b(19\d{2}|20[0-4]\d)\b|'(\d{2})\b|\b(\d{2})'|\b(\d{2})\b")
_PRICE_RE        = re.compile(r'\(?(-?\$\d+(?:\.\d+)?|\$-\d+(?:\.\d+)?)\)?|\((\d+(?:\.\d+)?)\)|\b(\d+(?:\.\d+)?)\$')
_PICK_RE         = re.compile(r'^\s*\d+\s*[.:]\s*')
_BENCH_POS_RE    = re.compile(r'\bBench\s+(PG|SG|SF|PF|C)\b', re.IGNORECASE)
_BENCH_RE        = re.compile(r'\bBench\b', re.IGNORECASE)
_POSITION_RE     = re.compile(r'\b(PG|SG|SF|PF|C)\b', re.IGNORECASE)


def _normalize_year(raw):
    """
    Normalize year strings:
      '23     → 2022-23  (apostrophe + end-year only)
      1961    → 1960-61  (standalone 4-digit end-year)
      '91-92  → 1991-92
      91-92   → 1991-92
      2019-20 → 2019-20  (unchanged)
    Years 46–99 are treated as 1946–1999; 00–45 as 2000–2045.
    """
    # Normalize curly/smart apostrophes to straight ones first — mobile
    # autocorrect commonly swaps ' for ' while typing, and every pattern
    # below matches only a straight apostrophe. Without this, a curly-quote
    # input falls through every pattern and gets returned completely
    # unnormalized (e.g. "09'" written to the sheet as literal "09'"
    # instead of "2008-09").
    raw = raw.replace('’', "'").replace('‘', "'").replace('ʼ', "'")
    raw = raw.strip()
    # Trailing apostrophe "13'" → treat as end-year → "2012-13"
    m = re.match(r"^(\d{2})'$", raw)
    if m:
        end = int(m.group(1))
        century = 2000 if end <= 45 else 1900
        full_end = century + end
        return f"{full_end - 1}-{m.group(1)}"
    # Leading apostrophe "'23" → treat as end-year → "2022-23"
    m = re.match(r"^'(\d{2})$", raw)
    if m:
        end = int(m.group(1))
        century = 2000 if end <= 45 else 1900
        full_end = century + end
        return f"{full_end - 1}-{m.group(1)}"
    # Full 4-digit range "1986-1987" → "1986-87"
    m = re.match(r'^(\d{4})-(\d{4})$', raw)
    if m:
        return f"{m.group(1)}-{m.group(2)[-2:]}"
    # Standalone 4-digit year like "1961" → treat as end-year → "1960-61"
    m = re.match(r'^(19\d{2}|20[0-4]\d)$', raw)
    if m:
        year = int(m.group(1))
        return f"{year - 1}-{str(year)[-2:]}"
    # Short form "91-92" → "1991-92"
    m = re.match(r"'?(\d{2})-(\d{2})$", raw)
    if m:
        start = int(m.group(1))
        century = 1900 if start >= 46 else 2000
        return f"{century + start}-{m.group(2)}"
    # Bare 2-digit year "23" → "2022-23", "87" → "1986-87"
    m = re.match(r'^(\d{2})$', raw)
    if m:
        end = int(m.group(1))
        century = 2000 if end <= 45 else 1900
        full_end = century + end
        return f"{full_end - 1}-{m.group(1)}"
    return raw


def parse_message(content):
    """
    Parse a player-addition message.

    Supported formats (all optional parts shown in brackets):
      [61.] <:emoji:id> [year] Player Name [year] [$price|($ price)] [POS]

    Returns (data_dict, error_str) — one will always be None.
    """
    text = content.strip()

    # Normalize curly/smart apostrophes → straight apostrophe so year regex matches
    text = text.replace('‘', "'").replace('’', "'").replace('ʼ', "'")

    # Remove leading pick number e.g. "61. "
    text = _PICK_RE.sub('', text).strip()

    # --- Team emoji (required) ---
    emoji_match = _CUSTOM_EMOJI_RE.search(text)
    if emoji_match:
        emoji_name = emoji_match.group(1)
        text = _CUSTOM_EMOJI_RE.sub('', text, count=1).strip()
        team = EMOJI_TEAM_MAP.get(emoji_name)
        if not team:
            return None, (
                f"Unrecognised emoji **:{emoji_name}:**.\n"
                f"Add it to `emoji_map.py`: `\"{emoji_name}\": \"Team Name\"`"
            )
    else:
        # Fall back to built-in Unicode emojis (e.g. flag_fr 🇫🇷)
        team = None
        emoji_name = None
        for char, team_name in UNICODE_EMOJI_MAP.items():
            if char in text:
                team = team_name
                emoji_name = char
                text = text.replace(char, '', 1).strip()
                break
        if not team:
            return None, (
                "No team emoji found. "
                "Make sure to include your team's logo emoji in the message."
            )

    # --- Bench + position override (optional, e.g. "Bench PF" at end) ---
    bench_only = False
    bench_pos_match = _BENCH_POS_RE.search(text)
    if bench_pos_match:
        bench_only = True
        position_override = bench_pos_match.group(1).upper()
        text = (text[:bench_pos_match.start()] + text[bench_pos_match.end():]).strip()
    else:
        # Standalone "Bench" with no position — bench-only, position auto-detected
        bench_match = _BENCH_RE.search(text)
        if bench_match:
            bench_only = True
            text = (text[:bench_match.start()] + text[bench_match.end():]).strip()

        # Standalone position override (e.g. just "PF" at end)
        pos_match = _POSITION_RE.search(text)
        position_override = pos_match.group(1).upper() if pos_match else None
        if pos_match:
            text = (text[:pos_match.start()] + text[pos_match.end():]).strip()

    # --- TBD year placeholder (strip silently, don't write to sheet) ---
    text = re.sub(r'\btbd\b', '', text, flags=re.IGNORECASE).strip()

    # --- Price (optional) ---
    price_match = _PRICE_RE.search(text)
    if price_match:
        # group(1) = "$42", group(2) = "(42)", group(3) = "42$"
        price = price_match.group(1) or f"${price_match.group(2) or price_match.group(3)}"
        text = (text[:price_match.start()] + text[price_match.end():]).strip()
    else:
        price = None

    # --- Year (optional) ---
    year_match = _YEAR_RE.search(text)
    year = _normalize_year(year_match.group(0)) if year_match else None
    if year_match:
        text = (text[:year_match.start()] + text[year_match.end():]).strip()

    # Clean up leftover punctuation / empty parens / extra spaces
    player = re.sub(r'\(\s*\)', '', text)                    # remove empty ()
    player = re.sub(r'(?i)^\s*select\s+', '', player)        # strip leading "select"
    player = re.sub(r'(?i)\s+for[\s.,;:]*$', '', player)      # strip trailing "for"
    player = re.sub(r'\s+-\s+', ' ', player)                 # collapse stray dashes (space-dash-space only, preserves hyphenated names)
    player = player.strip('.,;: ')                            # strip trailing punctuation
    player = re.sub(r'\s+', ' ', player).strip()
    player = {'og anunoby': 'OG Anunoby', 'pj brown': 'PJ Brown'}.get(player.casefold(), player.title())
    player = re.sub(r"(?i)\bamar(['’])e\b", r"Amar\1e", player)

    if not player:
        return None, "Could not find a player name in the message."

    return {
        'emoji_name':        emoji_name,
        'team':              team,
        'player':            player,
        'year':              year,
        'price':             price,
        'position_override': position_override,
        'bench_only':        bench_only,
    }, None


# =============================================================================
# BOT
# =============================================================================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True  # required to read ctx.author.roles for permission checks

bot = commands.Bot(command_prefix='!', intents=intents, help_command=None)

COMMISSIONER_ROLE = "LeComissioner"


_PUBLIC_COMMANDS = {'roster', 'find', 'available', 'teams', 'sheethelp', 'sheetinfo', 'claimteam', 'swap', 'myteam', 'addyear', 'matchup', 'teamshot'}


@bot.check
async def require_commissioner(ctx):
    """Global check — requires LeComissioner role OR server administrator permission.
    Read-only commands in _PUBLIC_COMMANDS are exempt."""
    if ctx.command and ctx.command.name in _PUBLIC_COMMANDS:
        return True
    if ctx.command and ctx.command.name in ('devaddyear', 'showgms') and ctx.author.id == _DEV_SWAP_USER_ID:
        return True
    if ctx.author.guild_permissions.administrator:
        return True
    if any(r.name == COMMISSIONER_ROLE for r in ctx.author.roles):
        return True
    raise commands.CheckFailure("not_commissioner")


_COMMAND_INPUT_HELP = {
    "addyear": ("a player name and season", "<player name> <year>", "Jimmy Butler 2016-17"),
    "devaddyear": ("a team, player and season", "<team emoji> / <player> / <year>", ":Hawkeyes: / Magic Johnson / 2015"),
    "showgms": ("on or off", "[on|off]", "off"),
    "swap": ("two players or a player and slot number, separated by /", "<player name> / <player name or slot 1-10>", "Jimmy Butler / 9"),
    "find": ("a player name", "<player name>", "Jimmy Butler"),
    "available": ("a position: PG, SG, SF, PF, or C", "<position>", "PG"),
    "roster": ("a team name or emoji", "[team name or emoji]", ":OSU:"),
    "setsheet": ("a worksheet tab name", "[spreadsheet ID or URL] <tab name>", "ATD 113 - Standard Draft"),
    "setsheetall": ("a worksheet tab name", "[spreadsheet ID or URL] <tab name>", "ATD 113 - Standard Draft"),
    "setatdroster": ("a draft number", "<draft number> [tab keyword]", "113"),
    "addchannel": ("a channel mention and worksheet tab name", "#channel [spreadsheet ID or URL] <tab name>", "#draft-picks ATD 113 - Standard Draft"),
    "removechannel": ("a channel mention", "#channel", "#draft-picks"),
    "silencepicks": ("a channel mention", "[#channel]", "#draft-picks"),
    "unsilencepicks": ("a channel mention", "[#channel]", "#draft-picks"),
    "setbudget": ("a whole number of dollars", "<amount>", "100"),
    "setchannelbudget": ("a whole number of dollars", "<amount>", "100"),
    "risingbudget": ("on, off, or status", "[on|off|status]", "off"),
    "devswap": ("a team and two players or a slot, separated by /", "<team> / <player> / <player or slot>", "Houston Rockets / Michael Porter Jr. / 8"),
    "setactivedraft": ("a draft number or worksheet tab name", "ATD <draft number>", "ATD 113"),
    "claimteam": ("your team emoji", "<team emoji>", ":OSU:"),
    "assignteam": ("a team emoji and GM mention", "<team emoji> @GM [@co-GM]", ":OSU: @theflightmike"),
    "removeteam": ("a GM mention", "@GM", "@theflightmike"),
    "draftmatrix": ("a spreadsheet ID or URL", "[spreadsheet ID or URL]", ""),
    "matchup": ("two team emojis", "[ATD <draft number>] <team emoji> <team emoji>", ":OSU: :Pacers:"),
    "teamshot": ("a current-ATD team emoji", "<team emoji>", ":OSU:"),
}


def _command_input_error(ctx, *, invalid=False):
    """Explain public inputs rather than exposing internal names such as args."""
    command = ctx.command
    description, syntax, example = _COMMAND_INPUT_HELP.get(
        command.name, ("valid command options; see !sheethelp", "", "")
    )
    call = (ctx.clean_prefix or "!") + (ctx.invoked_with or command.qualified_name)
    reason = f"Invalid input. Expected {description}." if invalid else f"Please provide {description}."
    return (f"❌ {reason}\nUsage: `{call}{' ' + syntax if syntax else ''}`"
            f"\nExample: `{call}{' ' + example if example else ''}`")


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send(
            f"❌ You don't have permission to use bot commands. "
            f"Contact **Soapz** to apply for **LeCommish**."
        )
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(_command_input_error(ctx))
    elif isinstance(error, commands.UserInputError):
        await ctx.send(_command_input_error(ctx, invalid=True))
    elif isinstance(error, commands.CommandNotFound):
        pass  # ignore unknown commands silently
    elif isinstance(error, commands.CommandInvokeError):
        print(f"[Error] Command '{ctx.command}' raised: {error.original}")
        await ctx.send(f"❌ Something went wrong: {error.original}")
    else:
        print(f"[Error] Unhandled: {error}")
        await ctx.send(f"❌ Unexpected error: {error}")


@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user}")
    _ensure_private_admin_sheet()
    import private_roster
    await private_roster.start(bot, _resolve_team_from_emoji, _swap_roster, _addyear_roster, _read_private_roster)
    if not _channel_sheet_map:
        print("⚠️  No channel→sheet mappings configured. Use !addchannel or !setsheet.")
        return
    for ch_id, entry in _channel_sheet_map.items():
        ch = bot.get_channel(ch_id)
        ch_name = f"#{ch.name}" if ch else str(ch_id)
        print(f"📋 {ch_name} → '{entry['tab']}' (sheet: {entry['sheet_id']}) — will connect on first use")
    import restart_recovery
    recovered = await restart_recovery.recover_recent(bot, _channel_sheet_map, _get_manager_async, parse_message, _log_audit, _SILENT_PICK_ERROR_CHANNELS, require_price=PRICE_REQUIRED)
    print(f'[Recovery] Confirmed {recovered} recent Theme picks after reconnect.')


def _ensure_private_admin_sheet():
    private, selection = 1533242104304631969, 934052208624930848
    if private not in _channel_sheet_map and selection in _channel_sheet_map:
        entry = _channel_sheet_map[selection]
        _set_channel_sheet(private, entry['tab'], entry['sheet_id'])


# A pick message carrying steal/block intent (e.g. "7. steals Stephen Curry")
# must NOT be parsed as a literal pick of a player named "Steals Stephen
# Curry" — Timer Bot handles these and broadcasts a clean SBL_STEAL/SBL_BLOCK
# confirmation that _handle_sbl_confirmation() reacts to instead.
_SBL_STEAL_INTENT_RE = re.compile(r'\b(steal|steals|stole|stolen|stealing)\b', re.IGNORECASE)
_SBL_BLOCK_INTENT_RE = re.compile(r'\b(block|blocks|blocked|blocking)\b', re.IGNORECASE)


def _has_sbl_intent(content: str) -> bool:
    is_steal = bool(_SBL_STEAL_INTENT_RE.search(content))
    is_block = bool(_SBL_BLOCK_INTENT_RE.search(content))
    return is_steal != is_block


# ATD Draft Theme Bot's Auto Draft format's makeup-notice marker — see the
# on_message check above. Keep this exact string in sync with the literal
# text in ATD Draft Theme Bot/themes/auto_draft.py's _resolve_round.
_MAKEUP_NOTICE_MARKER = 'needs to make up the pick in DMs.'


def _resolve_team_from_emoji(emoji_text: str) -> str | None:
    """Mirror parse_message()'s emoji → sheet-team-name resolution. Timer Bot
    has no concept of the sheet's team names (or emoji_map.py at all) — it
    only tracks GMs by Discord name — so SBL confirmations forward the raw
    team emoji instead, and it's resolved here the same way a normal pick is."""
    if not emoji_text:
        return None
    emoji_match = _CUSTOM_EMOJI_RE.search(emoji_text)
    if emoji_match:
        return EMOJI_TEAM_MAP.get(emoji_match.group(1))
    for char, team_name in UNICODE_EMOJI_MAP.items():
        if char in emoji_text:
            return team_name
    return None


async def _handle_sbl_confirmation(message):
    """React to ATD Timer Bot's Steal/Block/Lock confirmation messages.
    Lines look like:
      SBL_STEAL | <player> | <from_team_emoji> | <to_team_emoji> | <price>
      SBL_BLOCK | <player> | <team_emoji>
    """
    manager = await _get_manager_async(message.channel.id)
    if not manager:
        return

    for line in message.content.splitlines():
        line = line.strip()
        if line.startswith("SBL_STEAL |"):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 4:
                continue
            _, player, _from_emoji, to_emoji = parts[0], parts[1], parts[2], parts[3]
            to_team = _resolve_team_from_emoji(to_emoji)
            if not to_team:
                print(f"[SBL] ❌ Steal failed: couldn't resolve destination team from emoji '{to_emoji}'")
                await message.channel.send(
                    f"⚠️ SBL steal sheet update failed: couldn't resolve a team from **{to_emoji}**. "
                    f"Check `emoji_map.py`."
                )
                continue
            loop = asyncio.get_event_loop()
            success, result = await loop.run_in_executor(None, manager.steal_player, player, to_team)
            if success:
                print(f"[SBL] ✅ Steal applied: {player} -> {to_team}")
            else:
                print(f"[SBL] ❌ Steal failed: {result}")
                await message.channel.send(f"⚠️ SBL steal sheet update failed: {result}")

        elif line.startswith("SBL_BLOCK |") or line.startswith("SBL_VETO |"):
            # SBL_VETO: Timer Bot rejected a pick (e.g. repicking the player
            # you were just blocked on) that this bot already added, since it
            # parses the raw message independently and has no visibility into
            # Timer Bot's rules. Undo it the same way a block removes a player.
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 2:
                continue
            player = parts[1]
            loop = asyncio.get_event_loop()
            success, result = await loop.run_in_executor(None, manager.remove_player, player)
            tag = "Block" if line.startswith("SBL_BLOCK") else "Veto"
            if success:
                print(f"[SBL] ✅ {tag} applied: {player} removed")
            elif tag == "Veto" and result and "was not found" in result:
                # Nothing to undo — this bot never added the player in the
                # first place, so the veto is a benign no-op here.
                print(f"[SBL] ℹ️ Veto no-op: {player} was never on a roster")
            else:
                print(f"[SBL] ❌ {tag} failed: {result}")
                await message.channel.send(f"⚠️ SBL {tag.lower()} sheet update failed: {result}")


@bot.event
async def on_message(message):
    # Timer Bot's Steal/Block/Lock confirmations drive sheet updates directly —
    # handled separately from the normal bot-message filter below.
    if TIMER_BOT_ID and message.author.id == TIMER_BOT_ID:
        if any(tag in message.content for tag in ("SBL_STEAL |", "SBL_BLOCK |", "SBL_VETO |")):
            await _handle_sbl_confirmation(message)
        return

    # Only explicitly enabled Rising Budget drafts gain money after Flux.
    # Fixed-budget drafts still receive price updates without a budget bump.
    if FLUX_BOT_ID and message.author.id == FLUX_BOT_ID:
        await _handle_flux_budget_update(message)
        return

    # Let trusted bots' picks through (Draft List Bot, and any others in
    # TRUSTED_BOT_IDS — e.g. ATD Draft Theme Bot); ignore all other bot messages.
    _from_trusted_bot = message.author.id in TRUSTED_BOT_IDS
    if message.author.bot and not _from_trusted_bot:
        return
    # Private owner confirmations are status messages, never another pick.
    # Only the separate numbered public announcement should write the roster.
    if _from_trusted_bot and (not message.content.strip() or
            re.match(r'^\s*Recorded\s+pick\s*#\d+\s+for\b', message.content, re.I)):
        return
    if _from_trusted_bot and re.fullmatch(r'\s*\d+\.\s+.+?\s+skipped\s*', message.content, re.I):
        return

    # Always process commands regardless of channel
    if message.content.startswith('!'):
        await bot.process_commands(message)
        return

    # Only handle pick messages in channels that have a sheet mapping
    manager = await _get_manager_async(message.channel.id)
    if not manager:
        mapped = _channel_sheet_map.get(message.channel.id)
        if (mapped and message.channel.id not in _SILENT_PICK_ERROR_CHANNELS
                and _from_trusted_bot and re.match(r'^\s*\d+\.\s+', message.content)):
            await message.add_reaction('⚠️')
            await message.channel.send(
                f"⚠️ Pick was **not written**: I could not open the mapped tab **{mapped['tab']}**. "
                'If it was renamed, update the mapping with `!setsheet <new tab name>`, then retry the pick.'
            )
        return

    # These channels are budget-mirrors / general chat, not real draft
    # channels — nobody is actually supposed to submit picks here. Skip pick
    # processing entirely rather than just silencing failed-parse errors
    # (previously: ordinary chat containing a recognized team emoji could
    # still parse as a "successful" pick and get written to the sheet for
    # real, e.g. banter like "Easybruh :UNC: is like..." landing on a roster).
    if message.channel.id in _SILENT_PICK_ERROR_CHANNELS:
        return

    # Steal/block declarations (however they're phrased) are Timer Bot's to
    # referee — don't record them as a literal pick here.
    if _has_sbl_intent(message.content):
        return

    # ATD Draft Theme Bot's Auto Draft format posts a "needs to make up the
    # pick in DMs" notice (team logo + pick number + a GM mention, no real
    # player) for anyone skipped in a round — same shape as a genuine pick
    # message on purpose, so it has to be recognized and skipped explicitly
    # rather than letting it fall through to parse_message and misfire a
    # false "position unknown" rejection.
    if _MAKEUP_NOTICE_MARKER in message.content:
        return

    print(f"\n[Msg] #{message.channel.name} | {message.author.display_name}: {message.content[:120]}")
    data, error = parse_message(message.content)

    if error:
        print(f"[Parse] ❌ {error}")
        # Respond if the message looks like a pick attempt:
        # has a custom emoji, OR starts with a pick number (e.g. "14.")
        looks_like_pick = bool(
            _CUSTOM_EMOJI_RE.search(message.content)
            or re.match(r'^\s*\d+\.', message.content)
        )
        if looks_like_pick and message.channel.id not in _SILENT_PICK_ERROR_CHANNELS:
            await message.add_reaction('❌')
            await message.channel.send(f"❌ {error}")
        return

    print(f"[Parse] ✅ emoji={data['emoji_name']} team={data['team']} player={data['player']} year={data['year']} price={data['price']} bench_only={data['bench_only']}")

    # Timer Bot owns the missing-price response in these budget channels.
    # Never reserve/write the player before a corrected priced submission.
    if message.channel.id in PRICE_REQUIRED_CHANNEL_IDS and not data.get('price'):
        return

    # Price is mandatory for this draft theme
    if PRICE_REQUIRED and not data.get('price'):
        if message.channel.id not in _SILENT_PICK_ERROR_CHANNELS:
            await message.add_reaction('❌')
            await message.channel.send(
                "❌ **Price is required** for this draft. Include the price in your pick, e.g. `$26`.\n"
                "Format: `14. <:YourEmoji:> Player Name year $price`"
            )
        return

    try:
        loop = asyncio.get_event_loop()
        async with message.channel.typing():
            success, result = await loop.run_in_executor(None, lambda: manager.add_player(
                data['team'],
                data['player'],
                year=data['year'],
                price=data['price'],
                position_override=data['position_override'],
                bench_only=data['bench_only'],
            ))
    except Exception as exc:
        print(f"[Pick] ❌ Exception while processing pick: {exc}")
        try:
            await message.add_reaction('❌')
        except discord.errors.HTTPException:
            pass
        try:
            await message.channel.send(_friendly_sheet_error(exc))
        except discord.errors.HTTPException:
            pass
        return

    if success:
        await message.add_reaction('✅')
        _log_audit({
            "timestamp": datetime.utcnow().isoformat(),
            "channel_id": message.channel.id,
            "source_message_id": message.id,
            "user_id": message.author.id,
            "user_name": message.author.display_name,
            "player": data['player'],
            "team": data['team'],
            "year": data['year'],
            "price": data['price'],
            "slot": result,
        })

        embed = discord.Embed(color=discord.Color.green(), timestamp=datetime.utcnow())
        embed.add_field(name="Team",   value=data['team'],   inline=True)
        embed.add_field(name="Player", value=data['player'], inline=True)
        if data['year']:
            embed.add_field(name="Year",  value=data['year'],  inline=True)
        if data['price']:
            embed.add_field(name="Price", value=data['price'], inline=True)
        embed.set_footer(text=f"{result}  •  Added by {message.author.display_name}")
        bot_msg = await message.channel.send(embed=embed)
        await asyncio.sleep(60)
        await bot_msg.delete()
    else:
        if message.channel.id not in _SILENT_PICK_ERROR_CHANNELS:
            await message.add_reaction('❌')
            await message.channel.send(f"❌ {result}")


# ── Commands ──────────────────────────────────────────────────────────────────

@bot.command(name='reload')
async def cmd_reload(ctx):
    """Reconnect to Google Sheets for this channel."""
    channel_id = ctx.channel.id
    if channel_id not in _channel_sheet_map:
        await ctx.send(
            "❌ This channel has no sheet mapping. "
            "Use `!setsheet <Tab Name>` to map it first."
        )
        return
    entry = _channel_sheet_map[channel_id]
    tab, sid = entry["tab"], entry["sheet_id"]
    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, tab, sid)
        _channel_managers[channel_id] = SheetManager(ws, sid, channel_id)
        await ctx.send(f"✅ Reconnected to worksheet **{tab}**.")
    except Exception as e:
        await ctx.send(f"❌ Reconnect failed: {e}")


@bot.command(name='setsheet')
async def cmd_setsheet(ctx, *, args: str):
    """Map this channel to a worksheet tab. Usage: !setsheet [SpreadsheetID_or_URL] Tab Name"""
    sid, tab = _extract_spreadsheet_id(args)
    sid = sid or SPREADSHEET_ID
    if not tab:
        await ctx.send("❌ Please provide a tab name. Usage: `!setsheet [SpreadsheetID] Tab Name`")
        return
    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, tab, sid)
        _set_channel_sheet(ctx.channel.id, tab, sid)
        _channel_managers[ctx.channel.id] = SheetManager(ws, sid, ctx.channel.id)
        await ctx.send(f"✅ This channel now writes to worksheet **{tab}**.")
    except gspread.exceptions.WorksheetNotFound:
        await ctx.send(f"❌ No worksheet tab named **{tab}** found. Check the spelling.")
    except Exception as e:
        await ctx.send(f"❌ Failed to switch sheet: {e}")


@bot.command(name='setsheetall')
async def cmd_setsheetall(ctx, *, args: str):
    """Map EVERY currently-mapped channel (plus this one) to a worksheet tab
    at once. Usage: !setsheetall [SpreadsheetID_or_URL] Tab Name"""
    sid, tab = _extract_spreadsheet_id(args)
    sid = sid or SPREADSHEET_ID
    if not tab:
        await ctx.send("❌ Please provide a tab name. Usage: `!setsheetall [SpreadsheetID] Tab Name`")
        return

    channel_ids = set(_channel_sheet_map.keys())
    channel_ids.add(ctx.channel.id)

    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, tab, sid)
    except gspread.exceptions.WorksheetNotFound:
        await ctx.send(f"❌ No worksheet tab named **{tab}** found. Check the spelling.")
        return
    except Exception as e:
        await ctx.send(f"❌ Failed to switch sheet: {e}")
        return

    for ch_id in channel_ids:
        _set_channel_sheet(ch_id, tab, sid)
        _channel_managers[ch_id] = SheetManager(ws, sid, ch_id)

    await ctx.send(f"✅ **{len(channel_ids)} channel(s)** now write to worksheet **{tab}**.")


@bot.command(name='setatdroster')
async def cmd_setatdroster(ctx, *, args: str):
    """!setatdroster <num> [keyword] — point EVERY currently-mapped channel
    (plus this one) at an ATD season by number, e.g. `!setatdroster 109`.
    Searches every tab in the spreadsheet, so the tab doesn't need to already
    be mapped anywhere first (unlike !setactivedraft ATD <num>). If more than
    one tab matches that number (split drafts, regional brackets, etc.), add a
    keyword from the tab name to disambiguate, e.g. `!setatdroster 100 west`."""
    args = args.strip()
    m = re.match(r'(?i)^(?:ATD\s*)?(\d+)\s*(.*)$', args)
    if not m:
        await ctx.send("❌ Usage: `!setatdroster <num>` — e.g. `!setatdroster 109`. Add a keyword if there are multiple tabs for that number, e.g. `!setatdroster 100 west`.")
        return
    draft_num, keyword = m.group(1), m.group(2).strip().lower()

    try:
        loop = asyncio.get_event_loop()
        titles = await loop.run_in_executor(None, _list_worksheet_titles, SPREADSHEET_ID)
    except Exception as e:
        await ctx.send(f"❌ Couldn't read the spreadsheet's tab list: {e}")
        return

    num_pattern = re.compile(rf'(?i)^ATD\s*{re.escape(draft_num)}\b')
    candidates = [t for t in titles if num_pattern.match(t)]
    if keyword:
        # Word-boundary match, not substring — "west" must not also match "Midwest".
        kw_pattern = re.compile(rf'(?i)\b{re.escape(keyword)}\b')
        candidates = [t for t in candidates if kw_pattern.search(t)]

    if not candidates:
        suffix = f" matching “{keyword}”" if keyword else ""
        await ctx.send(f"❌ No worksheet tab found for **ATD {draft_num}**{suffix}. Check the number/keyword.")
        return

    if len(candidates) > 1:
        listing = "\n".join(f"• {t}" for t in candidates)
        await ctx.send(
            f"⚠️ Multiple tabs match **ATD {draft_num}** — add a keyword to pick one:\n{listing}\n\n"
            f"Example: `!setatdroster {draft_num} {candidates[0].split('-')[-1].strip().split()[0].lower()}`"
        )
        return

    tab = candidates[0]
    try:
        ws = await loop.run_in_executor(None, connect_sheets, tab, SPREADSHEET_ID)
    except Exception as e:
        await ctx.send(f"❌ Failed to connect to **{tab}**: {e}")
        return

    channel_ids = set(_channel_sheet_map.keys())
    channel_ids.add(ctx.channel.id)
    for ch_id in channel_ids:
        _set_channel_sheet(ch_id, tab, SPREADSHEET_ID)
        _channel_managers[ch_id] = SheetManager(ws, SPREADSHEET_ID, ch_id)

    await ctx.send(f"✅ **{len(channel_ids)} channel(s)** now point to **{tab}** — `!roster` and other sheet commands will use it everywhere.")


@bot.command(name='addchannel')
async def cmd_addchannel(ctx, channel: discord.TextChannel, *, args: str):
    """Map a channel to a worksheet tab. Usage: !addchannel #channel [SpreadsheetID_or_URL] Tab Name"""
    sid, tab = _extract_spreadsheet_id(args)
    sid = sid or SPREADSHEET_ID
    if not tab:
        await ctx.send("❌ Please provide a tab name. Usage: `!addchannel #channel [SpreadsheetID] Tab Name`")
        return
    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, tab, sid)
        _set_channel_sheet(channel.id, tab, sid)
        _channel_managers[channel.id] = SheetManager(ws, sid, channel.id)
        await ctx.send(f"✅ **#{channel.name}** → worksheet **{tab}**.")
    except gspread.exceptions.WorksheetNotFound:
        await ctx.send(f"❌ No worksheet tab named **{tab}** found. Check the spelling.")
    except Exception as e:
        await ctx.send(f"❌ Failed: {e}")


@bot.command(name='removechannel')
async def cmd_removechannel(ctx, channel: discord.TextChannel):
    """Remove a channel→sheet mapping. Usage: !removechannel #channel"""
    if channel.id not in _channel_sheet_map:
        await ctx.send(f"❌ **#{channel.name}** has no sheet mapping.")
        return
    _remove_channel_sheet(channel.id)
    await ctx.send(f"✅ Removed mapping for **#{channel.name}**. The bot will no longer process picks there.")


@bot.command(name='silencepicks')
async def cmd_silencepicks(ctx, channel: discord.TextChannel = None):
    """Mark a channel as sheet-mapped but not a real picks channel — messages
    there stop being parsed/validated as pick attempts entirely. Usage:
    !silencepicks [#channel] (defaults to the current channel)."""
    channel = channel or ctx.channel
    if channel.id in _SILENT_PICK_ERROR_CHANNELS:
        await ctx.send(f"**#{channel.name}** is already silenced.")
        return
    _SILENT_PICK_ERROR_CHANNELS.add(channel.id)
    _persist_silent_channels()
    await ctx.send(
        f"🔇 **#{channel.name}** silenced — messages there will no longer be parsed as pick attempts, "
        f"even if the channel is sheet-mapped for other commands."
    )


@bot.command(name='unsilencepicks')
async def cmd_unsilencepicks(ctx, channel: discord.TextChannel = None):
    """Undo !silencepicks — messages in this channel go back to being parsed
    as pick attempts. Usage: !unsilencepicks [#channel]."""
    channel = channel or ctx.channel
    if channel.id not in _SILENT_PICK_ERROR_CHANNELS:
        await ctx.send(f"**#{channel.name}** isn't silenced.")
        return
    _SILENT_PICK_ERROR_CHANNELS.discard(channel.id)
    _persist_silent_channels()
    await ctx.send(f"🔊 **#{channel.name}** unsilenced — pick parsing is back on there.")


@bot.command(name='setbudget')
async def cmd_setbudget(ctx, amount: int):
    """Set the per-team budget shown on !roster, across every channel. Usage: !setbudget <amount>"""
    if amount <= 0:
        await ctx.send("❌ Budget must be a positive number.")
        return
    _set_budget(amount)
    await ctx.send(f"✅ Budget set to **${amount}** across all channels.")


@bot.command(name='setchannelbudget')
async def cmd_setchannelbudget(ctx, amount: int):
    """Set the per-team budget for THIS channel only, overriding the global
    !setbudget default — for drafts with their own rules (e.g. Rising Budget
    Flux). Usage: !setchannelbudget <amount>, run in the channel it applies to."""
    if amount <= 0:
        await ctx.send("❌ Budget must be a positive number.")
        return
    _set_channel_budget(ctx.channel.id, amount)
    await ctx.send(f"✅ Budget for **#{ctx.channel.name}** set to **${amount}** (other channels unaffected).")


@bot.command(name='resetbudgetbump')
async def cmd_resetbudgetbump(ctx):
    """!resetbudgetbump — zero out THIS channel's accumulated Rising Budget
    Flux bump (added on top of the base budget each time a flux round runs).
    Run this for a fresh draft reusing a channel that ran Rising Budget Flux
    before — otherwise the old bump silently carries over on top of the new
    base budget."""
    key = budget_rules.draft_key(_channel_sheet_map.get(ctx.channel.id))
    rule = _rising_budget_rules.get(key, {})
    old = max(_channel_budget_bumps.pop(ctx.channel.id, 0), rule.get('bump', 0))
    if not old:
        await ctx.send(f"**#{ctx.channel.name}** has no budget bump to clear.")
        return
    cfg = _load_config()
    channel_bumps = cfg.setdefault("channel_budget_bumps", {})
    channel_bumps.pop(str(ctx.channel.id), None)
    if key in _rising_budget_rules:
        _rising_budget_rules[key]['bump'] = 0
    cfg['rising_budget_rules'] = _rising_budget_rules
    _save_config(cfg)
    await ctx.send(
        f"✅ Cleared **#{ctx.channel.name}**'s **+${old}** budget bump. "
        f"Effective budget is now **${_get_budget(ctx.channel.id)}**."
    )


@bot.command(name='risingbudget')
async def cmd_risingbudget(ctx, mode: str = 'status'):
    """!risingbudget on|off|status — opt this sheet/tab into Rising Budget Flux."""
    entry = _channel_sheet_map.get(ctx.channel.id)
    key = budget_rules.draft_key(entry)
    if key is None:
        await ctx.send('Link this channel to a sheet first with `!setsheet`.')
        return
    mode = mode.lower()
    if mode not in ('on', 'off', 'status'):
        await ctx.send('Usage: `!risingbudget on|off|status`. Enable only for Rising Budget Flux drafts.')
        return
    if mode != 'status':
        budget_rules.configure(_rising_budget_rules, entry, mode == 'on')
        _persist_rising_budget_rules()
    enabled = _rising_budget_rules.get(key, {}).get('enabled') is True
    state = 'ON (+$6 per completed Flux)' if enabled else 'OFF (fixed budget)'
    await ctx.send(f'Rising Budget Flux: **{state}** for **{entry["tab"]}**. '
                   f'Current channel budget: **${_get_budget(ctx.channel.id)}**. Applies to channels on this same sheet/tab.')


@bot.command(name='setnobudget')
async def cmd_setnobudget(ctx):
    """!setnobudget — mark THIS channel as a no-budget draft (e.g. a plain
    snake with no pricing). !roster here stops showing a Budget field.
    Run !setchannelbudget <amount> to turn budget tracking back on."""
    _no_budget_channels.add(ctx.channel.id)
    _persist_no_budget_channels()
    await ctx.send(f"✅ **#{ctx.channel.name}** is now a no-budget draft — `!roster` here won't show a Budget field.")


@bot.command(name='setactivedraft')
async def cmd_setactivedraft(ctx, *, args: str):
    """Set the current 'active draft' and immediately push it to every
    channel following it (via !followactivedraft) — so you only map the
    new draft once instead of re-running !setsheet in each channel.
    Usage: !setactivedraft ATD <num>  (matches an already-tracked channel's
    tab name)  or  !setactivedraft [SpreadsheetID] Tab Name  (explicit)."""
    global _active_draft

    m = re.match(r'(?i)^ATD\s*(\d+)\s*$', args.strip())
    if m:
        draft_num = m.group(1)
        target = f"ATD {draft_num}".upper()
        match = next(
            (entry for entry in _channel_sheet_map.values()
             if entry.get("tab", "").upper().startswith(target)),
            None,
        )
        if not match:
            await ctx.send(
                f"❌ No tracked sheet found for **ATD {draft_num}**. Map at least one channel to "
                f"it first with `!setsheet`/`!addchannel`, or use `!setactivedraft [SheetID] Tab Name`."
            )
            return
        sid, tab = match["sheet_id"], match["tab"]
    else:
        sid, tab = _extract_spreadsheet_id(args)
        sid = sid or SPREADSHEET_ID
        if not tab:
            await ctx.send("❌ Usage: `!setactivedraft ATD <num>` or `!setactivedraft [SpreadsheetID] Tab Name`")
            return

    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, tab, sid)
    except gspread.exceptions.WorksheetNotFound:
        await ctx.send(f"❌ No worksheet tab named **{tab}** found. Check the spelling.")
        return
    except Exception as e:
        await ctx.send(f"❌ Failed: {e}")
        return

    _active_draft = {"tab": tab, "sheet_id": sid}
    _persist_active_draft()

    updated = []
    for ch_id in _active_draft_channels:
        _set_channel_sheet(ch_id, tab, sid)
        _channel_managers[ch_id] = SheetManager(ws, sid, ch_id)
        updated.append(ch_id)

    lines = "\n".join(f"<#{c}>" for c in updated) if updated else \
        "*(none yet — run `!followactivedraft` in a channel to have it follow this)*"
    await ctx.send(f"✅ Active draft set to **{tab}**.\nUpdated {len(updated)} following channel(s):\n{lines}")


@bot.command(name='followactivedraft')
async def cmd_followactivedraft(ctx):
    """Make THIS channel always follow the active draft set by
    !setactivedraft, instead of needing its own !setsheet/!addchannel call
    every time the active draft changes."""
    _active_draft_channels.add(ctx.channel.id)
    _persist_active_draft()

    if not _active_draft:
        await ctx.send(
            f"✅ **#{ctx.channel.name}** will follow the active draft — "
            f"no active draft set yet, use `!setactivedraft` to set one."
        )
        return

    try:
        loop = asyncio.get_event_loop()
        ws = await loop.run_in_executor(None, connect_sheets, _active_draft["tab"], _active_draft["sheet_id"])
        _set_channel_sheet(ctx.channel.id, _active_draft["tab"], _active_draft["sheet_id"])
        _channel_managers[ctx.channel.id] = SheetManager(ws, _active_draft["sheet_id"], ctx.channel.id)
        await ctx.send(f"✅ **#{ctx.channel.name}** now follows the active draft (currently **{_active_draft['tab']}**).")
    except Exception as e:
        await ctx.send(f"⚠️ Now following the active draft, but failed to apply it immediately: {e}")


@bot.command(name='unfollowactivedraft')
async def cmd_unfollowactivedraft(ctx):
    """Stop this channel from auto-updating when the active draft changes.
    Its current sheet mapping is left as-is; use !setsheet/!removechannel
    to change it manually from here on."""
    if ctx.channel.id not in _active_draft_channels:
        await ctx.send(f"❌ **#{ctx.channel.name}** isn't following the active draft.")
        return
    _active_draft_channels.discard(ctx.channel.id)
    _persist_active_draft()
    await ctx.send(f"✅ **#{ctx.channel.name}** will no longer auto-update with the active draft.")


@bot.command(name='channels')
async def cmd_channels(ctx):
    """List all channel→sheet mappings."""
    if not _channel_sheet_map:
        await ctx.send("No channel→sheet mappings configured. Use `!addchannel` or `!setsheet` to add one.")
        return
    lines = []
    for ch_id, entry in _channel_sheet_map.items():
        ch_ref = f"<#{ch_id}>"
        tab = entry["tab"]
        sid = entry["sheet_id"]
        short_id = sid[:10] + "…" if len(sid) > 10 else sid
        silenced = " 🔇" if ch_id in _SILENT_PICK_ERROR_CHANNELS else ""
        lines.append(f"{ch_ref} → **{tab}** (`{short_id}`){silenced}")
    embed = discord.Embed(
        title="Channel → Sheet Mappings",
        description="\n".join(lines),
        color=discord.Color.blue(),
    )
    embed.set_footer(text=f"Per-team budget: ${_get_budget()} • 🔇 = picks silenced (!unsilencepicks to undo)")
    await ctx.send(embed=embed)


@bot.command(name='sheetundo')
async def cmd_sheetundo(ctx):
    """Undo the last player addition in this channel."""
    manager = await _get_manager_async(ctx.channel.id)
    if not manager:
        await ctx.send("❌ This channel has no sheet mapping.")
        return
    try:
        loop = asyncio.get_event_loop()
        success, result = await loop.run_in_executor(None, manager.undo_last)
    except Exception as e:
        await ctx.send(f"❌ Undo failed: {e}")
        return
    if success:
        await ctx.send(f"↩️ Undone: {result}")
    else:
        await ctx.send(f"❌ {result}")


# ── Team ownership & swap commands ────────────────────────────────────────────

class ClaimApprovalView(discord.ui.View):
    """Buttons for commissioner to approve/deny a team claim."""

    def __init__(self, user: discord.Member, team_name: str, channel_id: int):
        super().__init__(timeout=300)
        self.user = user
        self.team_name = team_name
        self.channel_id = channel_id
        self.draft_key = budget_rules.draft_key(_channel_sheet_map.get(channel_id))
        self.message = None

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not (interaction.user.guild_permissions.administrator
                or any(r.name == COMMISSIONER_ROLE for r in interaction.user.roles)):
            await interaction.response.send_message("❌ Only commissioners can approve.", ephemeral=True)
            return
        uid = str(self.user.id)
        if self.draft_key != budget_rules.draft_key(_channel_sheet_map.get(self.channel_id)):
            await interaction.response.send_message('The channel now uses another draft. Submit a fresh claim there.', ephemeral=True)
            return
        _team_owners = _owners_for_channel(self.channel_id)
        # Check if team is already claimed by someone else
        for existing_uid, existing_team in _team_owners.items():
            if existing_team == self.team_name and existing_uid != uid:
                await interaction.response.send_message(
                    f"❌ **{self.team_name}** is already claimed by <@{existing_uid}>.", ephemeral=True)
                return
        _team_owners[uid] = self.team_name
        _save_owners(_owner_data)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(f"✅ **{self.user.display_name}** now owns **{self.team_name}**.")

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not (interaction.user.guild_permissions.administrator
                or any(r.name == COMMISSIONER_ROLE for r in interaction.user.roles)):
            await interaction.response.send_message("❌ Only commissioners can deny.", ephemeral=True)
            return
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(
            f"❌ Claim denied for **{self.user.display_name}** by **{interaction.user.display_name}**.")

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


@bot.command(name='claimteam')
async def cmd_claimteam(ctx, *, emoji_input: str = ""):
    """!claimteam <:emoji:> — Request ownership of a team. Commissioner must approve."""
    if not emoji_input.strip():
        await ctx.send("❌ Provide your team emoji. Usage: `!claimteam <:YourEmoji:>`")
        return

    emoji_match = _CUSTOM_EMOJI_RE.search(emoji_input)
    team_name = None
    if emoji_match:
        emoji_name = emoji_match.group(1)
        team_name = EMOJI_TEAM_MAP.get(emoji_name)
    else:
        # Fall back to built-in Unicode emojis (e.g. flag_no 🇳🇴, England 🏴󠁧󠁢󠁥󠁮󠁧󠁿)
        emoji_name = None
        for char, tname in UNICODE_EMOJI_MAP.items():
            if char in emoji_input:
                emoji_name = char
                team_name = tname
                break
        if not team_name:
            await ctx.send("❌ Please use a custom server emoji or a country flag emoji.")
            return

    if not team_name:
        await ctx.send(f"❌ Unrecognised emoji **:{emoji_name}:**. Add it to `emoji_map.py` first.")
        return

    if not budget_rules.draft_key(_channel_sheet_map.get(ctx.channel.id)):
        await ctx.send('Link this channel with `!setsheet` before claiming a team.')
        return
    _team_owners = _owners_for_channel(ctx.channel.id)
    uid = str(ctx.author.id)

    # Already owns this team?
    if _team_owners.get(uid) == team_name:
        await ctx.send(f"You already own **{team_name}**.")
        return

    # Team already claimed by someone else?
    for existing_uid, existing_team in _team_owners.items():
        if existing_team == team_name and existing_uid != uid:
            await ctx.send(f"❌ **{team_name}** is already claimed by <@{existing_uid}>.")
            return

    view = ClaimApprovalView(ctx.author, team_name, ctx.channel.id)
    view.message = await ctx.send(
        f"🏀 **{ctx.author.display_name}** wants to claim **{team_name}**.\n"
        f"A commissioner must approve or deny.",
        view=view,
    )


@bot.command(name='myteam')
async def cmd_myteam(ctx):
    """!myteam — Show which team you own."""
    uid = str(ctx.author.id)
    _team_owners = _owners_for_channel(ctx.channel.id)
    team = _team_owners.get(uid)
    if team:
        await ctx.send(f"You own **{team}**.")
    else:
        await ctx.send("You haven't claimed a team yet. Use `!claimteam <:YourEmoji:>`.")


@bot.command(name='assignteam')
async def cmd_assignteam(ctx, *, args: str = ""):
    """Assign teams to users. Commissioner only.
    !assignteam @user <:emoji:>
    !assignteam @user1 <:emoji1:> @user2 <:emoji2:> ...
    Or multiline:
    !assignteam
    @user1 <:emoji1:>
    @user2 <:emoji2:>
    """
    if not args.strip():
        await ctx.send(
            "❌ Usage:\n"
            "```\n!assignteam <:emoji:> @user1 @user2\n!assignteam @user1 <:emoji1:> @user2 <:emoji2:>\n```"
        )
        return

    if not budget_rules.draft_key(_channel_sheet_map.get(ctx.channel.id)):
        await ctx.send('Link this channel with `!setsheet` before assigning teams.')
        return
    _team_owners = _owners_for_channel(ctx.channel.id)
    assigned = []
    errors = []

    # Format 1: <:emoji:> @user1 @user2 — one team, multiple GMs (custom or Unicode flag emoji)
    stripped_args = args.strip()
    emoji_first = _CUSTOM_EMOJI_RE.match(stripped_args)
    unicode_first = None if emoji_first else _UNICODE_FLAG_RE.match(stripped_args)

    if emoji_first or unicode_first:
        if emoji_first:
            emoji_name = emoji_first.group(1)
            team_name = EMOJI_TEAM_MAP.get(emoji_name)
        else:
            emoji_name = unicode_first.group(0)
            team_name = UNICODE_EMOJI_MAP.get(emoji_name)
        if not team_name:
            await ctx.send(f"❌ Unknown emoji **:{emoji_name}:**. Add it to `emoji_map.py` first.")
            return
        mentions = re.findall(r'<@!?(\d+)>', args)
        if not mentions:
            await ctx.send("❌ Mention at least one user after the emoji.")
            return
        for uid_str in mentions:
            _team_owners[uid_str] = team_name
            assigned.append(f"<@{uid_str}> → **{team_name}**")
    else:
        # Format 2: @user1 <:emoji1:> @user2 🇲🇽 — different teams, custom or Unicode flag emoji
        pairs = _MENTION_EMOJI_PAIR_RE.findall(args)
        if not pairs:
            await ctx.send("❌ Could not parse. Use `!assignteam <:emoji:> @user1 @user2` or `!assignteam @user1 <:emoji1:> @user2 <:emoji2:>`")
            return
        for uid_str, emoji_name, unicode_flag in pairs:
            if emoji_name:
                team_name = EMOJI_TEAM_MAP.get(emoji_name)
                label = f":{emoji_name}:"
            else:
                team_name = UNICODE_EMOJI_MAP.get(unicode_flag)
                label = unicode_flag
            if not team_name:
                errors.append(f"{label} — unknown emoji")
                continue
            _team_owners[uid_str] = team_name
            assigned.append(f"<@{uid_str}> → **{team_name}**")

    if assigned:
        _save_owners(_owner_data)

    msg = ""
    if assigned:
        msg += f"✅ Assigned {len(assigned)} teams:\n" + "\n".join(assigned)
    if errors:
        msg += f"\n\n❌ Errors:\n" + "\n".join(errors)
    await ctx.send(msg)


@bot.command(name='removeteam')
async def cmd_removeteam(ctx, *, target: str):
    """!removeteam @user — Remove a user's team ownership (commissioner only)."""
    _team_owners = _owners_for_channel(ctx.channel.id)
    member = ctx.message.mentions[0] if ctx.message.mentions else None
    if not member:
        try:
            member = await ctx.guild.fetch_member(int(target.strip("<@!>")))
        except (ValueError, discord.NotFound, discord.HTTPException):
            pass
    if not member:
        await ctx.send("❌ Could not find that user. Use an @mention or user ID.")
        return

    uid = str(member.id)
    team = _team_owners.pop(uid, None)
    if not team:
        await ctx.send(f"❌ **{member.display_name}** doesn't own any team.")
        return

    _save_owners(_owner_data)
    await ctx.send(f"✅ Removed **{member.display_name}**'s ownership of **{team}**.")


@bot.command(name='resetteams')
async def cmd_resetteams(ctx):
    """!resetteams — Remove all team ownership assignments (commissioner only)."""
    _team_owners = _owners_for_channel(ctx.channel.id)
    if not _team_owners:
        await ctx.send("No team assignments to clear.")
        return

    count = len(_team_owners)
    _team_owners.clear()
    _save_owners(_owner_data)
    await ctx.send(f"✅ Cleared **{count}** team assignment{'s' if count != 1 else ''}.")


def _find_roster_slot(query: str, slots: dict):
    """Find a player by normalized name, then unambiguous partial name.
    Returns (slot_dict, error_str). One will be None."""
    query_lower = player_key(query)
    if not query_lower:
        return None, "Please provide a player name."
    # Exact match
    for s in slots.values():
        if player_key(s["name"]) == query_lower:
            return s, None
    # First or last name match
    matches = []
    for s in slots.values():
        if not s["name"]:
            continue
        name_lower = player_key(s["name"])
        name_parts = name_lower.split()
        if query_lower in name_parts or query_lower == name_lower:
            matches.append(s)
    if len(matches) == 1:
        return matches[0], None
    # Substring match
    if not matches:
        for s in slots.values():
            if s["name"] and query_lower in player_key(s["name"]):
                matches.append(s)
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        names = ", ".join(f"**{s['name']}**" for s in matches)
        return None, f"Multiple matches for **{query}**: {names}. Be more specific."
    return None, f"**{query}** is not on the roster."


# Verified Discord application owner; server roles do not grant this override.
_DEV_SWAP_USER_ID = 681833601830354944


@bot.command(name='swap')
async def cmd_swap(ctx, *, args: str):
    """Swap players/slots on the caller's claimed team."""
    team_name = _owners_for_channel(ctx.channel.id).get(str(ctx.author.id))
    if not team_name:
        await ctx.send("? You haven't claimed a team. Use `!claimteam <:YourEmoji:>` first.")
        return
    await _swap_roster(ctx, args, team_name)


@bot.command(name='devswap')
async def cmd_devswap(ctx, *, args: str = ''):
    """Developer only: !devswap Team / Player A / Player B (or slot 1-10)."""
    if ctx.author.id != _DEV_SWAP_USER_ID:
        await ctx.send("? Only the bot developer can use `!devswap`.")
        return
    parts = [part.strip() for part in args.split('/', 2)]
    if len(parts) != 3 or not all(parts):
        await ctx.send("Usage: `!devswap Houston Rockets / Michael Porter Jr. / Gus Johnson` or `!devswap Houston Rockets / Michael Porter Jr. / 8`.")
        return
    team_name = _resolve_team_from_emoji(parts[0]) or parts[0]
    await _swap_roster(ctx, f"{parts[1]} / {parts[2]}", team_name, current_sheet_only=True)


async def _swap_roster(ctx, args: str, team_name: str, current_sheet_only: bool = False):
    if '/' not in args:
        await ctx.send(
            "❌ Usage:\n"
            "`!swap Player A / Player B` — swap two players\n"
            "`!swap Player A / 9` — move player to slot 9 (Bench PF)\n"
            "Slots: 1-PG 2-SG 3-SF 4-PF 5-C 6-BPG 7-BSG 8-BSF 9-BPF 10-BC"
        )
        return

    parts = args.split('/', 1)
    player_a = parts[0].strip().title()
    target_b = parts[1].strip()

    if not player_a or not target_b:
        await ctx.send("❌ Please provide both sides. Usage: `!swap Player A / Player B` or `!swap Player A / 9`")
        return

    # Check if right side is a slot number (1-10)
    slot_number = None
    if target_b.isdigit() and 1 <= int(target_b) <= 10:
        slot_number = int(target_b)
        player_b = None
    else:
        player_b = target_b.title()

    # Find the sheet manager
    manager = _get_manager(ctx.channel.id)
    managers_to_try = []
    if manager:
        managers_to_try.append(manager)
    for ch_id in (() if current_sheet_only else _channel_sheet_map):
        if ch_id != ctx.channel.id:
            m = _get_manager(ch_id)
            if m:
                managers_to_try.append(m)
    if not managers_to_try:
        await ctx.send("❌ No sheet mappings configured.")
        return

    try:
        async with ctx.channel.typing():
            all_data = team_row = team_col = None
            for m in managers_to_try:
                data = m._call('get_all_values')
                row, col = m._find_team_cell(team_name, data)
                if row:
                    manager, all_data, team_row, team_col = m, data, row, col
                    break
            if not team_row:
                await ctx.send(f"❌ Team **{team_name}** not found in the sheet.")
                return

            col_idx = team_col - 1  # 0-indexed
            has_price_col = manager._tab_has_price_column(all_data)

            # Read all 10 roster slots
            slots = {}
            for offset in range(1, 11):
                r = (team_row - 1) + offset
                if r < len(all_data):
                    row_data = all_data[r]
                    cell_name = row_data[col_idx].strip() if col_idx < len(row_data) else ""
                    cell_year = row_data[col_idx + 1].strip() if (col_idx + 1) < len(row_data) else ""
                    cell_price = (row_data[col_idx + 2].strip() if (col_idx + 2) < len(row_data) else "") if has_price_col else ""
                else:
                    cell_name = cell_year = cell_price = ""
                slots[offset] = {"row": team_row + offset, "name": cell_name, "year": cell_year, "price": cell_price, "offset": offset}

            # Find player A
            slot_a, err = _find_roster_slot(player_a, slots)
            if not slot_a:
                await ctx.send(f"❌ {err}")
                return

            # Find slot B — either by player name or slot number
            if slot_number:
                slot_b = slots[slot_number]
            else:
                slot_b, err = _find_roster_slot(player_b, slots)
                if not slot_b:
                    await ctx.send(f"❌ {err}")
                    return

            # Build batch update: write A's data to B's row and vice versa
            updates = [
                {"range": gspread.utils.rowcol_to_a1(slot_a["row"], team_col), "values": [[slot_b["name"]]]},
                {"range": gspread.utils.rowcol_to_a1(slot_a["row"], team_col + 1), "values": [[slot_b["year"]]]},
                {"range": gspread.utils.rowcol_to_a1(slot_b["row"], team_col), "values": [[slot_a["name"]]]},
                {"range": gspread.utils.rowcol_to_a1(slot_b["row"], team_col + 1), "values": [[slot_a["year"]]]},
            ]
            if has_price_col:
                price_ranges = [gspread.utils.rowcol_to_a1(slot["row"], team_col + 2) for slot in (slot_a, slot_b)]
                price_a, price_b = read_prices(manager, price_ranges)
                updates.append({"range": price_ranges[0], "values": [[price_b]]})
                updates.append({"range": price_ranges[1], "values": [[price_a]]})
                # Change only the number format, retaining team colours,
                # borders and the destination slot's other styling.
                manager._call('batch_format', [{"range": cell, "format": {
                    "numberFormat": {"type": "CURRENCY", "pattern": '"$"0'}
                }} for cell in price_ranges])
            manager._call('batch_update', updates)

    except Exception as exc:
        await ctx.send(_friendly_sheet_error(exc))
        return

    # Position labels for display
    pos_labels = ["PG", "SG", "SF", "PF", "C"]
    def _slot_label(offset):
        if 1 <= offset <= 5:
            return f"Starter {pos_labels[offset - 1]}"
        elif 6 <= offset <= 10:
            return f"Bench {pos_labels[offset - 6]}"
        return f"Row +{offset}"

    label_a = _slot_label(slot_a["offset"])
    label_b = _slot_label(slot_b["offset"])

    embed = discord.Embed(
        title=f"🔄 Swap — {team_name}",
        description=(
            f"**{slot_a['name']}** ({label_a}) ↔ **{slot_b['name']}** ({label_b})"
        ),
        color=discord.Color.green(),
    )
    embed.set_footer(text=f"Swapped by {ctx.author.display_name}")
    await ctx.send(embed=embed)


@bot.command(name='addyear')
async def cmd_addyear(ctx, *, args: str):
    """!addyear Player Name '06 — Add or update a player's year on your team."""
    uid = str(ctx.author.id)
    team_name = _owners_for_channel(ctx.channel.id).get(uid)
    if not team_name:
        await ctx.send("❌ You haven't claimed a team. Use `!claimteam <:YourEmoji:>` first.")
        return
    await _addyear_roster(ctx, args, team_name)


@bot.command(name='devaddyear')
async def cmd_devaddyear(ctx, *, args: str = ''):
    """Owner override: edit a year on a specific team in this channel's sheet."""
    if ctx.author.id != _DEV_SWAP_USER_ID:
        await ctx.send('Only the bot owner can use `!devaddyear`.')
        return
    if '/' in args:
        parts = [part.strip() for part in args.split('/')]
        if len(parts) != 3 or not all(parts):
            await ctx.send(_command_input_error(ctx))
            return
        team_ref, player, year = parts
    else:
        parts = args.strip().split(None, 1)
        remainder = parts[1].rsplit(None, 1) if len(parts) == 2 else []
        if len(remainder) != 2:
            await ctx.send(_command_input_error(ctx))
            return
        team_ref, (player, year) = parts[0], remainder
    team_name = _resolve_team_from_emoji(team_ref) or EMOJI_TEAM_MAP.get(team_ref.strip(':')) or team_ref
    await _addyear_roster(ctx, f'{player} {year}', team_name, current_sheet_only=True)


async def _read_private_roster(channel_id, team_name):
    manager = await _get_manager_async(channel_id)
    if manager is None:
        return {'error': 'No team sheet is configured for this draft\u2019s selection channel.'}
    try:
        name, roster = await asyncio.to_thread(manager.get_roster, team_name)
    except Exception as exc:
        return {'error': _friendly_sheet_error(exc)}
    if name is None:
        return {'error': roster}
    return {'team': name, 'roster': roster}


async def _addyear_roster(ctx, args, team_name, current_sheet_only=False):

    # Split: everything except the last token is the player name, last token is the year
    parts = args.rsplit(None, 1)
    if len(parts) < 2:
        await ctx.send(_command_input_error(ctx))
        return

    player_name = parts[0].strip().title()
    year = _normalize_year(parts[1].strip())
    if not re.fullmatch(r"\d{4}-\d{2}", year):
        await ctx.send(_command_input_error(ctx, invalid=True))
        return

    manager = _get_manager(ctx.channel.id)
    managers_to_try = []
    if manager:
        managers_to_try.append(manager)
    for ch_id in (() if current_sheet_only else _channel_sheet_map):
        if ch_id != ctx.channel.id:
            m = _get_manager(ch_id)
            if m:
                managers_to_try.append(m)
    if not managers_to_try:
        await ctx.send("❌ No sheet mappings configured.")
        return

    try:
        async with ctx.channel.typing():
            all_data = team_row = team_col = None
            for m in managers_to_try:
                data = m._call('get_all_values')
                row, col = m._find_team_cell(team_name, data)
                if row:
                    manager, all_data, team_row, team_col = m, data, row, col
                    break
            if not team_row:
                await ctx.send(f"❌ Team **{team_name}** not found in the sheet.")
                return

            col_idx = team_col - 1
            slots = {}
            for offset in range(1, 11):
                r = (team_row - 1) + offset
                if r < len(all_data):
                    row_data = all_data[r]
                    cell_name = row_data[col_idx].strip() if col_idx < len(row_data) else ""
                else:
                    cell_name = ""
                slots[offset] = {"name": cell_name, "offset": offset}

            slot, err = _find_roster_slot(player_name, slots)
            if not slot:
                await ctx.send(f"❌ {err}")
                return

            player_name = slot["name"]
            year_col = team_col + 1
            manager._call('batch_update', [{
                'range': gspread.utils.rowcol_to_a1(team_row + slot["offset"], year_col),
                'values': [[year]],
            }])

    except Exception as exc:
        await ctx.send(_friendly_sheet_error(exc))
        return

    await ctx.send(f"✅ **{player_name}** — year set to **{year}** on **{team_name}**.")


_PLAYER_ADP = {
    "Michael Jordan": 1.20, "LeBron James": 1.80, "Shaquille O'Neal": 3.70,
    "Stephen Curry": 4.40, "Kevin Garnett": 4.40, "Larry Bird": 6.20,
    "Magic Johnson": 7.00, "Kareem Abdul-Jabbar": 8.30, "Hakeem Olajuwon": 9.30,
    "Kevin Durant": 9.70, "Kobe Bryant": 11.80, "Jerry West": 12.10,
    "Tim Duncan": 12.10, "Nikola Jokic": 15.30, "Kawhi Leonard": 15.70,
    "Shai Gilgeous-Alexander": 15.90, "Dwyane Wade": 16.10, "David Robinson": 19.00,
    "Steve Nash": 19.00, "Chris Paul": 19.00, "Tracy McGrady": 20.90,
    "Oscar Robertson": 21.70, "Bill Walton": 23.50, "Giannis Antetokounmpo": 24.60,
    "Wilt Chamberlain": 24.70, "Anthony Davis": 25.90, "Joel Embiid": 27.20,
    "Julius Erving": 27.70, "Bill Russell": 29.80, "James Harden": 31.40,
    "Karl Malone": 32.20, "Dirk Nowitzki": 32.70, "Grant Hill": 32.70,
    "Jayson Tatum": 33.80, "Luka Doncic": 33.80, "Scottie Pippen": 35.70,
    "Reggie Miller": 36.60, "Draymond Green": 39.00, "Penny Hardaway": 39.60,
    "Charles Barkley": 39.80, "Paul George": 40.00, "Manu Ginobili": 42.20,
    "Walt Frazier": 44.50, "Clyde Drexler": 44.60, "Bob McAdoo": 45.40,
    "Jimmy Butler": 45.70, "Victor Wembanyama": 47.10, "Ray Allen": 47.30,
    "Paul Pierce": 49.50, "Dwight Howard": 51.10, "Damian Lillard": 52.30,
    "Mark Price": 52.80, "John Havlicek": 54.00, "Rick Barry": 54.30,
    "Chris Mullin": 54.90, "Sidney Moncrief": 55.80, "Vince Carter": 56.70,
    "Moses Malone": 58.90, "Willis Reed": 61.00, "Chauncey Billups": 61.90,
    "Patrick Ewing": 61.90, "Jason Kidd": 61.90, "Anthony Edwards": 62.10,
    "Shawn Kemp": 62.80, "Russell Westbrook": 64.80, "Klay Thompson": 65.50,
    "Terry Porter": 69.20, "Marques Johnson": 70.20, "Rasheed Wallace": 71.10,
    "Brandon Roy": 71.10, "Devin Booker": 71.10, "Rashard Lewis": 71.70,
    "Eddie Jones": 73.40, "Tyrese Haliburton": 73.60, "Deron Williams": 73.90,
    "Kyle Lowry": 75.40, "Larry Nance Sr.": 76.30, "John Stockton": 79.90,
    "Evan Mobley": 80.30, "Gary Payton": 80.90, "Peja Stojakovic": 81.30,
    "George Gervin": 81.80, "Shawn Marion": 82.00, "Andrei Kirilenko": 84.30,
    "Bobby Jones": 85.60, "Marc Gasol": 86.00, "Kevin Johnson": 87.10,
    "Joe Dumars": 88.40, "Alonzo Mourning": 88.80, "Dave Cowens": 89.40,
    "Pau Gasol": 90.30, "Victor Oladipo": 91.10, "James Worthy": 91.90,
    "Isiah Thomas": 94.80, "Jalen Williams": 96.60, "Jaylen Brown": 97.00,
    "Kyrie Irving": 97.80, "Mitch Richmond": 98.10, "Andre Iguodala": 99.40,
    "Khris Middleton": 99.40, "Mike Conley": 101.00, "Bob Lanier": 101.30,
    "Dan Majerle": 102.30, "Al Horford": 106.20, "Chris Bosh": 106.90,
    "Pascal Siakam": 108.10, "Jrue Holiday": 108.20, "Alex English": 109.90,
    "Bam Adebayo": 110.80, "Chet Holmgren": 111.10, "Rudy Gobert": 113.30,
    "Derrick Rose": 113.50, "Jaren Jackson Jr.": 116.30, "Derek Harper": 117.00,
    "Bradley Beal": 117.90, "Paul Millsap": 120.30, "Michael Cooper": 120.40,
    "Donovan Mitchell": 121.20, "Allen Iverson": 121.30, "Karl-Anthony Towns": 121.40,
    "Jalen Brunson": 122.00, "Mikal Bridges": 122.10, "Elgin Baylor": 122.80,
    "Shane Battier": 125.20, "Doug Christie": 125.40, "Jeff Hornacek": 126.50,
    "Derrick White": 127.00, "Zion Williamson": 127.40, "Danny Granger": 131.30,
    "Horace Grant": 133.50, "Bob Dandridge": 134.30, "Danny Green": 134.90,
    "Jack Sikma": 134.90, "Paul Pressey": 135.30, "Gordon Hayward": 135.30,
    "Lauri Markkanen": 135.70, "Lamar Odom": 136.30, "Chris Webber": 136.70,
    "Hersey Hawkins": 142.80, "Sam Jones": 143.10, "Lou Hudson": 144.00,
    "Desmond Bane": 144.30, "Kevin Love": 145.10, "David Thompson": 145.30,
    "Artis Gilmore": 145.50, "Michael Finley": 147.50, "Blake Griffin": 147.80,
    "Dennis Rodman": 151.40, "Baron Davis": 151.50, "Gilbert Arenas": 152.10,
    "Kevin McHale": 152.70, "Chet Walker": 153.70, "Joe Johnson": 154.40,
    "Kiki VanDeWeghe": 154.90, "OG Anunoby": 156.50, "Tim Hardaway Sr.": 157.10,
    "Dominique Wilkins": 157.60, "Cade Cunningham": 157.80, "Ron Artest": 158.00,
    "Darius Garland": 158.10, "Richard Hamilton": 162.20, "Connie Hawkins": 163.00,
    "Walter Davis": 165.30, "Ja Morant": 166.30, "Hedo Turkoglu": 169.90,
    "Joakim Noah": 171.00, "Tayshaun Prince": 171.40, "Reggie Lewis": 172.10,
    "Bernard King": 172.20, "Latrell Sprewell": 172.40, "Ron Harper": 172.70,
    "Steve Smith": 174.40, "Robert Horry": 176.80, "David West": 178.00,
    "Kyle Korver": 178.30, "Dennis Johnson": 179.10, "Gus Johnson": 180.20,
    "Luol Deng": 180.50, "Nicolas Batum": 180.60, "Goran Dragic": 181.30,
    "Alvan Adams": 181.30, "Jamal Murray": 181.70, "Terrell Brandon": 183.10,
    "Michael Redd": 183.70, "Wesley Matthews": 183.80, "Billy Cunningham": 184.50,
    "Sam Perkins": 185.40, "Tyson Chandler": 185.90, "Elton Brand": 190.60,
    "Gus Williams": 190.70, "Paul Westphal": 191.20, "Antonio McDyess": 192.80,
    "George Hill": 193.40, "Carmelo Anthony": 195.50, "Amar'e Stoudemire": 196.30,
    "Ben Wallace": 197.00, "Ivica Zubac": 197.50, "Boris Diaw": 198.60,
    "John Wall": 199.00, "Dikembe Mutombo": 199.30, "Robert Covington": 199.80,
    "Dick Van Arsdale": 200.20, "Hal Greer": 201.70, "Bob Pettit": 201.90,
    "Glen Rice": 205.30, "Trae Young": 206.10, "Bobby Phills": 206.80,
    "Tony Parker": 206.90, "Jamaal Wilkes": 210.60, "Nate Thurmond": 211.80,
    "Tyrese Maxey": 213.10, "Josh Howard": 213.90, "Scott Wedman": 214.30,
    "Josh Smith": 215.20, "Andrew Bogut": 215.30, "Lonzo Ball": 215.80,
    "Andrew Wiggins": 217.40, "Robert Parish": 218.60, "Kemba Walker": 220.00,
    "Sam Cassell": 220.90, "Franz Wagner": 220.90, "Clifford Robinson": 221.40,
    "Sleepy Floyd": 223.00, "Arvydas Sabonis": 223.40, "Jermaine O'Neal": 224.40,
    "Kirk Hinrich": 224.80, "Kristaps Porzingis": 225.30, "Brad Daugherty": 225.50,
    "Gerald Wallace": 225.80, "Jarrett Allen": 228.30, "Aaron Gordon": 228.60,
    "Fat Lever": 228.90, "Maurice Cheeks": 231.20, "Brent Barry": 232.00,
    "Sam Lacey": 232.80, "Dale Ellis": 233.20, "Detlef Schrempf": 234.20,
    "Isaiah Thomas": 235.10, "Jason Terry": 236.90, "Jamal Mashburn": 237.80,
    "Tiny Archibald": 238.40, "Byron Scott": 238.70, "Fred VanVleet": 238.80,
    "De'Aaron Fox": 244.40, "Dave DeBusschere": 244.40, "Danny Ainge": 247.20,
    "Rolando Blackman": 247.50, "Brook Lopez": 248.90, "Vlade Divac": 250.40,
    "Zach LaVine": 250.60, "LaMelo Ball": 251.70, "Alex Caruso": 252.89,
    "Otto Porter Jr.": 253.00, "Brian Taylor": 255.90, "Toni Kukoc": 256.70,
    "Yao Ming": 259.70, "Bob Love": 261.30, "Isaiah Hartenstein": 261.90,
    "Trevor Ariza": 262.10, "Elvin Hayes": 263.10, "Amen Thompson": 266.50,
    "Brandon Ingram": 266.80, "Steve Francis": 268.10, "Roger Brown": 268.30,
    "Wes Unseld": 269.40, "Marcus Smart": 270.00, "Wesley Person": 270.80,
    "Brad Miller": 270.90, "Michael Porter Jr.": 273.20, "Nene Hilario": 273.60,
    "Caron Butler": 275.60, "Jon McGlocklin": 278.10, "Phil Smith": 278.70,
    "Fred Brown": 279.00, "Derrick Coleman": 280.10, "Anthony Mason": 280.40,
    "Dan Roundfield": 281.40, "Gary Harris": 282.70, "Robert Williams": 282.90,
    "Richard Jefferson": 283.20, "Malcolm Brogdon": 283.70, "PJ Brown": 284.80,
    "Mookie Blaylock": 285.80, "James Posey": 286.40, "Bill Laimbeer": 288.10,
    "Phil Chenier": 288.10, "Mike Miller": 288.20, "Mike Bibby": 290.40,
    "Marcus Camby": 291.00, "Allan Houston": 291.60, "Ralph Sampson": 291.60,
    "Rod Strickland": 292.00, "Kerry Kittles": 293.00, "Julius Randle": 295.60,
    "Jerome Kersey": 296.10, "Jason Richardson": 296.10, "Jaden McDaniels": 297.90,
    "Bo Outlaw": 298.60, "Scottie Barnes": 298.70, "Drazen Petrovic": 298.80,
    "Larry Johnson": 299.00, "Kenny Anderson": 299.20, "Larry Kenon": 299.20,
    "Herb Jones": 299.50, "Joe Ingles": 299.90, "Jalen Rose": 300.10,
    "Greg Ballard": 300.20, "Jerry Sloan": 300.40, "Domantas Sabonis": 301.20,
    "Tom Chambers": 301.60, "Buck Williams": 302.00, "Ben Simmons": 302.00,
    "LaMarcus Aldridge": 302.30, "Danilo Gallinari": 302.70, "Randy Smith": 303.00,
    "Theo Ratliff": 303.70, "Lu Dort": 304.40, "Wally Szczerbiak": 304.50,
    "DeAndre Jordan": 304.60, "Raja Bell": 304.70, "DeMar DeRozan": 304.70,
    "Doug Collins": 304.70, "JJ Redick": 304.80, "Lenny Wilkens": 304.80,
    "Willie Wise": 305.00, "Deandre Ayton": 305.00, "DeMarre Carroll": 305.00,
    "Carlos Boozer": 305.10, "Micheal Williams": 305.20, "Pete Maravich": 305.30,
    "CJ McCollum": 305.40, "Myles Turner": 305.40, "Zelmo Beaty": 305.50,
    "Micheal Ray Richardson": 305.60, "Tom Boerwinkle": 305.70,
    "Derrick McKey": 305.80, "JoJo White": 305.80, "Sean Elliott": 305.90,
    "Calvin Natt": 305.90, "Rodney McCray": 306.00, "Chuck Person": 306.00,
    "Dave Bing": 306.00, "Louie Dampier": 306.10, "Jerry Lucas": 306.10,
    "Paul Arizin": 306.10, "Nick Anderson": 306.20, "Norman Powell": 306.30,
    "Andrew Toney": 306.30, "Rudy Tomjanovich": 306.40, "Andrew Bynum": 306.50,
    "Mickey Johnson": 306.50, "Vin Baker": 306.50, "Mo Williams": 306.60,
    "Marvin Williams": 306.60, "Kentavious Caldwell-Pope": 306.70,
    "Maurice Lucas": 306.70, "Larry Hughes": 306.80, "Johnny Moore": 307.00,
    "Walt Bellamy": 307.00, "John Starks": 307.00, "Jack Twyman": 307.00,
    "Bobby Simmons": 307.10, "Bob Cousy": 307.10, "Doc Rivers": 307.20,
    "Kevin Martin": 307.20, "George McGinnis": 307.20, "Ben Gordon": 307.20,
    "John Collins": 307.30, "Billy Knight": 307.30, "Ty Lawson": 307.30,
    "Lucius Allen": 307.30, "Otis Birdsong": 307.40, "Glenn Robinson": 307.40,
    "Earl Monroe": 307.40, "Darrell Armstrong": 307.50, "Gail Goodrich": 307.50,
    "Jalen Suggs": 307.50, "Brian Winters": 307.50, "Thabo Sefolosha": 307.60,
    "DeMarcus Cousins": 307.60, "Clint Capela": 307.70, "Cedric Maxwell": 307.70,
    "Danny Manning": 307.70, "JR Smith": 307.80, "Archie Clark": 307.80,
    "Mehmet Okur": 307.80, "Tony Allen": 307.90, "Zydrunas Ilgauskas": 307.90,
    "Adrian Dantley": 307.90, "Rik Smits": 307.90, "Jameer Nelson": 308.00,
    "Raef LaFrentz": 308.00, "Serge Ibaka": 308.10, "Nikola Vucevic": 308.10,
    "Xavier McDaniel": 308.10, "Trey Murphy": 308.20, "Mark Aguirre": 308.20,
    "Dan Issel": 308.20, "Bill Bridges": 308.20, "Arron Afflalo": 308.30,
    "Mychal Thompson": 308.30, "World B. Free": 308.40, "Rajon Rondo": 308.50,
    "Kenyon Martin": 308.50, "Dorian Finney-Smith": 308.60,
    "Nicolas Claxton": 308.60, "Mark Eaton": 308.60, "Jae Crowder": 308.70,
    "Clifford Ray": 308.70, "Jim Paxson": 308.70, "Don Buse": 308.80,
    "Terry Cummings": 308.80, "Jay Vincent": 308.80, "Nate McMillan": 308.90,
    "Bruce Bowen": 308.90, "Darryl Dawkins": 308.90, "Tom Gola": 308.90,
    "Andre Miller": 309.00, "Norm Van Lier": 309.00, "Zach Randolph": 309.00,
    "Ricky Pierce": 309.00, "Channing Frye": 309.00, "Bryon Russell": 309.00,
    "Deni Avdija": 309.00, "Jalen Johnson": 309.00, "Austin Reaves": 309.00,
    "Charles Oakley": 309.00, "Duncan Robinson": 309.00, "Richie Guerin": 309.00,
    "Shareef Abdul-Rahim": 309.00, "Kendall Gill": 309.00,
    "Bill Cartwright": 309.00, "Mel Daniels": 309.00, "Paul Silas": 309.00,
    "James Silas": 309.00, "Spencer Haywood": 309.00, "Ricky Rubio": 309.00,
    "Calvin Murphy": 309.00, "Eddie Johnson": 309.00, "Stephon Marbury": 309.00,
    "Antawn Jamison": 309.00, "Paolo Banchero": 309.00, "Alvin Robertson": 309.00,
    "Carl Braun": 309.00, "Maurice Stokes": 309.00, "Quinn Buckner": 309.00,
    "Bill Sharman": 309.00, "Anthony Parker": 309.00,
}

_MATRIX_PLAYER_ORDER = [
    "Michael Jordan", "LeBron James", "Shaquille O'Neal", "Stephen Curry",
    "Kevin Garnett", "Larry Bird", "Magic Johnson", "Kareem Abdul-Jabbar",
    "Hakeem Olajuwon", "Kevin Durant", "Kobe Bryant", "Jerry West",
    "Tim Duncan", "Nikola Jokic", "Kawhi Leonard", "Shai Gilgeous-Alexander",
    "Dwyane Wade", "David Robinson", "Steve Nash", "Chris Paul",
    "Tracy McGrady", "Oscar Robertson", "Bill Walton", "Giannis Antetokounmpo",
    "Wilt Chamberlain", "Anthony Davis", "Joel Embiid", "Julius Erving",
    "Bill Russell", "James Harden", "Karl Malone", "Dirk Nowitzki",
    "Grant Hill", "Jayson Tatum", "Luka Doncic", "Scottie Pippen",
    "Reggie Miller", "Draymond Green", "Penny Hardaway", "Charles Barkley",
    "Paul George", "Manu Ginobili", "Walt Frazier", "Clyde Drexler",
    "Bob McAdoo", "Jimmy Butler", "Victor Wembanyama", "Ray Allen",
    "Paul Pierce", "Dwight Howard", "Damian Lillard", "Mark Price",
    "John Havlicek", "Rick Barry", "Chris Mullin", "Sidney Moncrief",
    "Vince Carter", "Moses Malone", "Willis Reed", "Chauncey Billups",
    "Patrick Ewing", "Jason Kidd", "Anthony Edwards", "Shawn Kemp",
    "Russell Westbrook", "Klay Thompson", "Terry Porter", "Marques Johnson",
    "Rasheed Wallace", "Brandon Roy", "Devin Booker", "Rashard Lewis",
    "Eddie Jones", "Tyrese Haliburton", "Deron Williams", "Kyle Lowry",
    "Larry Nance Sr.", "John Stockton", "Evan Mobley", "Gary Payton",
    "Peja Stojakovic", "George Gervin", "Shawn Marion", "Andrei Kirilenko",
    "Bobby Jones", "Marc Gasol", "Kevin Johnson", "Joe Dumars",
    "Alonzo Mourning", "Dave Cowens", "Pau Gasol", "Victor Oladipo",
    "James Worthy", "Isiah Thomas", "Jalen Williams", "Jaylen Brown",
    "Kyrie Irving", "Mitch Richmond", "Andre Iguodala", "Khris Middleton",
    "Mike Conley", "Bob Lanier", "Dan Majerle", "Al Horford",
    "Chris Bosh", "Pascal Siakam", "Jrue Holiday", "Alex English",
    "Bam Adebayo", "Chet Holmgren", "Rudy Gobert", "Derrick Rose",
    "Jaren Jackson Jr.", "Derek Harper", "Bradley Beal", "Paul Millsap",
    "Michael Cooper", "Donovan Mitchell", "Allen Iverson", "Karl-Anthony Towns",
    "Jalen Brunson", "Mikal Bridges", "Elgin Baylor", "Shane Battier",
    "Doug Christie", "Jeff Hornacek", "Derrick White", "Zion Williamson",
    "Danny Granger", "Horace Grant", "Bob Dandridge", "Danny Green",
    "Jack Sikma", "Paul Pressey", "Gordon Hayward", "Lauri Markkanen",
    "Lamar Odom", "Chris Webber", "Hersey Hawkins", "Sam Jones",
    "Lou Hudson", "Desmond Bane", "Kevin Love", "David Thompson",
    "Artis Gilmore", "Michael Finley", "Blake Griffin", "Dennis Rodman",
    "Baron Davis", "Gilbert Arenas", "Kevin McHale", "Chet Walker",
    "Joe Johnson", "Kiki VanDeWeghe", "OG Anunoby", "Tim Hardaway Sr.",
    "Dominique Wilkins", "Cade Cunningham", "Ron Artest", "Darius Garland",
    "Richard Hamilton", "Connie Hawkins", "Walter Davis", "Ja Morant",
    "Hedo Turkoglu", "Joakim Noah", "Tayshaun Prince", "Reggie Lewis",
    "Bernard King", "Latrell Sprewell", "Ron Harper", "Steve Smith",
    "Robert Horry", "David West", "Kyle Korver", "Dennis Johnson",
    "Gus Johnson", "Luol Deng", "Nicolas Batum", "Goran Dragic",
    "Alvan Adams", "Jamal Murray", "Terrell Brandon", "Michael Redd",
    "Wesley Matthews", "Billy Cunningham", "Sam Perkins", "Tyson Chandler",
    "Elton Brand", "Gus Williams", "Paul Westphal", "Antonio McDyess",
    "George Hill", "Carmelo Anthony", "Amar'e Stoudemire", "Ben Wallace",
    "Ivica Zubac", "Boris Diaw", "John Wall", "Dikembe Mutombo",
    "Robert Covington", "Dick Van Arsdale", "Hal Greer", "Bob Pettit",
    "Glen Rice", "Trae Young", "Bobby Phills", "Tony Parker",
    "Jamaal Wilkes", "Nate Thurmond", "Tyrese Maxey", "Josh Howard",
    "Scott Wedman", "Josh Smith", "Andrew Bogut", "Lonzo Ball",
    "Andrew Wiggins", "Robert Parish", "Kemba Walker", "Sam Cassell",
    "Franz Wagner", "Clifford Robinson", "Sleepy Floyd", "Arvydas Sabonis",
    "Jermaine O'Neal", "Kirk Hinrich", "Kristaps Porzingis", "Brad Daugherty",
    "Gerald Wallace", "Jarrett Allen", "Aaron Gordon", "Fat Lever",
    "Maurice Cheeks", "Brent Barry", "Sam Lacey", "Dale Ellis",
    "Detlef Schrempf", "Isaiah Thomas", "Jason Terry", "Jamal Mashburn",
    "Tiny Archibald", "Byron Scott", "Fred VanVleet", "De'Aaron Fox",
    "Dave DeBusschere", "Danny Ainge", "Rolando Blackman", "Brook Lopez",
    "Vlade Divac", "Zach LaVine", "LaMelo Ball", "Alex Caruso",
    "Otto Porter Jr.", "Brian Taylor", "Toni Kukoc", "Yao Ming",
    "Bob Love", "Isaiah Hartenstein", "Trevor Ariza", "Elvin Hayes",
    "Amen Thompson", "Brandon Ingram", "Steve Francis", "Roger Brown",
    "Wes Unseld", "Marcus Smart", "Wesley Person", "Brad Miller",
    "Michael Porter Jr.", "Nene Hilario", "Caron Butler", "Jon McGlocklin",
    "Phil Smith", "Fred Brown", "Derrick Coleman", "Anthony Mason",
    "Dan Roundfield", "Gary Harris", "Robert Williams", "Richard Jefferson",
    "Malcolm Brogdon", "PJ Brown", "Mookie Blaylock", "James Posey",
    "Bill Laimbeer", "Phil Chenier", "Mike Miller", "Mike Bibby",
    "Marcus Camby", "Allan Houston", "Ralph Sampson", "Rod Strickland",
    "Kerry Kittles", "Julius Randle", "Jerome Kersey", "Jason Richardson",
    "Jaden McDaniels", "Bo Outlaw", "Scottie Barnes", "Drazen Petrovic",
    "Larry Johnson", "Kenny Anderson", "Larry Kenon", "Herb Jones",
    "Joe Ingles", "Jalen Rose", "Greg Ballard", "Jerry Sloan",
    "Domantas Sabonis", "Tom Chambers", "Buck Williams", "Ben Simmons",
    "LaMarcus Aldridge", "Danilo Gallinari", "Randy Smith", "Theo Ratliff",
    "Lu Dort", "Wally Szczerbiak", "DeAndre Jordan", "Raja Bell",
    "DeMar DeRozan", "Doug Collins", "JJ Redick", "Lenny Wilkens",
    "Willie Wise", "Deandre Ayton", "DeMarre Carroll", "Carlos Boozer",
    "Micheal Williams", "Pete Maravich", "CJ McCollum", "Myles Turner",
    "Zelmo Beaty", "Micheal Ray Richardson", "Tom Boerwinkle", "Derrick McKey",
    "JoJo White", "Sean Elliott", "Calvin Natt", "Rodney McCray",
    "Chuck Person", "Dave Bing", "Louie Dampier", "Jerry Lucas",
    "Paul Arizin", "Nick Anderson", "Norman Powell", "Andrew Toney",
    "Rudy Tomjanovich", "Andrew Bynum", "Mickey Johnson", "Vin Baker",
    "Mo Williams", "Marvin Williams", "Kentavious Caldwell-Pope",
    "Maurice Lucas", "Larry Hughes", "Johnny Moore", "Walt Bellamy",
    "John Starks", "Jack Twyman", "Bobby Simmons", "Bob Cousy",
    "Doc Rivers", "Kevin Martin", "George McGinnis", "Ben Gordon",
    "John Collins", "Billy Knight", "Ty Lawson", "Lucius Allen",
    "Otis Birdsong", "Glenn Robinson", "Earl Monroe", "Darrell Armstrong",
    "Gail Goodrich", "Jalen Suggs", "Brian Winters", "Thabo Sefolosha",
    "DeMarcus Cousins", "Clint Capela", "Cedric Maxwell", "Danny Manning",
    "JR Smith", "Archie Clark", "Mehmet Okur", "Tony Allen",
    "Zydrunas Ilgauskas", "Adrian Dantley", "Rik Smits", "Jameer Nelson",
    "Raef LaFrentz", "Serge Ibaka", "Nikola Vucevic", "Xavier McDaniel",
    "Trey Murphy", "Mark Aguirre", "Dan Issel", "Bill Bridges",
    "Arron Afflalo", "Mychal Thompson", "World B. Free", "Rajon Rondo",
    "Kenyon Martin", "Dorian Finney-Smith", "Nicolas Claxton", "Mark Eaton",
    "Jae Crowder", "Clifford Ray", "Jim Paxson", "Don Buse",
    "Terry Cummings", "Jay Vincent", "Nate McMillan", "Bruce Bowen",
    "Darryl Dawkins", "Tom Gola", "Andre Miller", "Norm Van Lier",
    "Zach Randolph", "Ricky Pierce", "Channing Frye", "Bryon Russell",
    "Deni Avdija", "Jalen Johnson", "Austin Reaves", "Charles Oakley",
    "Duncan Robinson", "Richie Guerin", "Shareef Abdul-Rahim", "Kendall Gill",
    "Bill Cartwright", "Mel Daniels", "Paul Silas", "James Silas",
    "Spencer Haywood", "Ricky Rubio", "Calvin Murphy", "Eddie Johnson",
    "Stephon Marbury", "Antawn Jamison", "Paolo Banchero", "Alvin Robertson",
    "Carl Braun", "Maurice Stokes", "Quinn Buckner", "Bill Sharman",
    "Anthony Parker",
]


@bot.command(name='draftmatrix')
async def cmd_draftmatrix(ctx, *, args: str = None):
    """Build a GM × Player pick-count matrix in a Google Sheet.

    Reads GM names from column A (you fill those in).
    Writes all player names across row 1 and fills in pick counts from the audit log.

    Usage:
      !draftmatrix                       — writes to the ATD Draft Matrix sheet
      !draftmatrix <SpreadsheetID or URL> — writes to a specific spreadsheet
    """
    MATRIX_SHEET_ID = "1X6WD8Kp7DEuGQPcLUlOIZhgypnnDu9xOu_c3uqzDPzs"
    sid = MATRIX_SHEET_ID
    if args:
        parsed_sid, _ = _extract_spreadsheet_id(args)
        if parsed_sid:
            sid = parsed_sid

    # Custom ranking order, then any remaining players from PLAYER_POSITIONS alphabetically
    seen = set()
    all_players = []
    for p in _MATRIX_PLAYER_ORDER:
        if p not in seen:
            seen.add(p)
            all_players.append(p)
    for p in sorted(PLAYER_POSITIONS.keys()):
        if p not in seen:
            seen.add(p)
            all_players.append(p)
    audit = _load_audit()

    # Build frequency counts: {gm_name_lower: {player_lower: count}}
    from collections import defaultdict
    counts = defaultdict(lambda: defaultdict(int))
    for entry in audit:
        drafter = entry.get("user_name", "").strip()
        player = entry.get("player", "").strip()
        if drafter and player:
            counts[drafter.lower()][player.lower()] += 1

    tab_name = "Draft Matrix"
    await ctx.send(f"⏳ Updating draft matrix ({len(all_players)} players)…")

    try:
        scope = [
            'https://spreadsheets.google.com/feeds',
            'https://www.googleapis.com/auth/spreadsheets',
            'https://www.googleapis.com/auth/drive',
        ]
        creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_FILE, scope)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(sid)

        # Find or create the tab
        try:
            ws = spreadsheet.worksheet(tab_name)
        except gspread.exceptions.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=tab_name, rows=100, cols=len(all_players) + 1)

        # Read GM names from column A (skip row 1 header)
        col_a = ws.col_values(1)
        gm_names = [name.strip() for name in col_a[1:] if name.strip()]

        if not gm_names:
            await ctx.send(
                "❌ No GM names found in column A. "
                "Add GM/drafter names starting from **A2** (A1 is the header), then run this again."
            )
            return

        # Resize sheet if needed for all player columns
        needed_cols = len(all_players) + 1  # +1 for column A
        needed_rows = len(gm_names) + 1     # +1 for header row
        if ws.row_count < needed_rows or ws.col_count < needed_cols:
            ws.resize(rows=max(ws.row_count, needed_rows), cols=max(ws.col_count, needed_cols))

        # Write header: A1 + player names across row 1
        header = ["GM"] + all_players
        ws.update('A1', [header], value_input_option='RAW')

        # Build count rows (B2 onwards — don't overwrite column A)
        data_rows = []
        for gm in gm_names:
            gm_counts = counts.get(gm.lower(), {})
            row = [gm_counts.get(p.lower(), 0) for p in all_players]
            data_rows.append(row)

        ws.update('B2', data_rows, value_input_option='RAW')

    except Exception as exc:
        await ctx.send(f"❌ Failed to write matrix: {exc}")
        return

    picked_count = sum(1 for p in all_players if any(counts[g].get(p.lower(), 0) > 0 for g in counts))
    await ctx.send(
        f"✅ **Draft Matrix** updated — {len(gm_names)} GMs × {len(all_players)} players.\n"
        f"Players with picks so far: **{picked_count}**"
    )


@bot.command(name='teams')
async def cmd_teams(ctx):
    """List all configured emoji → team mappings."""
    if not EMOJI_TEAM_MAP:
        await ctx.send("No teams configured in `emoji_map.py` yet.")
        return
    lines = [f"**:{k}:** → {v}" for k, v in sorted(EMOJI_TEAM_MAP.items())]
    # One embed holds at most 6000 characters, so page the list.
    per_page = 40
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)]
    embeds = []
    for page in pages:
        embed = discord.Embed(
            title="Configured Team Emojis",
            description="\n".join(page),
            color=discord.Color.blue(),
        )
        embed.set_footer(text=f"{len(lines)} team emojis")
        embeds.append(embed)
    if len(embeds) == 1:
        await ctx.send(embed=embeds[0])
        return
    view = AvailablePlayersView(embeds)
    view.message = await ctx.send(embed=embeds[0], view=view)


@bot.command(name='find')
async def cmd_find(ctx, *, player_name: str):
    """Search for a player across all configured sheets."""
    managers_to_try = []
    seen_ids = set()
    for ch_id in _channel_sheet_map:
        sheet_id = _channel_sheet_map[ch_id]["sheet_id"]
        tab = _channel_sheet_map[ch_id]["tab"]
        key = (sheet_id, tab)
        if key in seen_ids:
            continue
        seen_ids.add(key)
        m = await _get_manager_async(ch_id)
        if m:
            managers_to_try.append((ch_id, m))

    current_manager = await _get_manager_async(ctx.channel.id)
    if current_manager and current_manager._conference_teams() is not None:
        managers_to_try = [(ctx.channel.id, current_manager)]

    if not managers_to_try:
        await ctx.send("❌ No sheet mappings configured.")
        return

    found_team = None
    found_tab = None
    loop = asyncio.get_event_loop()
    try:
        async with ctx.channel.typing():
            for ch_id, m in managers_to_try:
                def _search_player(mgr=m):
                    all_data = mgr._call('get_all_values')
                    return mgr._find_existing_player(player_name, all_data)
                team = await loop.run_in_executor(None, _search_player)
                if team:
                    found_team = team
                    found_tab = _channel_sheet_map[ch_id]["tab"]
                    break
    except Exception as exc:
        await ctx.send(_friendly_sheet_error(exc))
        return

    if found_team:
        embed = discord.Embed(
            description=f"**{player_name}** is on **{found_team}**",
            color=discord.Color.green(),
        )
        if found_tab:
            embed.set_footer(text=f"Sheet: {found_tab}")
        await ctx.send(embed=embed)
    else:
        await ctx.send(f"**{player_name}** was not found on any team.")


def _fetch_adp_taken_names() -> set:
    """Names marked drafted (near-black cell background) on the shared ADP
    reference sheet. Same convention ATD Draft List Bot's _is_taken() uses —
    only a strong black/near-black fill counts, not colored highlight rows."""
    ws = connect_sheets(_ADP_TAB_NAME, _ADP_SPREADSHEET_ID)
    # MUST scope `ranges` to just this tab's narrow A:D block — omitting it
    # pulls full cell-by-cell formatting for every tab in the whole 30-tab
    # spreadsheet (confirmed: 24.5MB of JSON vs ~200KB scoped), which OOM-
    # killed the bot in production on the very first real request.
    meta = ws.spreadsheet.fetch_sheet_metadata(params={
        'ranges': [f"'{_ADP_TAB_NAME}'!A:D"],
        'fields': 'sheets(properties(sheetId),data(rowData(values(formattedValue,effectiveFormat.backgroundColor))))'
    })
    taken = set()
    for s in meta.get('sheets', []):
        if s['properties']['sheetId'] != ws.id:
            continue
        for row in s.get('data', [{}])[0].get('rowData', []):
            for cell in row.get('values', []):
                text = cell.get('formattedValue')
                if not text:
                    continue
                bg = cell.get('effectiveFormat', {}).get('backgroundColor', {})
                r, g, b = bg.get('red', 1.0), bg.get('green', 1.0), bg.get('blue', 1.0)
                if r < 0.2 and g < 0.2 and b < 0.2:
                    taken.add(text.strip().lower())
    return taken


_AVAILABLE_POSITION_LABELS = {
    'PG': 'Point guards',
    'SG': 'Shooting guards',
    'SF': 'Small forwards',
    'PF': 'Power forwards',
    'C': 'Centers',
}
_PLAYER_DRAFT_HISTORY = load_history()


def _available_embeds(pos: str, players: list[str], tab_name: str) -> list:
    """Build a compact draft board with a consistent hierarchy on every page."""
    per_page = 5
    embeds = []
    for start in range(0, len(players), per_page):
        chunk = players[start:start + per_page]
        rows = []
        for rank, name in enumerate(chunk, start=start + 1):
            adp = _PLAYER_ADP.get(name)
            adp_label = f'{adp:.1f}' if adp is not None else '—'
            rows.append(
                f'`{rank:02d}` **{discord.utils.escape_markdown(name)}** · ADP `{adp_label}`\n'
                f'Drafted **{_PLAYER_DRAFT_HISTORY["player_counts"].get(player_key(name), 0)}** '
                f'times in **{_PLAYER_DRAFT_HISTORY["total_drafts"]}** Drafts'
            )
        embed = discord.Embed(
            title=f'{_AVAILABLE_POSITION_LABELS[pos]} · {len(players)} available',
            description=(
                '\n\n'.join(rows)
            ),
            color=0x2DD4BF,
        )
        context = f' • {tab_name}' if tab_name else ''
        embed.set_footer(text=f'{start + 1}–{start + len(chunk)} of {len(players)} • ADP ↑{context}')
        embeds.append(embed)
    return embeds


class AvailablePlayersView(discord.ui.View):
    """Keep draft-board context intact while paging through available players."""

    def __init__(self, embeds: list):
        super().__init__(timeout=180)
        self.embeds = embeds
        self.page = 0
        self.message = None
        self._update_buttons()

    def _update_buttons(self):
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page == len(self.embeds) - 1
        self.page_btn.label = f'{self.page + 1} / {len(self.embeds)}'

    async def _turn_page(self, interaction: discord.Interaction, step: int):
        # Clamp stale clicks at either boundary.
        self.page = max(0, min(self.page + step, len(self.embeds) - 1))
        self._update_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.page], view=self)

    @discord.ui.button(label='Previous', emoji='◀', style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._turn_page(interaction, -1)

    @discord.ui.button(label='1 / 1', style=discord.ButtonStyle.secondary, disabled=True)
    async def page_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        pass

    @discord.ui.button(label='Next', emoji='▶', style=discord.ButtonStyle.primary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._turn_page(interaction, 1)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


@bot.command(name='available')
async def cmd_available(ctx, *, position: str):
    """Show undrafted players at a position. Usage: !available PG"""
    pos = position.upper().strip()
    if pos not in POSITION_OFFSETS:
        await ctx.send(f"❌ Invalid position. Use one of: PG, SG, SF, PF, C")
        return

    # Get all players that can play this position
    candidates = []
    for name, positions_str in PLAYER_POSITIONS.items():
        player_positions = [p.strip().upper() for p in positions_str.split('/')]
        if pos in player_positions:
            candidates.append(name)

    if not candidates:
        await ctx.send(f"No players found for position **{pos}**.")
        return

    # Use this channel's sheet, or fall back to the first available mapping
    manager = await _get_manager_async(ctx.channel.id)
    tab_name = _channel_sheet_map.get(ctx.channel.id, {}).get("tab", "")
    if not manager:
        for ch_id in _channel_sheet_map:
            manager = await _get_manager_async(ch_id)
            if manager:
                tab_name = _channel_sheet_map[ch_id]["tab"]
                break
    if not manager:
        await ctx.send("❌ No sheet mappings configured.")
        return

    # Find team headers and collect player names from their 10 roster rows
    drafted = set()
    known_teams_lower = {v.lower() for v in EMOJI_TEAM_MAP.values()}
    conference = manager._conference_teams()
    if conference is not None:
        known_teams_lower &= conference
    loop = asyncio.get_event_loop()
    try:
        async with ctx.channel.typing():
            def _fetch_drafted():
                all_data = manager._call('get_all_values')
                result = set()
                for row_idx, row in enumerate(all_data):
                    for col_idx, cell in enumerate(row):
                        if cell.strip().lower() in known_teams_lower:
                            for offset in range(1, 11):
                                r = row_idx + offset
                                if r < len(all_data):
                                    player_row = all_data[r]
                                    name = player_row[col_idx].strip() if col_idx < len(player_row) else ""
                                    if name:
                                        result.add(name)
                return result
            drafted = await loop.run_in_executor(None, _fetch_drafted)
    except Exception as exc:
        await ctx.send(_friendly_sheet_error(exc))
        return

    # Second source: the shared ADP sheet's own taken-marking. Best-effort —
    # a failure here shouldn't block the command, just fall back to the team
    # sheet alone (same resilience Draft List Bot's dual-source check has).
    try:
        adp_taken = (await loop.run_in_executor(None, _fetch_adp_taken_names)
                     if conference is None else set())
    except Exception as exc:
        print(f"[available] ADP sheet check failed, continuing with team sheet only: {exc}")
        adp_taken = set()

    # Match candidates against drafted names (case-insensitive) — taken if
    # EITHER source says so.
    drafted_lower = {n.lower() for n in drafted} | adp_taken
    candidates_lower = {name: name.lower() for name in candidates}

    undrafted = [name for name in candidates if candidates_lower[name] not in drafted_lower]

    if not undrafted:
        await ctx.send(f"All **{pos}** players have been drafted.")
        return

    # Sort by ADP (lower = better)
    undrafted.sort(key=lambda n: _PLAYER_ADP.get(n, 9999))

    embeds = _available_embeds(pos, undrafted, tab_name)

    if len(embeds) == 1:
        await ctx.send(embed=embeds[0])
    else:
        view = AvailablePlayersView(embeds)
        view.message = await ctx.send(embed=embeds[0], view=view)




# ── !matchup ────────────────────────────────────────────────────────────────

_EXPORT_SCOPE = [
    'https://spreadsheets.google.com/feeds',
    'https://www.googleapis.com/auth/spreadsheets',
    'https://www.googleapis.com/auth/drive',
]


def _get_export_token() -> str:
    """Fresh OAuth access token for the service account, used to call Sheets'
    authenticated range-export endpoint (works with normal file sharing —
    no 'Publish to web' required, unlike /pubhtml)."""
    creds = ServiceAccountCredentials.from_json_keyfile_name(SERVICE_ACCOUNT_FILE, _EXPORT_SCOPE)
    return creds.get_access_token().access_token


def _trim_export_fringe(img: "Image.Image") -> "Image.Image":
    """Remove the thin white-blended raster edge of a solid cell fill.

    A black cell edge can rasterize as grey (171, 171, 171), which is dark
    enough to survive whitespace cropping. Compare each almost-uniform
    outer line with the next one, rather than raising the crop threshold
    and losing pale team backgrounds or lettering.
    """
    def solid_colour(line):
        colours = line.getcolors(maxcolors=16)
        if not colours:
            return None
        count, colour = max(colours)
        return colour if count >= line.width * line.height * 0.98 else None

    for edge in ('top', 'bottom', 'left', 'right'):
        for _ in range(3):
            w, h = img.size
            if min(w, h) < 3:
                break
            boxes = {
                'top': ((0, 0, w, 1), (0, 1, w, 2), (0, 1, w, h)),
                'bottom': ((0, h - 1, w, h), (0, h - 2, w, h - 1), (0, 0, w, h - 1)),
                'left': ((0, 0, 1, h), (1, 0, 2, h), (1, 0, w, h)),
                'right': ((w - 1, 0, w, h), (w - 2, 0, w - 1, h), (0, 0, w - 1, h)),
            }
            outer_box, inner_box, crop_box = boxes[edge]
            outer = solid_colour(img.crop(outer_box))
            inner = solid_colour(img.crop(inner_box))
            if outer is None or inner is None:
                break
            # White blended with a solid fill is lighter in every channel.
            if not (all(a >= b for a, b in zip(outer, inner))
                    and max(a - b for a, b in zip(outer, inner)) > 4):
                break
            img = img.crop(crop_box)

    # Sheets can also include 1-4 pixels from the adjacent team's cells.
    # Those vary with the neighbour's text, so the uniform-line test above
    # cannot identify them. Only trim to two consecutive columns matching
    # the opposite solid edge; never crop into the target team's lettering.
    for edge in ('right', 'left'):
        w, h = img.size
        if w < 12:
            continue
        opposite_x = 0 if edge == 'right' else w - 1
        fill = solid_colour(img.crop((opposite_x, 0, opposite_x + 1, h)))
        if fill is None or min(fill) > 245:
            continue
        outer_x = w - 1 if edge == 'right' else 0
        if solid_colour(img.crop((outer_x, 0, outer_x + 1, h))) == fill:
            continue
        for trim in range(1, 5):
            x = w - trim - 1 if edge == 'right' else trim
            inner_x = x - 1 if edge == 'right' else x + 1
            if (solid_colour(img.crop((x, 0, x + 1, h))) == fill
                    and solid_colour(img.crop((inner_x, 0, inner_x + 1, h))) == fill):
                img = img.crop((0, 0, w - trim, h) if edge == 'right' else (trim, 0, w, h))
                break
    return img


def _autocrop_whitespace(img: "Image.Image", threshold: int = 8) -> "Image.Image":
    """Trim white PDF margins and raster fringe without adding a border."""
    rgb = img.convert("RGB")
    bg = Image.new("RGB", rgb.size, (255, 255, 255))
    red, green, blue = ImageChops.difference(rgb, bg).split()
    diff = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = diff.point(lambda p: 255 if p > threshold else 0)
    bbox = mask.getbbox()
    return _trim_export_fringe(rgb.crop(bbox)) if bbox else img


def _export_team_range_png(spreadsheet_id: str, gid: int, a1_range: str, token: str) -> "Image.Image":
    """Export a specific cell range from the LIVE Google Sheet as an actual
    rendered image — via Sheets' authenticated PDF export (real cells, real
    colours/fonts/borders, not a reconstruction) rasterized with PyMuPDF."""
    resp = requests.get(
        f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export",
        params={
            "format": "pdf",
            "gid": gid,
            "range": a1_range,
            "size": "A4",
            "portrait": "true",
            "fitw": "true",
            "gridlines": "false",
            "printtitle": "false",
            "sheetnames": "false",
            "pagenum": "false",
            "fzr": "false",
        },
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    resp.raise_for_status()
    doc = fitz.open(stream=resp.content, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=200)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()
    return _autocrop_whitespace(img)


def _compose_matchup_image(img1: "Image.Image", img2: "Image.Image") -> bytes:
    """Place two cropped team screenshots side by side.

    The two ranges are exported independently and can come out at different
    pixel heights even covering the same 11 rows — not an export-scaling
    artifact (confirmed: happens identically with or without fit-to-width),
    but because the underlying row heights genuinely differ between parts of
    the sheet. Padding the shorter one with white just left a blank gap at
    the bottom of that team's table, so instead it's scaled up proportionally
    (both dimensions together, so text doesn't stretch/squash) to match the
    taller one's height — same row count, same visual size, no gap."""
    h = max(img1.height, img2.height)

    def _match_height(img):
        if img.height == h:
            return img
        scale = h / img.height
        new_w = max(1, round(img.width * scale))
        return img.resize((new_w, h), Image.LANCZOS)

    img1, img2 = _match_height(img1), _match_height(img2)
    combined = Image.new("RGB", (img1.width + img2.width, h), (255, 255, 255))
    combined.paste(img1, (0, 0))
    combined.paste(img2, (img1.width, 0))

    buf = io.BytesIO()
    combined.save(buf, format="PNG")
    return buf.getvalue()


def _resolve_team_name_from_emoji(token: str):
    """Resolve a single emoji (custom or unicode) or team-name token to a sheet
    team name. Mirrors the resolution chain used by !roster. Returns
    (team_name, emoji_match_or_None)."""
    emoji_match = _CUSTOM_EMOJI_RE.search(token)
    team_name = None
    if emoji_match:
        lookup = emoji_match.group(1)
    else:
        for char, tname in UNICODE_EMOJI_MAP.items():
            if char in token:
                team_name = tname
                break
        lookup = token.strip()

    if not team_name:
        team_name = EMOJI_TEAM_MAP.get(lookup)
    if not team_name:
        lookup_lower = lookup.lower()
        for ename, tname in EMOJI_TEAM_MAP.items():
            if ename.lower() == lookup_lower:
                team_name = tname
                break
    if not team_name:
        for tname in set(EMOJI_TEAM_MAP.values()):
            if tname.lower() == lookup.lower():
                team_name = tname
                break
    # Deliberately no "lookup is a substring of some team name" fallback
    # here — an emoji's internal Discord name only needs to coincidentally
    # contain a short fragment of an unrelated team name (e.g. an emoji
    # named "kyrie" matching inside "Golden State Valkyries") to silently
    # resolve to the wrong team entirely. Better to fail clearly below than
    # guess wrong.
    if not team_name:
        team_name = lookup
    return team_name, emoji_match


@bot.command(name='matchup')
async def cmd_matchup(ctx, *, args: str = ''):
    """Post a real screenshot of two teams' cells from the Google Sheet, side
    by side. Usage: !matchup <emoji1> <emoji2> (uses this channel's mapped
    sheet) or !matchup ATD <num> <emoji1> <emoji2> (works from ANY channel,
    by tab name, so it doesn't need this channel to be sheet-mapped)."""
    m = re.match(r'(?i)^ATD\s*(\d+)\s+(\S+)\s+(\S+)\s*$', args.strip())
    if m:
        draft_num = m.group(1)
        team1_raw, team2_raw = m.group(2), m.group(3)

        # Resolve the draft number to a tracked channel via its tab name
        # (e.g. "ATD 108") instead of requiring this exact channel to be
        # mapped — this is what makes the command usable from anywhere.
        target = f"ATD {draft_num}".upper()
        lookup_channel_id = next(
            (ch_id for ch_id, entry in _channel_sheet_map.items()
             if entry.get("tab", "").upper().startswith(target)),
            None,
        )
        if lookup_channel_id is None:
            await ctx.send(f"❌ No tracked sheet found for **ATD {draft_num}**.")
            return
    else:
        parts = args.split()
        if len(parts) != 2:
            await ctx.send(
                "❌ Usage: `!matchup <team1 emoji> <team2 emoji>` "
                "or `!matchup ATD <num> <team1 emoji> <team2 emoji>` (any channel)"
            )
            return
        team1_raw, team2_raw = parts

        # Only ever search the sheet this channel is actually configured for —
        # a fallback that tried every other channel's sheet used to let this
        # silently return a team from a completely different tab/draft than the
        # one being asked about. Threads have their own channel id though, so a
        # thread under a mapped channel would otherwise never match — fall back
        # to the parent channel's id for threads under 934054851485270016.
        lookup_channel_id = ctx.channel.id
        if isinstance(ctx.channel, discord.Thread) and ctx.channel.parent_id == 934054851485270016:
            lookup_channel_id = ctx.channel.parent_id

    team1_name, _ = _resolve_team_name_from_emoji(team1_raw)
    team2_name, _ = _resolve_team_name_from_emoji(team2_raw)

    manager = await _get_manager_async(lookup_channel_id)
    if manager is None:
        await ctx.send(
            "❌ No sheet mapping configured for this channel. Use `!addchannel` or `!setsheet` first, "
            "or specify the draft directly: `!matchup ATD <num> <emoji1> <emoji2>`."
        )
        return

    loop = asyncio.get_event_loop()

    async def _locate(team_name):
        row, col = await loop.run_in_executor(None, manager.find_team_position, team_name)
        if row:
            return manager, row, col
        return None, f"Team **{team_name}** was not found in this channel's sheet.", None

    try:
        async with ctx.channel.typing():
            mgr1, row1, col1 = await _locate(team1_name)
            mgr2, row2, col2 = await _locate(team2_name)
    except Exception as exc:
        await ctx.send(_friendly_sheet_error(exc))
        return

    if mgr1 is None:
        await ctx.send(f"❌ {row1}")
        return
    if mgr2 is None:
        await ctx.send(f"❌ {row2}")
        return

    try:
        async with ctx.channel.typing():
            token = await loop.run_in_executor(None, _get_export_token)

            sid1, gid1, rng1 = mgr1.get_matchup_range(row1, col1)
            sid2, gid2, rng2 = mgr2.get_matchup_range(row2, col2)

            img1 = await loop.run_in_executor(None, _export_team_range_png, sid1, gid1, rng1, token)
            img2 = await loop.run_in_executor(None, _export_team_range_png, sid2, gid2, rng2, token)

            image_bytes = await loop.run_in_executor(None, _compose_matchup_image, img1, img2)
    except Exception as exc:
        print(f"[matchup] Export failed: {exc}")
        await ctx.send(_friendly_sheet_error(exc))
        return

    file = discord.File(io.BytesIO(image_bytes), filename="matchup.png")
    await ctx.send(content=f"**{team1_name} vs {team2_name}**", file=file)


@bot.command(name='showgms')
async def cmd_showgms(ctx, setting: str = ''):
    """Owner-only GM visibility for this channel's spreadsheet/tab."""
    if ctx.author.id != _DEV_SWAP_USER_ID:
        await ctx.send('Only the bot owner can use `!showgms`.')
        return
    if setting.lower() not in ('', 'on', 'off'):
        await ctx.send(_command_input_error(ctx, invalid=True))
        return
    entry = _channel_sheet_map.get(ctx.channel.id)
    key = budget_rules.draft_key(entry)
    if key is None:
        await ctx.send('Run `!showgms on` or `!showgms off` in a channel mapped to the intended draft sheet.')
        return
    cfg = _load_config()
    rules = cfg.setdefault('show_gms', {})
    if setting:
        rules[key] = setting.lower() == 'on'
        _save_config(cfg)
    state = 'shown' if rules.get(key) is True else 'hidden'
    await ctx.send(f"GM names are **{state}** for **{entry['tab']}** on `!roster` and `!teamshot`.")


def _teamshot_caption(team_name, channel_id):
    caption = f'**{team_name}**'
    key = budget_rules.draft_key(_channel_sheet_map.get(channel_id))
    if key is not None and _load_config().get('show_gms', {}).get(key) is True:
        owners = [f'<@{uid}>' for uid, team in _owners_for_channel(channel_id).items() if team == team_name and str(uid).isdigit()]
        caption += '\n**GM:** '+(' / '.join(owners) if owners else 'Unassigned')
    return caption


@bot.command(name='teamshot', aliases=['roster'])
async def cmd_teamshot(ctx, *, args: str = ''):
    """!teamshot <emoji> — screenshot the current ATD; older drafts use Win Bot !team."""
    m = re.match(r'(?i)^ATD\s*(\d+)(?:\s+(.+))?$', args.strip())
    if m:
        team_query = (m.group(2) or '<team name>').replace('`', '')
        await ctx.send(
            f"For older ATDs, use **ATD Win Bot**: `!team ATD {m.group(1)} {team_query}`.\n"
            "`!teamshot <team emoji>` is for the **current ATD**.",
            allowed_mentions=discord.AllowedMentions.none())
        return
    parts = args.split()
    if len(parts) != 1:
        await ctx.send(
            "❌ Current ATD: `!teamshot <team emoji>`.\n"
            "Older ATDs: use ATD Win Bot’s `!team ATD <number> <team name>`."
        )
        return
    team_raw = parts[0]

    lookup_channel_id = ctx.channel.id
    if isinstance(ctx.channel, discord.Thread) and ctx.channel.parent_id == 934054851485270016:
        lookup_channel_id = ctx.channel.parent_id

    team_name, _ = _resolve_team_name_from_emoji(team_raw)

    manager = await _get_manager_async(lookup_channel_id)
    if manager is None:
        await ctx.send(
            "❌ The current ATD's roster sheet is not linked in this channel. "
            "Ask a commissioner to configure it with `!addchannel` or `!setsheet`.\n"
            "For an older ATD, use ATD Win Bot’s `!team ATD <number> <team name>`."
        )
        return

    loop = asyncio.get_event_loop()

    try:
        async with ctx.channel.typing():
            row, col = await loop.run_in_executor(None, manager.find_team_position, team_name)
            if not row:
                await ctx.send(f"❌ Team **{team_name}** was not found in this channel's sheet.")
                return

            token = await loop.run_in_executor(None, _get_export_token)
            sid, gid, rng = manager.get_matchup_range(row, col)
            img = await loop.run_in_executor(None, _export_team_range_png, sid, gid, rng, token)

            buf = io.BytesIO()
            img.save(buf, format="PNG")
            image_bytes = buf.getvalue()
    except Exception as exc:
        print(f"[teamshot] Export failed: {exc}")
        await ctx.send(_friendly_sheet_error(exc))
        return

    file = discord.File(io.BytesIO(image_bytes), filename="teamshot.png")
    await ctx.send(content=_teamshot_caption(team_name, lookup_channel_id), file=file,
                   allowed_mentions=discord.AllowedMentions.none())


class HelpView(discord.ui.View):
    """Paginated view for !sheethelp."""

    def __init__(self, embeds: list):
        super().__init__(timeout=120)
        self.embeds = embeds
        self.page = 0
        self.message = None
        self._update_buttons()

    def _update_buttons(self):
        self.prev_btn.disabled = (self.page == 0)
        self.next_btn.disabled = (self.page == len(self.embeds) - 1)
        # Update footer to show current page
        self.embeds[self.page].set_footer(text=f"Page {self.page + 1} of {len(self.embeds)}")

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page -= 1
        self._update_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.page], view=self)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        self._update_buttons()
        await interaction.response.edit_message(embed=self.embeds[self.page], view=self)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


@bot.command(name='sheethelp')
async def cmd_sheethelp(ctx):
    """Detailed explanation of everything the bot does."""

    # ── Embed 1: Message format ───────────────────────────────────────────────
    e1 = discord.Embed(
        title="ATD Team Sheet Bot — Full Guide (1/4)",
        description="How to post a pick in this channel.",
        color=discord.Color.blue(),
    )
    e1.add_field(
        name="Message format",
        value=(
            "```[pick#.] <team emoji> [year] Player Name [year] [$price] [POS | Bench POS]```\n"
            "Every part except the **team emoji** and **player name** is optional.\n"
            "The pick number at the start (e.g. `24.`) is ignored automatically."
        ),
        inline=False,
    )
    e1.add_field(
        name="Examples",
        value=(
            "`24. <:Warriors:123> Draymond Green 2015-16`\n"
            "`<:Spurs:456> 2002-03 Tim Duncan $0`\n"
            "`61. <:MIL:789> 91-92 Dennis Rodman ($3) PF`\n"
            "`<:GSW:123> Klay Thompson 2016-17 Bench SG`"
        ),
        inline=False,
    )
    e1.add_field(
        name="Team emoji",
        value=(
            "Use your server's **custom team emoji** — it tells the bot which team to update.\n"
            "To find an emoji's exact name, type `\\:YourEmoji:` in Discord.\n"
            "The bot maps emoji names → team names via `emoji_map.py`."
        ),
        inline=False,
    )
    e1.add_field(
        name="Year",
        value=(
            "Accepts `2015-16` or short form `91-92` (auto-expanded to `1991-92`).\n"
            "Years 46–99 → 1946–1999 | Years 00–45 → 2000–2045.\n"
            "Year can appear **before or after** the player name."
        ),
        inline=False,
    )
    e1.add_field(
        name="Price",
        value=(
            "Accepts `$26`, `($3)`, or `$ 3`. Written to the sheet alongside the player.\n"
            "Omit it entirely if your draft doesn't use prices."
        ),
        inline=False,
    )

    # ── Embed 2: Position logic ───────────────────────────────────────────────
    e2 = discord.Embed(
        title="ATD Team Sheet Bot — Full Guide (2/4)",
        description="How positions and sheet rows work.",
        color=discord.Color.blue(),
    )
    e2.add_field(
        name="Sheet layout (per team)",
        value=(
            "Each team occupies **11 rows** in the sheet:\n"
            "```"
            "Row +0  Team Name\n"
            "Row +1  Starting PG\n"
            "Row +2  Starting SG\n"
            "Row +3  Starting SF\n"
            "Row +4  Starting PF\n"
            "Row +5  Starting C\n"
            "Row +6  Bench PG\n"
            "Row +7  Bench SG\n"
            "Row +8  Bench SF\n"
            "Row +9  Bench PF\n"
            "Row +10 Bench C"
            "```"
            "Teams can be placed **anywhere** in the sheet — the bot scans every cell."
        ),
        inline=False,
    )
    e2.add_field(
        name="Auto-detected position",
        value=(
            "The bot looks up the player in `player_positions.py` (300+ players).\n"
            "Players can have multiple positions, e.g. LeBron is `PF/SF`."
        ),
        inline=False,
    )
    e2.add_field(
        name="Slot fill order (default)",
        value=(
            "For a player with positions `PF/SF`, the bot tries in this order:\n"
            "1. PF Starter → 2. SF Starter → 3. PF Bench → 4. SF Bench\n\n"
            "**All starters are tried before any bench slot.**"
        ),
        inline=False,
    )
    e2.add_field(
        name="Position overrides",
        value=(
            "`PF` at end → force PF slot (still tries starter first, then bench)\n"
            "`Bench PF` at end → force **bench PF slot only**, skip all starters\n"
            "`Bench` alone → force bench for auto-detected position(s)\n\n"
            "If a player's position is unknown, you **must** add a position override, "
            "or add them to `player_positions.py`."
        ),
        inline=False,
    )

    # ── Embed 3: Duplicate check + undo ──────────────────────────────────────
    e3 = discord.Embed(
        title="ATD Team Sheet Bot — Full Guide (3/4)",
        description="Duplicate detection, undo, and error messages.",
        color=discord.Color.blue(),
    )
    e3.add_field(
        name="Duplicate detection",
        value=(
            "Before writing, the bot scans the **entire sheet** for the player's name.\n"
            "If found, the pick is rejected with a message naming the team they're already on.\n"
            "Each player can only appear on one team."
        ),
        inline=False,
    )
    e3.add_field(
        name="Undo",
        value=(
            "`!sheetundo` — Removes the last successfully added player from the sheet.\n"
            "Can be used multiple times to step back through picks one by one.\n"
            "Undo is **per channel** — each channel has its own undo history.\n"
            "Undo history is saved to disk and survives bot restarts."
        ),
        inline=False,
    )
    e3.add_field(
        name="Common error messages",
        value=(
            "❌ *No team emoji found* — Your message didn't include a custom team emoji.\n"
            "❌ *Unrecognised emoji :X:* — Add it to `emoji_map.py`.\n"
            "❌ *Team not found in sheet* — Team name in `emoji_map.py` doesn't match the sheet.\n"
            "❌ *Position unknown* — Player not in `player_positions.py`; add a position override.\n"
            "❌ *Already on [team]* — Duplicate pick; player is already on another team.\n"
            "❌ *No open slots* — All matching position slots for this team are filled."
        ),
        inline=False,
    )
    e3.add_field(
        name="Connection drops",
        value=(
            "If the Google Sheets connection drops mid-pick, the bot automatically "
            "reconnects and retries up to 3 times. You'll see `[Sheets] Error — reconnecting…` "
            "in the terminal. The pick succeeds silently from Discord's perspective."
        ),
        inline=False,
    )

    # ── Embed 4: Commands reference ───────────────────────────────────────────
    e4 = discord.Embed(
        title="ATD Team Sheet Bot — Full Guide (4/4)",
        description="All available commands.",
        color=discord.Color.blue(),
    )
    e4.add_field(
        name="Commands",
        value=(
            "`!sheethelp` — This guide\n"
            "`!sheetinfo` — Quick-reference summary\n"
            "`!teams` — List all emoji → team mappings currently configured\n"
            "`!roster <emoji>` / `!teamshot <emoji>` — View a team's current roster from the sheet\n"
            "`!find <player>` — Check if a player has been drafted and which team\n"
            "`!draftmatrix` — Build a Drafter × Player pick-count matrix in the sheet\n"
            "`!sheetundo` — Undo the last player addition in this channel\n"
            "`!reload` — Force-reconnect this channel to Google Sheets\n"
            "`!setsheet <Tab Name>` — Map this channel to a worksheet tab\n"
            "`!setsheetall <Tab Name>` — Map EVERY mapped channel to a worksheet tab at once\n"
            "`!addchannel #channel <Tab Name>` — Map another channel to a worksheet tab\n"
            "`!removechannel #channel` — Remove a channel's sheet mapping\n"
            "`!setbudget <amount>` — Set the per-team budget shown on !roster, across all channels\n"
            "`!risingbudget on|off|status` — Enable/disable Rising Budget Flux for this sheet/tab (default off)\n"
            "`!channels` — List all channel → sheet mappings"
        ),
        inline=False,
    )
    e4.add_field(
        name="Config files (for admins)",
        value=(
            "`emoji_map.py` — Maps custom emoji names to team names in the sheet.\n"
            "`player_positions.py` — Stores each player's position(s) in priority order.\n"
            "`.env` — Discord token, channel ID, spreadsheet ID, worksheet name."
        ),
        inline=False,
    )

    view = HelpView([e1, e2, e3, e4])
    view.message = await ctx.send(embed=e1, view=view)


@bot.command(name='sheetinfo')
async def cmd_help(ctx):
    """Show usage instructions."""
    embed = discord.Embed(
        title="ATD Team Sheet Bot",
        color=discord.Color.blue(),
    )
    embed.add_field(
        name="Adding a player",
        value=(
            "Post in a configured channel (no command prefix needed):\n"
            "```[pick#.] <team emoji> [year] Player Name [year] [$price] [POS]```\n"
            "**Examples:**\n"
            "`61. :MIL: 91-92 Dennis Rodman ($3)`\n"
            "`<:WAS:123> James Harden 2019-20 $26`\n"
            "`<:TOR:456> Kawhi Leonard 2018-19`\n\n"
            "**Year** can appear before or after the player name.\n"
            "**Price** is optional (`$26` or `($3)`).\n"
            "**Position** is auto-detected. Add `PG`/`SG`/`SF`/`PF`/`C` to override.\n"
            "Add `Bench PF` to force bench slot for that position. Add `Bench` alone to force bench (auto-detect pos)."
        ),
        inline=False,
    )
    embed.add_field(
        name="Commands",
        value=(
            "`!teams` — List all emoji → team mappings\n"
            "`!roster <emoji>` / `!teamshot <emoji>` — View a team's current roster\n"
            "`!find <player>` — Check if a player has been drafted\n"
            "`!draftmatrix` — Build drafter × player matrix in the sheet\n"
            "`!sheetundo` — Undo the last player addition in this channel\n"
            "`!reload` — Reconnect this channel to Google Sheets\n"
            "`!setsheet <Tab Name>` — Map this channel to a worksheet tab\n"
            "`!setsheetall <Tab Name>` — Map EVERY mapped channel to a worksheet tab at once\n"
            "`!addchannel #channel <Tab Name>` — Map another channel to a tab\n"
            "`!removechannel #channel` — Remove a channel mapping\n"
            "`!setbudget <amount>` — Set the per-team budget shown on !roster, across all channels\n"
            "`!channels` — Show all channel → sheet mappings\n"
            "`!sheetinfo` — This summary\n"
            "`!sheethelp` — Full guide with all details"
        ),
        inline=False,
    )
    await ctx.send(embed=embed)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        print("❌ DISCORD_TOKEN not set in .env")
    elif not SPREADSHEET_ID:
        print("❌ SPREADSHEET_ID not set in .env")
    else:
        print("🚀 Starting ATD Team Sheet Bot...")
        bot.run(DISCORD_TOKEN)
