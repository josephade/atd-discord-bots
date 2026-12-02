"""Private ranked ballots, one-off starter allocation and demand-based lotto."""
import random
import copy
import json
import re
import secrets
import time
import unicodedata

import discord
import db
from .base import Theme, draft_lock
from timer import PickTimer

POINTS = (8, 5, 3, 2, 1)
SELECTION_CHANNEL = 934052208624930848
SUBMISSION_SECONDS = 4 * 60 * 60
_submission_timer = PickTimer()


def key(name):
    return ''.join(c for c in unicodedata.normalize('NFKD', name).casefold() if c.isalnum())


def names(text):
    return [re.sub(r'^\s*(?:\d+[.)]|[-•])\s*', '', line).strip()
            for line in text.splitlines() if line.strip()]


def parse_player_price(text):
    match = re.fullmatch(r'(.*?)\s+\$\s*(-?\d+(?:\.\d+)?)', text.strip())
    if match:
        return match.group(1).strip(), float(match.group(2))
    return text.strip(), None


def priced_name(name, prices):
    price = prices.get(name)
    return f'{name} — ${price:g}' if price is not None else name


def deadline_text(state):
    deadline = state.get('forced_deadline')
    if deadline is None:
        return ''
    deadline = int(deadline)
    if time.time() >= deadline:
        return '**The four-hour submission timer has ended.**'
    return f'**Time left:** <t:{deadline}:R> · **Deadline:** <t:{deadline}:f>'


def submission_expired(state):
    deadline = state.get('forced_deadline')
    return deadline is not None and time.time() >= deadline


def team_id(state, user_id):
    uid = str(user_id)
    for primary, members in state.get('forced_duos', {}).items():
        if uid in members:
            return primary
    return uid


def entrants(state, participants):
    teams = {}
    for user_id in participants:
        uid = str(user_id)
        teams.setdefault(team_id(state, uid), []).append(uid)
    return teams


def mentions(state, entry_id):
    return ' / '.join(f'<@{uid}>' for uid in state.get('forced_duos', {}).get(entry_id, [entry_id]))


def resolve(pool, ballots, seed):
    """All ranks resolve simultaneously; only unassigned GMs proceed."""
    rng = random.Random(seed)
    points = dict.fromkeys(pool, 0)
    for ballot in ballots.values():
        for player, weight in zip(ballot, POINTS):
            points[player] += weight
    assignments = {}
    available = set(pool)
    for rank in range(5):
        bids = {}
        for uid, ballot in sorted(ballots.items()):
            if uid not in assignments and rank < len(ballot) and ballot[rank] in available:
                bids.setdefault(ballot[rank], []).append(uid)
        for player, users in sorted(bids.items()):
            winner = rng.choice(users)
            assignments[winner] = dict(player=player, choice=rank + 1, points=points[player])
            available.remove(player)
    missing = sorted(set(ballots) - set(assignments))
    remaining = sorted(available)
    rng.shuffle(missing)
    rng.shuffle(remaining)
    for uid, player in zip(missing, remaining):
        assignments[uid] = dict(player=player, choice=None, points=points[player])
    if len(assignments) != len(ballots):
        raise ValueError('The pool needs at least one player per GM.')
    order = sorted(assignments)
    rng.shuffle(order)  # Equal demand points receive a random, saved tiebreak.
    order.sort(key=lambda uid: assignments[uid]['points'])
    return dict(points=points, assignments=assignments, order=order, seed=seed)


class ForcedStarterTheme(Theme):
    key = 'forced_starter'
    display_name = 'Forced Starter'
    requires_roster_submission = False

    def default_settings(self):
        return dict(budget=90, list_size=5)

    async def register_teams(self, ctx, text, members):
        known_members = {str(member.id): member for member in members}
        groups = []
        seen = set()
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            ids = re.findall(r'<@!?(\d+)>', line)
            if not 1 <= len(ids) <= 3 or re.sub(r'<@!?\d+>', '', line).strip():
                raise ValueError(f'Line {line_number}: put one, two or three actual Discord mentions on each line.')
            if len(set(ids)) != len(ids) or seen.intersection(ids):
                raise ValueError(f'Line {line_number}: a GM appears more than once. Each GM must belong to one team.')
            if any(uid not in known_members or known_members[uid].bot for uid in ids):
                raise ValueError(f'Line {line_number}: choose server members using Discord mentions.')
            seen.update(ids)
            groups.append(ids)
        if not groups:
            raise ValueError('Put your GM mentions after the draft ID, with one team per line.')
        async with draft_lock(ctx.draft_id):
            with db._conn() as con:
                con.execute('BEGIN IMMEDIATE')
                draft = con.execute('SELECT status,state_json FROM drafts WHERE id=?', (ctx.draft_id,)).fetchone()
                state = json.loads(draft['state_json'])
                if draft['status'] != 'setup' or state.get('forced_opened'):
                    raise ValueError('Register team lines before submissions open. Use `!theme duo` or `!theme trio` to link an open session.')
                duos = state.setdefault('forced_duos', {})
                for primary, existing in list(duos.items()):
                    if seen.intersection(existing):
                        if not set(existing).issubset(seen):
                            raise ValueError('Include every member of an existing team when changing its grouping.')
                        del duos[primary]
                existing_rows = con.execute('SELECT user_id FROM drafters WHERE draft_id=?', (ctx.draft_id,)).fetchall()
                registered = {str(row['user_id']) for row in existing_rows}
                added = 0
                for group in groups:
                    for uid in group:
                        if uid not in registered:
                            con.execute('INSERT INTO drafters (draft_id,user_id,display_name,seat_index) VALUES (?,?,?,?)',
                                        (ctx.draft_id, int(uid), known_members[uid].display_name, len(registered)))
                            registered.add(uid)
                            added += 1
                    if len(group) > 1:
                        duos[group[0]] = group
                con.execute('UPDATE drafts SET state_json=? WHERE id=?', (json.dumps(state), ctx.draft_id))
                team_count = len(entrants(state, registered))
        return (f'Registered **{len(registered)} GMs across {team_count} teams** '
                f'(**{added} new GMs**). Each line is one solo, duo or trio.\n'
                f'Run `!theme start {ctx.draft_id}` when registration is ready.')

    async def set_duo(self, ctx, members):
        member_ids = [str(member.id) for member in members]
        if len(members) not in (2, 3) or len(set(member_ids)) != len(member_ids) or any(m.bot for m in members):
            raise ValueError('Mention two or three different GMs. Use `!theme duo <ID> @GM1 @GM2` or `!theme trio <ID> @GM1 @GM2 @GM3`.')
        async with draft_lock(ctx.draft_id):
            state = ctx.state
            if state.get('forced_result') or ctx.draft['status'] not in ('setup', 'active', 'paused'):
                raise ValueError('Teams can be linked while preparing or collecting lists, before allocation closes.')
            primary = member_ids[0]
            duos = state.setdefault('forced_duos', {})
            for existing_primary, existing_members in duos.items():
                if set(existing_members) == set(member_ids):
                    return 'These GMs already share one Forced Starter entry.'
                if set(member_ids).intersection(existing_members):
                    if not set(existing_members).issubset(member_ids):
                        raise ValueError('One of those GMs is already registered on another team. Include the whole existing team when adding a third GM.')
                    primary = existing_primary
            registered = {str(d['user_id']) for d in ctx.drafters()}
            for member in members:
                if str(member.id) not in registered:
                    db.add_drafter(ctx.draft_id, member.id, member.display_name,
                                   seat_index=len(ctx.drafters()))
            ballots = state.setdefault('forced_ballots', {})
            timestamps = state.setdefault('forced_ballot_times', {})
            submitted_by = state.setdefault('forced_submitted_by', {})
            candidates = [uid for uid in member_ids if uid in ballots]
            # Older lists have no timestamp. In that case the first-mentioned
            # GM supplies the shared list, which the command response explains.
            retained = max(candidates, key=lambda uid: timestamps.get(uid, 0)) if candidates else None
            if retained:
                ballots[primary] = list(ballots[retained])
                submitted_by[primary] = submitted_by.get(retained, retained)
                timestamps[primary] = timestamps.get(retained, 0)
            for uid in member_ids:
                if uid != primary:
                    ballots.pop(uid, None)
                    timestamps.pop(uid, None)
                    submitted_by.pop(uid, None)
            duos[primary] = member_ids
            if state.get('forced_opened'):
                state['forced_participants'] = [str(d['user_id']) for d in ctx.drafters()]
            ctx.save_state(state)
            group = 'trio' if len(members) == 3 else 'duo'
            notice = (f'**Forced Starter {group} linked**\n{mentions(state, primary)}\n'
                      'You share one list, one starter and one lotto position. '
                      'Any teammate can send `!list` to replace the shared list. '
                      'Your other teammates receive a DM after every valid submission or update.')
            if retained:
                notice += f'\nThe saved list from <@{submitted_by[primary]}> is now your shared list.\n' + self.ballot_text(ballots[primary], prices=state.get('forced_prices', {}))
            else:
                notice += '\nNo list saved yet. DM `!list` followed by your five choices.'
            if state.get('forced_deadline'):
                notice += '\n' + deadline_text(state)
            failed = []
            for member in members:
                if not await ctx.dm(member.id, notice):
                    failed.append(member.id)
        result = notice
        if failed:
            result += '\nCould not DM ' + ' / '.join(f'<@{uid}>' for uid in failed) + '.'
        return result

    async def set_pool(self, ctx, text):
        async with draft_lock(ctx.draft_id):
            if ctx.draft['status'] != 'setup':
                raise ValueError('Set the pool before starting submissions.')
            rows = [parse_player_price(line) for line in names(text)]
            pool = [name for name, price in rows]
            if len(pool) < 5 or len(pool) > 100 or any(len(n) > 80 or '@' in n or '<' in n for n in pool):
                raise ValueError('Send 5–100 player names, one per line (30 for a 30-GM draft).')
            if len({key(n) for n in pool}) != len(pool):
                raise ValueError('The pool contains duplicate player names. No changes saved.')
            state = ctx.state
            previous_prices = {key(name): price for name, price in state.get('forced_prices', {}).items()}
            state['forced_prices'] = {name: price if price is not None else previous_prices[key(name)]
                                      for name, price in rows if price is not None or key(name) in previous_prices}
            state['forced_pool'] = pool
            ctx.save_state(state)
            return f'Pool saved: **{len(pool)} players**. Start with `!theme start {ctx.draft_id}`.'

    def pool_text(self, ctx):
        state = ctx.state
        return '**Forced Starter pool**\n' + '\n'.join(
            priced_name(name, state.get('forced_prices', {})) for name in state.get('forced_pool', []))

    async def start(self, ctx):
        async with draft_lock(ctx.draft_id):
            if ctx.draft['status'] != 'setup' or ctx.state.get('forced_opened'):
                raise ValueError('This submission session has already started. Lists and results were kept.')
            pool = ctx.state.get('forced_pool', [])
            drafters = ctx.drafters()
            team_count = len(entrants(ctx.state, [d['user_id'] for d in drafters]))
            if not drafters or len(pool) < max(5, team_count):
                raise ValueError('Add GMs and set a pool with at least five players and one player per team.')
            channel = ctx.bot.get_channel(SELECTION_CHANNEL)
            if not channel or channel.guild.id != ctx.draft['guild_id']:
                raise ValueError('I need access to #atd-selection in this server before opening submissions.')
            state = ctx.state
            state.update(forced_opened=True, forced_ballots={}, forced_participants=[str(d['user_id']) for d in drafters],
                         forced_deadline=int(time.time() + SUBMISSION_SECONDS))
            ctx.save_state(state)
            _submission_timer.start(ctx.draft_id, SUBMISSION_SECONDS / 60, lambda: self.expire(ctx))
        failures = []
        for d in drafters:
            intro = ('**Forced Starter — submit your top five**\n'
                     f'You have **4 hours** to submit your team’s list.\n{deadline_text(state)}\n'
                     'Teams that miss the deadline receive a random remaining starter when submissions are resolved.\n'
                     'DM `!list` followed by exactly five players, one per line, most wanted first.\n'
                     'Send `!list` again to replace your list; `!mylist` shows your saved choices.\n'
                     'Duos and trios share one list. Any teammate can update it, and the others receive a DM.\n'
                     '\n**🎯 How you get your forced starter**\n'
                     '• If your team is the only one with a player as its first choice, they’re yours.\n'
                     '• If multiple teams share the same first choice, the winner is randomized.\n'
                     '• If you miss out, the process moves through your second, third, fourth and fifth choices.\n'
                     '• If none are available, you receive a random player from the remaining pool.\n\n'
                     'Points: **8 / 5 / 3 / 2 / 1**. Lowest assigned-player points pick earliest in Round 1.\n'
                     'Equal points are randomized. Lists stay private until the commissioner closes submissions.\n\n**Player pool**\n')
            chunks = [intro]
            for name in pool:
                line = priced_name(name, state.get('forced_prices', {}))
                if len(chunks[-1]) + len(line) + 1 > 1800:
                    chunks.append('**Player pool (continued)**\n')
                chunks[-1] += line + '\n'
            delivered = True
            for chunk in chunks:
                delivered = await ctx.dm(d['user_id'], chunk) and delivered
            if not delivered:
                failures.append(f"<@{d['user_id']}>")
        return ('Forced Starter submissions opened. Close manually with '
                f'`!theme close {ctx.draft_id}` after everyone submits or the deadline ends.\n{deadline_text(state)}'
                + ('\nCould not DM: ' + ', '.join(failures) if failures else ''))

    async def admin_submit_list(self, ctx, target, text):
        user_id = target.strip().removeprefix('<@').removeprefix('!').removesuffix('>')
        drafter = next((d for d in ctx.drafters() if str(d['user_id']) == user_id), None)
        if drafter is None:
            return 'Mention a GM registered in this Forced Starter draft.'
        return await self.on_list(ctx, drafter, text, commissioner_id=ctx.message.author.id)

    async def on_list(self, ctx, drafter, text, *, commissioner_id=None):
        async with draft_lock(ctx.draft_id):
            state = ctx.state
            if ctx.draft['status'] != 'active' or state.get('forced_result') or not state.get('forced_opened'):
                return 'Submissions are closed. Your saved list was not changed.'
            if submission_expired(state):
                return 'The four-hour timer has ended and lists are locked. Teams without a saved list receive a random remaining starter when the commissioner closes submissions.'
            uid = str(drafter['user_id'])
            if uid not in state['forced_participants']:
                return 'You are not registered in this Forced Starter session.'
            entry_id = team_id(state, uid)
            lookup = {key(n): n for n in state['forced_pool']}
            chosen = [parse_player_price(line)[0] for line in names(text)]
            if len(chosen) != 5:
                return 'Send exactly **five players**, one per line after `!list`, in priority order.'
            if len({key(n) for n in chosen}) != 5:
                return 'Choose five different players. Your previous list was kept.'
            unknown = [n for n in chosen if key(n) not in lookup]
            if unknown:
                return 'Not in the Forced Starter pool: ' + ', '.join(unknown) + '. Your previous list was kept.'
            updated = entry_id in state['forced_ballots']
            state['forced_ballots'][entry_id] = [lookup[key(n)] for n in chosen]
            state.setdefault('forced_ballot_times', {})[entry_id] = time.time()
            state.setdefault('forced_submitted_by', {})[entry_id] = str(commissioner_id or uid)
            ctx.save_state(state)
            teams = entrants(state, state['forced_participants'])
            left = len(set(teams) - set(state['forced_ballots']))
            reply = self.ballot_text(state['forced_ballots'][entry_id], updated, state.get('forced_prices', {}))
            if state.get('forced_deadline'):
                reply += '\n' + deadline_text(state)
            for partner in teams[entry_id]:
                if partner == uid and commissioner_id is None:
                    continue
                sender = f'Commissioner <@{commissioner_id}>' if commissioner_id else f'<@{uid}>'
                delivered = await ctx.dm(int(partner), f'{sender} submitted your team’s latest Forced Starter list.\n' + reply + '\nDM `!mylist` to check it or `!list` to update it.')
                if not delivered:
                    reply += '\nYour list is saved, but I could not DM your partner. Ask them to enable DMs.'
            channel = ctx.bot.get_channel(SELECTION_CHANNEL)
            if channel:
                try:
                    verb = 'updated their' if updated else 'sent a'
                    countdown = '\n' + deadline_text(state) if state.get('forced_deadline') else ''
                    await channel.send(f'<@{uid}> has {verb} list (**{left} teams left**).{countdown}',
                        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                            users=[discord.Object(id=int(uid))]))
                except discord.HTTPException:
                    return reply + '\nSaved, but the public update could not be posted.'
            return reply

    @staticmethod
    def ballot_text(ballot, updated=False, prices=None):
        return ('**List updated**' if updated else '**List saved**') + '\n' + '\n'.join(
            f'{i}. {priced_name(n, prices or {})} · {POINTS[i-1]} points' for i, n in enumerate(ballot, 1))

    async def on_status(self, ctx, drafter):
        state = ctx.state
        entry_id = team_id(state, drafter['user_id'])
        ballot = state.get('forced_ballots', {}).get(entry_id)
        text = self.ballot_text(ballot, prices=state.get('forced_prices', {})) if ballot else 'No list saved. DM `!list` followed by five player names.'
        if not ballot and submission_expired(state):
            text = 'Your team missed the list deadline and will receive a random remaining starter when the commissioner closes submissions.'
        if state.get('forced_deadline') and not state.get('forced_result'):
            text += '\n' + deadline_text(state)
        if state.get('forced_result'):
            entry = state['forced_result']['assignments'].get(entry_id)
            if entry:
                text += f"\n**Closed · Your starter: {priced_name(entry['player'], state.get('forced_prices', {}))} · {entry['points']} points**"
        return text

    async def preview(self, ctx):
        async with draft_lock(ctx.draft_id):
            state = copy.deepcopy(ctx.state)
            if state.get('forced_result'):
                return '**Already closed — actual saved results**\n' + self.results_text(state)
            ballots = dict(state.get('forced_ballots', {}))
            missing = set(entrants(state, state.get('forced_participants', []))) - set(ballots)
            for uid in missing:
                ballots[uid] = []
            state['forced_result'] = resolve(state['forced_pool'], ballots, secrets.token_hex(32))
        text = ('**TRIAL PREVIEW — submissions stay open**\n'
                'One possible draw using the latest submitted lists. Contested choices, '
                'random fallback and tied lotto positions can differ when you actually close.\n')
        if missing:
            text += (f'**{len(missing)} teams have not submitted.** '
                     'They receive random remaining starters in this preview, assuming they miss the deadline.\n')
        return text + self.results_text(state, missing=missing)

    async def close(self, ctx):
        async with draft_lock(ctx.draft_id):
            state = ctx.state
            if state.get('forced_result'):
                return 'Already closed. The saved allocations and order were kept.\n' + self.results_text(state)
            if ctx.draft['status'] != 'active' or not state.get('forced_opened'):
                raise ValueError('Start submissions before closing them.')
            if set(state['forced_participants']) != {str(d['user_id']) for d in ctx.drafters()}:
                raise ValueError('The registered GMs changed after opening. Restore the original participants before closing.')
            missing = set(entrants(state, state['forced_participants'])) - set(state['forced_ballots'])
            if missing and not submission_expired(state):
                raise ValueError(f'{len(missing)} teams still need to submit. Nothing was closed or randomized.')
            ballots = dict(state['forced_ballots'])
            for uid in missing:
                ballots[uid] = []
            state['forced_result'] = resolve(state['forced_pool'], ballots, secrets.token_hex(32))
            state['forced_random_fallback'] = sorted(missing)
            state['forced_closed_at'] = time.time()
            ctx.save_state(state)
            _submission_timer.cancel(ctx.draft_id)
        return '**Lists closed. Assignments and Round 1 order saved.**\n' + self.results_text(state)

    @staticmethod
    def results_text(state, *, missing=None):
        result = state['forced_result']
        lines = ['**Round 1 order · fewest points first**']
        for i, uid in enumerate(result['order'], 1):
            row = result['assignments'][uid]
            choice = f"choice #{row['choice']}" if row['choice'] else 'random fallback'
            if missing and uid in missing:
                choice = 'no list — if they miss the deadline'
            lines.append(f"{i}. {mentions(state, uid)} — {priced_name(row['player'], state.get('forced_prices', {}))} · **{row['points']} points** · {choice}")
        return '\n'.join(lines)

    async def current_round_lists(self, ctx, round_number=None):
        state = ctx.state
        ballots = state.get('forced_ballots', {})
        teams = entrants(state, [d['user_id'] for d in ctx.drafters()])
        lines = [f'**Forced Starter · {len(ballots)}/{len(teams)} team lists received**',
                 'Priority points: **1st 8 · 2nd 5 · 3rd 3 · 4th 2 · 5th 1**']
        for entry_id in teams:
            lines.append(f"\n**{mentions(state, entry_id)}**")
            ballot = ballots.get(entry_id)
            lines.extend([f'{i}. {priced_name(n, state.get("forced_prices", {}))} ({POINTS[i-1]} points)' for i, n in enumerate(ballot, 1)] if ballot else ['Not submitted'])
        return '\n'.join(lines)

    async def points_report(self, ctx):
        state = ctx.state
        totals = dict.fromkeys(state.get('forced_pool', []), 0)
        counts = {n: [0]*5 for n in totals}
        for ballot in state.get('forced_ballots', {}).values():
            for i, name in enumerate(ballot):
                totals[name] += POINTS[i]
                counts[name][i] += 1
        lines = ['**Player demand points**' + (' · FINAL' if state.get('forced_result') else ' · LIVE (can change)'),
                 'Counts below are 1st / 2nd / 3rd / 4th / 5th choices.']
        for name in sorted(totals, key=lambda n: (totals[n], n)):
            lines.append(f"{priced_name(name, state.get('forced_prices', {}))}: **{totals[name]} points** · " + ' / '.join(map(str, counts[name])))
        if state.get('forced_result'):
            lines.append('\n' + self.results_text(state))
        return '\n'.join(lines)

    def is_pick_phase_complete(self, ctx, drafter=None):
        return bool(ctx.state.get('forced_result'))

    async def expire(self, ctx):
        async with draft_lock(ctx.draft_id):
            state = ctx.state
            if (ctx.draft['status'] != 'active' or state.get('forced_result')
                    or state.get('forced_expiry_announced') or not submission_expired(state)):
                return
            missing = set(entrants(state, state['forced_participants'])) - set(state['forced_ballots'])
            state['forced_expiry_announced'] = True
            ctx.save_state(state)
            channel = ctx.bot.get_channel(SELECTION_CHANNEL)
            if channel:
                await channel.send(f'**Forced Starter — four-hour timer ended. Lists are locked.**\n'
                                   f'**{len(missing)} teams** missed the deadline and will receive random remaining starters.',
                                   allowed_mentions=discord.AllowedMentions.none())
            for uid in missing:
                for member in entrants(state, state['forced_participants'])[uid]:
                    await ctx.dm(int(member), 'Your team’s four-hour Forced Starter timer has ended without a submitted list. '
                                 'Your team will receive a random remaining player when the commissioner closes submissions.')
            await ctx.announce(f'Forced Starter timer ended. Run `!theme close {ctx.draft_id}` to resolve all teams, '
                               f'including **{len(missing)} random fallbacks**.')

    async def resume_timers(self, ctx):
        state = ctx.state
        if ctx.draft['status'] != 'active' or not state.get('forced_opened') or state.get('forced_result'):
            return 0
        if 'forced_deadline' not in state:
            state['forced_deadline'] = int(time.time() + SUBMISSION_SECONDS)
            ctx.save_state(state)
        if submission_expired(state):
            await self.expire(ctx)
            return 0
        _submission_timer.start(ctx.draft_id, (state['forced_deadline'] - time.time()) / 60,
                                lambda: self.expire(ctx))
        return 1

    async def cancel(self, ctx):
        _submission_timer.cancel(ctx.draft_id)

    async def on_timeout(self, ctx, drafter):
        await self.expire(ctx)
