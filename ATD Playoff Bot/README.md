# ATD Sim Bot: simple playoff workflow

## Two commands

In the private admin channel (1533242104304631969), run:

```text
!simcreate ATD 113
```

This reads the final voting standings, selects the top 16 seeds, resolves their
server team logos, imports all 160 roster players/seasons from the Team Sheet,
loads available exact-season NBA baselines, and builds the bracket. It opens
the series control panel automatically. You do not need separate simteam,
simimport, simloadstats, simbracket, focus, odds or penalty commands.

To reopen the panel after timeout/restart:

```text
!sim
```

`!simsetup ATD 113` is also supported as an alias for automatic setup.
Repeating setup for an existing bracket opens its controls without replacing
seeds, voting odds or saved results. It cannot overwrite a different active ATD.
Previously entered manual teams without a bracket are replaced atomically by
the verified complete sheet import; there is no partially created bracket if
one team or source is invalid. Long imports show per-team progress. Missing
player-season baselines are labelled as estimated and listed in an attached
report; source failures never substitute different seasons or player identities.

## A new ATD voting sheet

ATD 113's voting and roster sources are registered. For ATD 114, give the new
voting sheet URL in the same setup command:

```text
!simcreate ATD 114 | https://docs.google.com/spreadsheets/d/YOUR_ID/edit#gid=YOUR_TAB
```

The source is remembered for future use. The default roster workbook is the
existing Team Sheet. Its ATD tab is detected by number; if there are several
matching tabs, specify the exact roster tab in the same command:

```text
!simcreate ATD 114 | <voting URL> | ATD 114 - Anon Budget
```

The voting tab must contain one completed Team / Wins / Losses / GM table.
Exact decimal wins determine seeds; sheet order breaks exact ties, matching
the Voting Bot. No GM names/IDs are copied into simulation reports.

## Use the panel

1. Pick a matchup from the series dropdown.
2. Open **Series Settings** and enter the higher seed's official base win
   percentage plus each team's suspect deduction (0 or 10 percentage points).
   Settings are restricted to commissioners in the private admin channel.
3. **Review Live Lineups** shows the current starters and bench from Google.
4. **Play Game 1** checks the sheet again immediately before generating a game.
5. Use **Play Next Game** below the resulting scorecard. Existing box-score and
   series-average buttons remain. Double-clicking a bound button returns that
   same game's saved result and cannot accidentally play an extra game.
6. Choose other matchups from the panel. Once every series finishes, **Next
   Round** creates the next matchups. Repeat through the Finals.

The panel also has Bracket, Series Averages and Refresh buttons. On game cards,
**Series Controls** reopens the panel. Buttons are commissioner-only for actions;
GM box-score/average buttons remain available. Views expire after 30 minutes
(15 minutes on game cards); !sim or !boxscore reopens fresh controls.

## Live lineup policy

Every *new game*, in every round, fetches both teams from the active Google
roster tab. A GM can move any of their ten drafted players between starting
slots and bench slots before the next game. The bot follows the sheet order;
first five rows are PG/SG/SF/PF/C, then Bench 1-5. Simulations continue to use the
existing odds model: lineup changes influence generated player minutes/stats,
not the already commissioned win probabilities.

Lineup order and player years are live; the eligible set of ten player names is
fixed for the series. An incomplete sheet, changed player identity, unreadable
source or conflicting series change blocks a roll rather than using stale
lineups. Existing profiles travel with a matching name/year. Changed years use
an exact cached NBA baseline if available, otherwise an explicitly labelled
estimate; game simulation does not wait for fresh NBA API requests.

Each game stores its exact lineup/profile snapshot, read timestamp, random seed
and result. Old scorecards and audits use their saved snapshot. Series averages
follow player identity across slot changes, never row position. Retrieving a
saved game does not read the current sheet and never rerolls it.

## Basketball rules and data

Higher seed hosts Games 1, 2, 5 and 7. HCA adds 10 percentage points. A 47% home
team becomes 57%; an applicable 10-point suspect deduction makes it 47% again.
Probabilities clamp at 0-100%. Official voting odds determine the winner; score,
quarter totals and player performances are synthetic and consistent with it.

Suspect deductions are entered in Series Settings before Game 1. They apply to
that entire next series, do not stack, and do not automatically transfer from
Theme Bot's ledger. New rounds begin with fresh matchup odds and zero
unentered deductions. These controls never modify the real voting/roster sheets.

## GM commands

- !playoffs: bracket and champion (also !playoff and !playofffs).
- !series [ID]: odds, matchup and results.
- !boxscore <game> [ID] / !boxscores: saved game with detail buttons.
- !seriesstats [ID]: saved simulated averages.
- !simroster <seed>: live Google Sheets lineup.
- !simvote <ID> <0-7>: optional built-in ballot; DM supported.
- !simhelp: short workflow; !simhelp advanced: optional manual controls.

## Hosting and advanced controls

This is the separate ATD Sim Bot Discord application on Fly app
atd-playoff-bot, one machine with persistent /data SQLite. Current environment
and Discord credentials remain unchanged. Owner/commissioner access and
configured channel/voter restrictions are enforced for buttons as well as
commands. Setup never invents voting odds or plays a game automatically.

Docker runs the complete offline test suite before deployment. Read-only
Google credentials and the new bot token are Fly secrets, excluded from the
image. See [ADVANCED.md](ADVANCED.md) for local/Fly installation, optional
manual setup, voting formula, exports, archive and test-season commands.


## Channels, GM simulation and cancellation

Public commands and button actions are limited to #atd-sims
(934054991965077564) and its threads; private admin channel
1533242104304631969 remains available. The bot joins accessible existing/new
public sim threads. Add it explicitly to private threads. Run !sim and select
a series inside each match thread once; thread selections are independent.

Commissioners set odds first and use **Team GMs** privately to assign verified
Discord IDs/mentions. Confirmed historical ATD 113 team mappings are supplied
through a private Fly secret, never printed on public cards. Both co-GMs may
then use !sim Game 1 for their own series. Unmapped teams require commissioner
assignment. GMs cannot change odds or simulate other series.

!simcancel ATD <number> in the private admin channel stops the exact named
active ATD or pending import, clears old focus bindings, preserves saved games,
and allows a new ATD. A stale cancelled setup cannot reinstall itself, and old
panels cannot advance a new tournament. Normal archive rules remain separate.

Copy-ready Discord guides: [Commissioners](guides/commissioner-discord.md) and
[GMs](guides/gm-discord.md).

Backup private admin channel: 939947875805302784. It supports the same commissioner commands and settings/GM-assignment controls as 1533242104304631969, with the same role and private-channel checks.
### Statistics model

Engine 1.4 samples three-point attempts from selected-season attempt rates
before determining makes, preventing low-volume shooters from being rounded
to zero attempts. Rebound allocation uses season offensive/defensive rebounds
per minute where available. The confirmed nickname Fat Lever resolves to
NBA's Lafayette Lever; cached historical stats replace the generic baseline.
Series averages include TO and PF from saved games. Earlier engine versions
remain available for audit replay, and saved games are never rewritten.

Engine 1.3 also honors explicit team scoring priorities when supplied by the
commissioner. These override the automatic scoring order without changing
the primary playmaker. The priorities travel with the roster snapshot for
audit replay and survive cached season-data enrichment. Engine 1.2 replay
continues to use its original automatic role assignments.

Engine 1.2 assigns separate scoring and playmaking roles from the selected
season's production per minute and the current starting lineup. The primary
and secondary scorers receive a larger share of opportunities; the leading
starter by assist rate receives the primary creation role. Equal scoring
rates are treated equally. Bench roles still use bench minutes, and every
new game recalculates the roles from the refreshed lineup. There are no
hard-coded player names or roles fixed to a particular position.
When cached data exists, shot construction also uses season free-throw
contribution, two-point percentage and three-point percentage. Each saved
box records its scoring/creation role. Engine 1.0 and 1.1 results remain
unchanged and retain their original audit replay.

Engine 1.1 allocates each team's total points by selected-season scoring rate
and simulated minutes, then converts each player's points into twos, threes
and free throws. Three-point shooting changes shot selection, not a player's
share of the scoring budget. The playoff rotation gives starters more minutes.
Cached NBA data supplies season minutes, shooting percentages, steals and
blocks when available; manual profiles are preserved.

NBA baselines are **regular-season per-game** statistics for the selected year,
not playoff averages. Players share shots on their drafted team, so historical
averages are not guaranteed. Commissioner odds still determine the winner.
Saved engine 1.0 games remain unchanged and use engine 1.0 for audit replay.

Engine 1.5 adds opponent-aware interior resistance and foul-sensitive rotations.
Season PF and TOV rates now load from the existing NBA career cache. Every game
tracks minute-by-minute substitutions: early foul trouble can send a player to
the bench, six fouls ends their participation (subject to the NBA last-five
exception), and replacement players receive the vacated minutes. Team minutes
remain 240, or 265 in one overtime. Opposing rim pressure increases foul risk,
particularly for the defensive PF/C. Actual minutes then weight rim protection.

The December 1, 2026 ADP snapshot contains 450 ranks from the current ADP sheet.
Lower numerical ranks apply a bounded modifier (+12% maximum, -5% minimum) to
scoring, creation, rebounding and defensive allocations; missing ranks are
neutral. Historical season production and explicit scoring priorities remain
the main inputs. Rank is not a dollar price and does not guarantee a statline.
The attached rank/source/date are saved with game roster snapshots, not fetched
again during replay. Updating adp_snapshot.json refreshes the reference ranks.

Rim share is an **estimated tendency**, using FT rate, three-point frequency and
lineup position unless a profile supplies measured rim_share (0–1). Blocks per
36 are a bounded rim-protection proxy, not a complete defensive rating. Missing
PF rates use a labelled estimate. These assumptions are recorded on box rows;
this is not a tracking-data or possession-level simulation. Strong interior
defence lowers paint scorers' efficiency and share of the team's scoring.
Official voting odds/HCA/penalties still decide the winner and final score;
matchup effects explain that result through player distribution and efficiency.
Saved games from engines 1.0–1.4 remain unchanged and replay with their version.

Engine 1.6 projects shooting into a modern style instead of treating old-era
three-point attempt counts as a ceiling. Guards/wings with evidence of shooting
ability (existing volume or strong FT shooting with meaningful shot volume) can
take a larger three-point share. Bigs need observed three-point volume; rim-only
players are not automatically given threes. Projection floors are deliberately
bounded model assumptions, not measured historical statistics. Tiny-sample
percentages use a conservative 33% projection rather than an automatic 0% or
an extreme accuracy boost. Bench 3PA scale with minutes, not a second reduction
based on points already allocated. The card labels modern-era projections.

Perimeter resistance uses the opposing positional starter, positional reserve
and perimeter help, weighted by actual minutes. Season-specific NBA All-Defensive
honors supplement the limited steals proxy; defensive_honors.json records NBA's
official source. For pre-1968 seasons only, honors within the next three seasons
can support a reduced, explicitly labelled inference. Explicit commissioner
perimeter_defense inputs take priority. Pressure lowers two/three-point shooting
efficiency and increases turnovers, especially for players handling/creating
more offense. Defensive ratings and matchup coefficients are estimates, not
measured head-to-head tracking data or guaranteed outcomes.

The target rotation is 35 minutes for each starter, with 65 bench minutes.
A strict 37-minute individual cap applies in regulation **and overtime**;
overtime minutes go primarily to the bench. Foul trouble still triggers earlier
substitutions. Engine 1.5 replay remains supported without changing saved games.

Engine 1.7 covers perimeter assignments at PF/C as well as PG/SG/SF. Interior
honors are no longer treated as proof of lateral coverage: bigs use a separate,
conservative outside-defense proxy with explicit switch_defense/perimeter_defense
inputs taking priority. Labelled scouting estimates for Bam Adebayo and Draymond
Green preserve their switchability; source URLs and supported season ranges are
recorded in spacing.py and attached to new roster snapshots. These are modelling
assumptions, not measured historical matchup percentages.

Stretch bigs can gain expected three-point shot quality against slower outside
coverage and reduce opposing rim protection through spacing. Actual minutes,
the positional reserve and perimeter help still matter. The effect changes an
expectation; a shooter can still have a poor night against a favourable matchup.

Three-point makes are sampled before the remaining scoring budget is divided.
Expected three-point scoring is removed from the remaining weights, preventing
a second scoring allocation for shooters. Successful threes are no longer
discarded just because a separate player point draw was too small. An extreme
team draw is still constrained by the commissioned final score.

Assists now follow each selected season's rate, minutes, teammate conversion
and defensive pressure, with a bounded random tail. Every assist must be assigned
to an actual teammate field goal; remaining makes stay unassisted. There is no
random team assist target to inflate supporting passers. The 37-minute cap,
voting probabilities and saved games remain intact. Engine 1.6 replay is frozen.

Engine 1.8 distinguishes motion shooting from isolated on-ball shot creation.
Ray Allen, Reggie Miller, Stephen Curry and Klay Thompson have source-linked
motion traits, with explicit manual flags preserved. A strong individual guard
does not automatically apply a full shooting penalty: off-ball navigation,
multiple supporting defenders and mobile bigs determine coordinated coverage.
Strong defensive units can still contest; cold shooting remains possible.

Commissioner-requested modern projections give Bob McAdoo 5.0 attempts per 36
at 36%, and Rick Barry 5.5 at 36%. These labelled projections are separate from
historical season data and remain subject to matchup effects. They also count
as perimeter threats for stretch spacing. Existing explicit projections survive.

Rebounds now contest actual live missed-field-goal opportunities using both
teams' OREB/DREB rates and actual minutes. Rate-based weights give specialists
their share, with modest form variation and lower allocation noise. No minimum
rebound total is guaranteed: teammates share a limited supply of available boards.
Free-throw rebound opportunities remain unmodelled without possession data.

The Series Averages image adds a four-card recap below the stats. Notes describe
saved series scores, lineup matchups, actual versus expected shooting where
recorded, center minutes/rebounding opportunities, and foul-outs or scoring.
They never infer a defensive clamp solely from a low shooting percentage or
invent possession-by-possession events. Existing games gain recap presentation
without changing their numbers. Engine 1.7 replay remains frozen.

Engine 1.9 strengthens direct perimeter/post duels. Season defensive honors,
block/rebound rates, current lineup and actual coverage minutes contribute to
bounded defender estimates. Post defense is distinct from outside mobility.
On-ball scorers face a larger opportunity and efficiency penalty against elite
direct defenders; motion shooters retain their coordinated-system treatment.
These are estimated effects, not guaranteed clamps or measured head-to-head data.

Turnovers use season ball-security rates per approximate offensive event,
scaled to realized shooting/free-throw/pass activity and bounded defensive
pressure. They no longer sum ten historical ball-dominant roles. Steals and
blocks use individual season rates, minutes and opponent opportunities instead
of splitting a fixed random team pool. Steals cannot exceed opponent turnovers;
blocks cannot exceed opponent missed field goals. Missing block rates are labelled.

Elite defensive units can lower both conditional team scores by up to ten
points, preserving the selected winner, margin, HCA/penalty-adjusted probability
and roll. This allows team-wide defense to affect the scoring environment
without merely redistributing a fixed offensive budget among teammates. It is
still a conditional box-score model, not a possession-by-possession simulator.
Saved engine 1.8 games remain unchanged and reproduce with their original engine.

Engine 2.0 allocates individual FGA, 3PA and FTA before shot outcomes. It samples
makes conditioned on the official team score; it never creates extra attempts
for a player to explain a cold shooting night. Season FGA/minutes, roles, ADP,
defensive access and relative expected shot quality determine opportunities.
Team shot budgets still depend on the conditional final score: this remains a
box-score model rather than a possession simulator. Voting odds decide winners.

Listed NBA PlayerIndex heights/weights (retrieved December 1, 2026) provide
bounded release-height and interior frame-strength estimates. Measurements are
listed career values, not exact-season measurements. Weight relative to height
is a labelled strength proxy, not a measured strength rating; help defense
limits benefits and missing measurements are neutral. Fresh lineup snapshots
carry these inputs for reproducibility. Physical advantages influence shot
quality and opportunities without guaranteeing efficiency in an individual
game or short series. Explicit scoring priorities remain supported. Recaps
describe recorded physical advantages and realized shot volume. All older
versions, including 1.9, remain replayable without changing saved games.

Engine 2.1 fixes free-throw over-allocation: FTA now follow allocated FGA and
the selected season's FTA/FGA tendency, with a bounded foul-context adjustment.
The model no longer adds all ten players' old free-throw roles before choosing
a field-goal budget, which could repeatedly clip both teams at 45 FTA and
suppress their scorers' shot volume. Field goals and free throws share one
expected scoring budget. A modest usage concentration and full existing role
weights preserve primary scoring opportunities on deep drafted rosters.
These are model assumptions, not guarantees of an individual playoff average.
The 37-minute cap, defensive effects and voting win probabilities remain.
Saved games are not recalculated; seeded 2.0 replay remains frozen.

Engine 2.2 adds bounded, mean-centered game-to-game variation in usage and
shared shooting form, alongside individual shot randomness. Primary scorers
can have high-volume 40/50-point games or quiet nights; no point target or
scripted breakout is assigned. Usage log-normal standard deviations are .28
for primary scorers, .23 for secondary scorers and .18 for others, bounded to
.50–1.95 times neutral usage. Shooting-form adjustments are .018 on 2PT and
.025 on 3PT probabilities per form standard deviation, within existing bounds.
These are estimated modelling choices, not measured player game-log variance.
Explicit first-option instructions establish a leading neutral touch rate
before defense, minutes, foul trouble and nightly form. They do not guarantee
the most points in every game. First/second options persist in team and series
inputs through live lineup refreshes; completed game snapshots stay unchanged.
Voting odds and the 37-minute cap remain; engine 2.1 replay stays frozen.

Engine 2.3 normalizes foul pressure to the opponent's weighted rim-shot share.
Summing ten players' old shot volumes previously pushed deep drafted rosters
toward maximum foul pressure regardless of their actual shared usage. A 40%
estimated rim share is a neutral model reference on the existing 24-point
pressure scale; it is not measured shot-location tracking. Individual season
PF rates, rim-heavy opponents, foul protection and six-foul exits still apply.
Older engine versions retain their original pressure calculation and replay.

Physical bios retain all 38 duplicate-name groups from NBA PlayerIndex and
select a unique candidate using the drafted season's career range. Overlapping
identities remain neutral. This fixes Patrick Ewing being overwritten by his
son's record (NBA IDs 121 and 201607), and similar father/son/name collisions.
Old automatic source measurements are repaired on refresh; differing manual
values are preserved. Listed career dimensions remain labelled as such, rather
than claimed as exact-season measurements. Saved game snapshots are untouched.

Engine 2.4 rebuilds who gets the ball. Touches start from season scoring load
(FGA + .44 FTA per 36), true shooting and ADP, with a superlinear load term in
place of the stepped 1.22/1.10/.98/.90 role tiers. Raw FGA alone had ranked
Josh Howard 2006-07 above Manu Ginobili 2007-08. Starters whose season ran over
36 minutes a night get a small rate credit because the simulation caps them.
Defensive shot quality and access no longer multiply in full against volume, so
a star facing an elite defender loses some touches and mostly efficiency. Shots
below a player's season volume are slightly better ones, and above it slightly
worse (bounded at .03 on 2PT and .015 on 3PT). An explicit first option now leads
the other starters by at least 15% in neutral touches instead of 35%; an explicit
second option leads the remaining starters by 5%. These are modelling choices.
Winners, scores and odds are unaffected; saved games and 2.3 replay are frozen.

Engine 2.5 adds a labelled post-skill rating (0-1, in tendencies.py) for bigs and
forwards with elite footwork and touch. It softens the individual post defender,
by up to 80% against an immobile one and less against a mobile one. Weak-side rim
protection is unchanged. Ratings are scouting estimates, not measured statistics;
a post_skill value on a profile overrides the list. Engine 2.4 replay is frozen.

## Watching games

`!sim Game 3 watch` plays and saves the game, posts a video, then posts the result
when the video's running time is over (or on **Skip to Result**). `!watch 3 [ID]`
and the **Watch Game** button show any saved game. Plain `!sim Game 3` still posts
the result immediately.

`replay.py` builds the play-by-play from the saved game. Shots, free throws and
turnovers match every player's box score, quarters end on the saved scores and
lineups use the saved minutes. The order of plays and player movement are
illustrative, since the engine does not simulate possessions. Nothing is written
back to the game. `broadcast.py` draws it and encodes an MP4 using the ffmpeg
binary bundled with imageio-ffmpeg. Videos are made one at a time and the twelve
most recent stay in the temp folder. If a video fails, the result still posts.
