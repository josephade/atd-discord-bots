# Forced Starter

This theme runs the starter ballot and produces the Round 1 order. It does
not start the later $90 Flux draft or write player assignments to a sheet.
Exactly five different names from the commissioner pool are required per GM.

## Commissioner — private channel 1533242104304631969

Create a new session with `!theme create forced_starter ATD 115 - Forced Starter`.
Use the returned draft ID in place of `<id>` below.

1. `!theme pool <id>` followed by the pool, one player per line. Pool can be
   replaced before opening. Run without names to view the saved pool.
   Include prices as `Rick Barry $21`. Configured prices appear in opening
   DMs, list confirmations, partner notifications, reports and results.
2. `!theme adddrafter <id>` followed by GM mentions, with **one team per line**.
   One mention is a solo, two on the same line form a duo, and three form a
   trio. Repeating the same roster is safe. Add the roster before starting.
3. `!theme start <id>` opens a shared four-hour submission window and DMs
   the instructions, pool, deadline and Discord countdown. Failed DMs are
   listed privately. The countdown continues overnight and survives restarts.
4. `!theme lists <id>` shows each GM's latest list and missing GMs.
   `!theme points <id>` shows demand points and,
   after closing, the saved Round 1 order.
5. `!theme close <id>` freezes lists, assigns starters and saves the lotto.
   Before the deadline, all teams must have submitted. After four hours,
   lists are locked and teams without a list receive random remaining starters
   when the commissioner closes. Submission posts include the time left.
   Repeating close shows the same
   results; it never rerolls. Results appear only in the private admin channel.

`!theme preview <id>` runs a trial allocation and shows who would receive each
starter and the resulting Round 1 order. It does not save a draw, close lists,
send DMs, or change submissions. Missing GMs are listed and excluded from the
partial preview. Random outcomes can differ at actual close. Once closed,
preview shows the actual saved results instead.

Register a duo with `!theme duo <id> @GM1 @GM2` in the private admin channel.
Register a trio with `!theme trio <id> @GM1 @GM2 @GM3`. To add a third GM to
an existing duo, include both existing teammates and the new GM in that command.
Unregistered partners are added automatically. A duo shares one list, one
starter and one lotto position. Either partner can update the list and the
other receives the latest choices by DM. The public counter counts teams.
Use the same command for an open submission session before allocation closes.
If both had solo lists, the most recently submitted list becomes the shared
list. For older lists without submission timestamps, the first-mentioned GM's
list is retained. The confirmation and partner DMs show which list was kept.

## GM — DM ATD Draft Theme Bot

```text
!list
Rick Barry
Mark Price
Klay Thompson
Chauncey Billups
Larry Nance Sr.
```

Replace all five choices by sending `!list` again before closing. Numbered
lines also work. `!mylist` shows your own saved ballot; `!status` also works.
The latest valid list replaces the earlier one. Invalid changes keep the
previous list. Submissions and updates mention only the submitting GM in
934052208624930848, with the number of GMs still missing a list. Player
choices and demand points are not posted publicly.

## Allocation and points

The five priorities receive 8 / 5 / 3 / 2 / 1 points. Every ballot contributes
to player demand, including choices the GM does not receive.

First choices resolve together. Unique first choices lock; a random draw
selects one winner for each contested first choice. Unassigned GMs then
proceed through second to fifth choices in the same way, skipping already
assigned players. Any remaining GMs receive distinct remaining players at
random. The pool needs at least one player per GM.

Round 1 sorts teams by their assigned starter's total demand points, fewest
first. Equal-point positions are randomized once. Ballots, assignments,
points, random seed and final order are saved in the existing persistent
Theme Bot database. No changes are made to previous drafts.
