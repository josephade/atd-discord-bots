import os
import re
import json
import logging

import discord
from discord import Intents
from dotenv import load_dotenv
import gspread
from google.oauth2.service_account import Credentials
from rapidfuzz import fuzz, process
from gspread.utils import rowcol_to_a1

# ----------------- logging -----------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("adp")

# ----------------- env -----------------
load_dotenv()

def need(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise SystemExit(f"Missing env: {name}")
    return v

SHEET_ID = need("GOOGLE_SHEET_ID")
WS_GID   = int(need("GOOGLE_WORKSHEET_GID"))

GOOGLE_CREDENTIALS_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON")
GOOGLE_CREDENTIALS_PATH = os.getenv("GOOGLE_CREDENTIALS_PATH", "service_account.json")

NAME_COL_LETTER = os.getenv("NAME_COLUMN", "A").upper()

# ===================== CHANNEL CONFIG =====================
# Supports any number of channel→column mappings.
# Set env vars as pairs: DISCORD_CHANNEL_ID_1 + ADP_COLUMN_1, then _2, _3, etc.
# Only pairs where both vars are set are registered.

DISCORD_TOKEN = need("DISCORD_TOKEN")
PRICE_REQUIRED_CHANNEL_IDS = {
    int(x) for x in os.getenv('PRICE_REQUIRED_CHANNEL_IDS', '').split(',') if x.strip()
}
PICK_PRICE_RE = re.compile(
    r'\(?([-−]?\$\s*[-−]?\d+(?:\.\d+)?)\)?'
    r'|\(([-−]?\d+(?:\.\d+)?)\)'
    r'|(?<![\w.])([-−]?\d+(?:\.\d+)?)\$'
)

channel_to_col_letter: dict[int, str] = {}
n = 1
while True:
    ch_env = os.getenv(f"DISCORD_CHANNEL_ID_{n}")
    col_env = os.getenv(f"ADP_COLUMN_{n}")
    if not ch_env or not col_env:
        break
    channel_to_col_letter[int(ch_env)] = col_env.upper()
    n += 1

if not channel_to_col_letter:
    raise SystemExit("No channel→column mappings configured. Set DISCORD_CHANNEL_ID_1 and ADP_COLUMN_1.")

def col_to_index(col_letter: str) -> int:
    idx = 0
    for c in col_letter:
        idx = idx * 26 + (ord(c) - 64)
    return idx

NAME_COL_INDEX = col_to_index(NAME_COL_LETTER)
channel_to_col_index = {ch: col_to_index(col) for ch, col in channel_to_col_letter.items()}

# ----------------- google sheets -----------------
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

if GOOGLE_CREDENTIALS_JSON:
    creds = Credentials.from_service_account_info(json.loads(GOOGLE_CREDENTIALS_JSON), scopes=SCOPES)
else:
    creds = Credentials.from_service_account_file(GOOGLE_CREDENTIALS_PATH, scopes=SCOPES)

gc = gspread.authorize(creds)
sh = gc.open_by_key(SHEET_ID)
ws = sh.get_worksheet_by_id(WS_GID)

# ----------------- normalization -----------------
NONLETTER_RE = re.compile(r"[^A-Za-z\s]")
WHITESPACE_RE = re.compile(r"\s+")

def clean(s: str) -> str:
    return WHITESPACE_RE.sub(" ", NONLETTER_RE.sub(" ", s)).strip().lower()

def load_players():
    col_vals = ws.col_values(NAME_COL_INDEX)
    names, name_to_row = [], {}
    for i, v in enumerate(col_vals, start=1):
        if v.strip():
            names.append(v)
            name_to_row[v] = i
    key_map = {clean(n): n for n in names}
    return names, name_to_row, key_map

NAMES, NAME_TO_ROW, KEY_TO_ORIG = load_players()

# ----------------- parsing -----------------
LEADING_PICK_RE = re.compile(r"^\s*(\d+)\s*[).:-]?\s*")

def try_parse_picknum(text):
    m = LEADING_PICK_RE.match(text)
    return int(m.group(1)) if m else None

def find_best_match(text):
    cleaned = clean(LEADING_PICK_RE.sub("", text))
    if not cleaned:
        return None

    if cleaned in KEY_TO_ORIG:
        name = KEY_TO_ORIG[cleaned]
        return name, NAME_TO_ROW[name], 100

    hit = process.extractOne(cleaned, KEY_TO_ORIG.keys(), scorer=fuzz.token_set_ratio)
    if hit and hit[1] >= 85:
        name = KEY_TO_ORIG[hit[0]]
        return name, NAME_TO_ROW[name], hit[1]

    return None

# ----------------- discord -----------------
intents = Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

@client.event
async def on_ready():
    log.info(f"Logged in as {client.user}")

@client.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    col_index = channel_to_col_index.get(message.channel.id)
    if not col_index:
        return

    raw = message.content.strip()
    log.info(f"[MSG] channel={message.channel.id} content={raw!r}")

    if raw.startswith('!'):
        return

    pick_num = try_parse_picknum(raw)

    if pick_num is None:
        await message.add_reaction("❓")
        return

    # Do not track picks Timer Bot rejects for omitting a budget price.
    # $0, negative prices and prices inside brackets remain valid.
    if message.channel.id in PRICE_REQUIRED_CHANNEL_IDS and not PICK_PRICE_RE.search(raw):
        return

    match = find_best_match(raw)
    if not match:
        await message.add_reaction("❓")
        return

    name, row, score = match
    cell = rowcol_to_a1(row, col_index)

    try:
        existing = ws.acell(cell).value
    except Exception as e:
        log.error(f"[SHEETS READ ERROR] {e}")
        await message.add_reaction("❓")
        return

    if existing:
        await message.add_reaction("❌")
        await message.reply(
            f"**{name}** has already been picked and tracked at pick **{existing}**."
        )
        log.info(f"[DUPLICATE] {name} already picked at {existing}")
        return

    try:
        ws.update(cell, [[pick_num]])
    except Exception as e:
        log.error(f"[SHEETS WRITE ERROR] {e}")
        await message.add_reaction("❓")
        return

    await message.add_reaction("✅")
    log.info(f"[UPDATE] {name} → pick {pick_num}")

if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
