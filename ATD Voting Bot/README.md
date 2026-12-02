# ATD Voting Bot

Keep posting the same Google Form in announcements. Each new response becomes a
personal tier-list PNG sent by Discord DM. Team voting reports are available on
demand; the bot never writes to the response Sheet.

## Local setup

Run this bot in the foreground of your terminal only. Do not start hidden or
detached background processes. From the workspace root in PowerShell:

```powershell
Set-Location 'ATD Voting Bot'
.\.venv\Scripts\python.exe -u bot.py
```

Keep that terminal open while collecting votes. Press Ctrl+C to stop the bot;
closing the terminal also stops it. Do not automatically restart it in the background.

Use Python 3.11 or later. From this directory, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set the bot token and ATD server ID in `.env`. In the Discord Developer Portal,
enable **Server Members Intent** and **Message Content Intent**. Invite this bot
to the server with View Channels, Send Messages, and Attach Files permissions.
Use a private commissioner channel for `ADMIN_CHANNEL_ID` if desired.

Place your Google service account file at `service_account.json`, or set
`SERVICE_ACCOUNT_FILE` to its local path. `GOOGLE_SERVICE_ACCOUNT_JSON` is also
supported. Share the response spreadsheet with the service account as **Viewer**
and enable the Google Sheets API in its Google Cloud project. Credentials must not
be committed.

The response header must contain `Timestamp` (or `Tidsmerke`), `Enter Discord Name`,
and team columns such as `[Denver Nuggets]` or `Rate teams [Denver Nuggets]`.
Set `NAME_COLUMN` if the form uses another exact question title. Ratings may be
`Tier 1` or `1`. Copied tables, summaries, and derived columns are ignored.

## Test locally before deployment

Offline preview (no Google or Discord connection):

```powershell
.\.venv\Scripts\python.exe bot.py --preview "C:\Users\josep\Downloads\ATD 106 Seeding (Responses) - Skjemasvar 1.csv" --draft 106 --tiers 12
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

For a connected test, use a **copy of the voting form and its response Sheet**,
leaving `DRY_RUN=true` initially. Start `python bot.py`, then register that Sheet:

```text
!votetrack 112 https://docs.google.com/spreadsheets/d/SHEET_ID/edit#gid=TAB_ID 10
```

Link URLs without `gid` use the first tab, validate its response headers, and save
that tab's actual ID. For another tab, copy its URL with `gid` included.

Registration marks existing ballots historical without sending them. Submit a
new vote using your Discord name. Within the polling interval, the preview should
appear in `state/previews/`; the log shows the matched member ID. Check the image
and recipient. Add an alias if your form name differs from your Discord name:

```text
!votealias @Soapz Soapz
```

Exact case-insensitive username, global name, nickname, or saved alias matches are
supported; no fuzzy matches. Duplicate matches remain unmatched until mapped.
Explicit Discord IDs/mentions are also accepted. A typed form name is not proof
of identity; anyone can enter someone else's name. Use this for ordinary tier-list
receipts, not verified anonymous voting or authentication.

Stop the bot, set `DRY_RUN=false`, and restart **with the same state directory**
when ready for a real local DM test. Dry-run pending ballots are still eligible
for delivery (up to five minutes after their last preview). Test a restart after
delivery to confirm it does not resend. Test closed DMs and retry with
`!voteretry 112` once DMs are enabled. No deployment is included.

## Commands and delivery behavior

Voter commands (`!mytierlist`, `!tierlist`, and `!votehelp`) are available in ATD channels
`934052158532378634`, `1471629828208988314`, `934054851485270016`, and `1533242104304631969`, or in DMs. Commissioner commands
remain available throughout the configured ATD server.

To import an old draft for on-demand receipts without watching it or sending DMs:

```powershell
.\.venv\Scripts\python.exe import_history.py 111 "https://docs.google.com/spreadsheets/d/SHEET_ID/edit#gid=TAB_ID" --tiers 10
```

Imports validate the original ballots and save them as historical with polling
disabled. Existing draft registrations are left untouched. Voters can then use
`!mytierlist 111`; commissioners can check names with `!votematches 111`.

- `!votestatus`: counts by draft and delivery status.
- `!tierlist [draft] <team emoji or name>`: show the team's tier distribution,
  average, median and every voter's selection on one full-resolution PNG.
  The report uses the team's logo and colours, groups names by tier, and highlights
  standout votes. No pagination or page buttons. Server team emojis provide logos
  (including college/historic teams), with ESPN NBA logos as a fallback.
  Typed `:lakers:`, Discord custom emojis, full names and NBA abbreviations work.
  The default is the highest numbered active draft (currently 113).
  Use `!tierlist 113 :PORF:` or test historical data with `!tierlist 112 :celtics:`
  (Lakers are not on the 112 ballot). The draft goes before the team.
  Each report reads the current linked Google Form response sheet. Deleted rows and
  superseded selections are excluded from the voters, distribution, averages and
  standout calculation. Archived delivery records are never merged into reports.
  If Google cannot be read, the command shows an error instead of old votes.
  Reports do not change delivery status, tracking or send DMs.
  The latest valid ballot per exact normalized name or resolved Discord identity is used.
  Standouts are votes outside Q1–Q3 by more than `max(2, 1.5 × IQR)` tiers,
  with at least five voters. Both unusually high and low ratings can be flagged.
  This is a robust consensus rule rather than distance from the average alone.
  Rerun the command for a fresh snapshot immediately, without waiting for the poll.
- `!votematches <draft>`: check every saved form name, including historical votes,
  and list names that need an alias. Rerun after adding aliases to confirm matches.
- `!voteissues <draft>`: list unmatched names, invalid ballots, and failed deliveries.
- `!votepause <draft>` / `!voteresume <draft>`: stop/resume watching a draft.
- `!votealias @member <form name>`: save an explicit recipient mapping.
- `!voteretry <draft>`: retry blocked, unmatched, or retryable deliveries.
- `!mytierlist [draft]` (aliases `!myvotes`, `!votesheet`): read the live response
  tab and return your latest matching submission where you run the command,
  including in DMs and for historical voters. Omit the draft for the latest active
  ATD. Exact names/aliases must match your own account. Deleted cached ballots
  are not returned; an incomplete newest ballot needs correcting first. If the
  sheet cannot be read, no stale copy is substituted. Explicit requests work in
  dry run too; historical records remain historical, without mass delivery.

Only one automatic receipt is sent per Discord user per ATD. Subsequent form
edits/revotes are recorded as `updated` without another DM. If several submissions
arrive between polls, only the latest current submission is eligible. A successful
manual request also prevents a later automatic duplicate. Receipt guards survive
restarts and backfill existing deliveries; uncertain sends stay protected from
automatic repeats. Voters can explicitly request another current copy anytime.

Commissioner commands require server Administrator or the `LeComissioner` role
in the configured server. A missing or invalid team rating prevents automatic
delivery; its record is marked `invalid`. Correcting a submitted ballot creates
a new saved revision, without another automatic receipt. Exact repeated submissions with identical timestamps,
names, and tiers are deduplicated. Different timestamps are separate submissions.
Keep the original response table first. A repeated Timestamp header marks the
start of a copied/formula table; everything after it is excluded from ballots
and receipts. For `!tierlist`, the second table supplies the calculated value
beside each voter, for example `Soapz(6.5)`. Values match the original form name
and team header, so reordered rows/columns and older copied timestamps work.
Duplicate names require an unambiguous timestamp match. Blank, invalid, or
unmatched values show as `(—)` rather than zero. Only voters retained in the
current original response table appear; tiers and averages still use original
tier selections. Standouts use the second-table calculated bracket values only:
at least five available numbers, with distance from the median greater than
max(5, 2.5 times the median absolute deviation). Missing values are excluded;
both unusually high and low values can be highlighted. Do not rearrange the original responses
into ranking tables.

SQLite stores tracked drafts, ballots, aliases, and delivery status under
`STATE_DIR`. Keep it on persistent storage and run only **one bot process** per
database. Transient Google failures are retried on the next poll. Unmatched names
are checked again every five minutes. Closed DMs require an explicit retry.

### Standings reveals (commissioners only)

- `!reveal 30`: prepare the 30th seed in the latest active registered ATD.
- `!reveal 113 29`: choose an ATD explicitly. The seed must exist in its final table.
- `!revealall` or `!revealall 113`: reveal every seed in descending order,
  using the actual team count (30 to 1, 32 to 1, or 29 to 1 for ATD 113).
  One private GM/anonymous choice applies to the entire run. Each team gets its
  own complete reveal and voting report, spaced at least 1.5 seconds apart.
  The run uses one live sheet snapshot, saves each successful result, and stops
  on a posting failure without automatic retries. Concurrent runs in the same
  channel are blocked. If interrupted, check the last posted seed and use
  `!reveal` for remaining individual seeds; restarting `!revealall` starts over.
- The bot DMs the commissioner **Reveal with GM**, **Keep GM anonymous**, and
  **Cancel** buttons. Nothing is publicly revealed until a choice is made;
  the prompt expires in three minutes. DMs must be enabled.
- The public post includes the team logo/name, rounded win-loss record, and the
  same complete team voting PNG as `!tierlist`. Anonymous reveals omit GM names,
  mentions, and personal comparisons, and blur the voter names in the attached
  report (including standouts). The blur uses neutral placeholders, so the PNG
  contains no original voter names. Revealed reports show the original names.
  Revealed GMs receive a ping; roles and everyone mentions remain disabled.
  The channel's DM reminder is deleted after a choice or cancellation.
- Both reveal modes add an NBA historical comparison using the displayed
  rounded record: a challenge for losing teams, encouragement around .500, and elite
  praise at 50+ wins. Exact win-loss matches take priority. Unmatched records
  explicitly say "Closest historical comparison" and show the real NBA record.
  Historical team-seasons and reactions are distinct across the draft. Assignments
  use all standings for consistent individual and bulk reveals; if unused exact
  matches run out, the nearest unused season is clearly labelled. Corrected
  standings can change the assignments on a subsequent reveal.
  Historical links are included. The bundled `nba_records.json` uses completed
  82-game regular seasons from ESPN standings and NBA historical sources;
  shortened seasons are excluded. Comparisons require no runtime network call.
  Refresh the data with `python tools/update_nba_records.py` when needed.
- The response tab must contain one table with adjacent `Team`, `Wins`, `Losses`,
  `GM` headers. Seeds use the exact formula wins, descending; exact ties retain
  sheet order. There is no hard-coded 30/32-team limit. Rounded records preserve
  an integer season total; formula values are retained for history.
- `!revealsync 113`: save the entire final standings as a historical baseline,
  without posting any reveals. Repeating it replaces that draft's snapshot.
  Each successful reveal also saves that individual team's result.
- `!revealgm 113 :lakers: @GM [@coGM]`: explicitly identify GMs for a team in
  that draft. Exact Discord names and `!votealias` mappings also work automatically.
  Slash/comma/ampersand-separated co-GMs must all resolve. Ambiguous cells such
  as `Sors Deuce Axyr` are never guessed or split on spaces.
- GM comparisons use Discord IDs across teams and the latest earlier saved ATD.
  A co-GM receives the team's full record once. Deltas use exact formula values,
  displayed to one decimal. Missing/ambiguous history is stated rather than treated
  as zero; unmatched GM cells are retained but excluded from personal comparisons.
  Sync earlier ATDs and map their GMs to build comparison coverage.
- These results stay in Voting Bot's local SQLite database. They do not alter
  Google formulas or ATD Win Bot's historical records. Run Voting Bot in your
  terminal as usual; no background service or Fly deployment is needed.

The normal `bot.py` entry point holds an OS lock in `state/bot.lock` for this
installation; a second launch exits before connecting to Discord or polling votes.
The lock is released automatically when the process exits.

Messages interrupted during sending or with ambiguous server errors are marked
`uncertain` and are not resent automatically; inspect delivery before intervening.
Discord and SQLite cannot guarantee exactly-once delivery across a crash.

For a draft with separate original and rebalanced standings, configure
`!revealsources <ATD> <original tab URL> <final tab URL>` in the private admin
channel. Both URLs must include their tab gid. Tables must contain the same
teams and a single `Team | Wins | Losses | GM` header. Records and seeds come
from the final tab; original records, original seeds, voter selections and GM
labels come from the original tab. Teams are joined by name, never row order.
A trailing numeric annotation such as `TR(25)` means a 25-win deduction and is
removed before GM matching. These sheet annotations take precedence over the
Theme ledger for this mode; no extra deductions are applied. Reveals show the
actual original record rather than adding deductions back to rebalanced wins.
At zero wins, deductions exceeding the original wins carry to the next ATD
using the existing whole-win rounding. Original data is retained with saved
results. Existing drafts without this configuration keep their previous flow.

The tier count is configurable (10 by default); higher selected tiers are always
included. Images adapt to 24, 30, or more team columns and keep ties together.
