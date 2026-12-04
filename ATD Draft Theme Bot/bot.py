# bot.py — ATD Draft Theme Bot
#
# Generic DM-drafting engine. All theme-specific rules (Pack Draft,
# Anonymous Partner Draft, ...) live in themes/ — this file only routes
# admin commands (run in a server channel) and drafter commands (run in DM)
# to whichever Theme is attached to a given draft. See themes/base.py for
# the plugin interface, and themes/__init__.py to register a new format.

import asyncio
import logging
import re
import time
from datetime import datetime
from datetime import time as dt_time
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

import db
import lotto
import roster
import sheets
import themes
from config import DISCORD_TOKEN, OWNER_ID, OWNER_REPORT_CHANNEL_ID, ROSTER_SPREADSHEET_ID, ROSTER_TAB_NAME
from emoji_map import EMOJI_TEAM_MAP
from themes.base import DraftContext

# !theme reveal <draft> <emoji> (skip-count / position-breakdown lookup) is
# only meaningful in the main ATD server — restricted here rather than via
# has_permissions, since that's already satisfied by any admin in any guild
# the bot happens to be in.
_STATS_LOOKUP_GUILD_ID = 426899646082711563

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')
log = logging.getLogger(__name__)

db.init_db()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix='!', intents=intents, help_command=None)


# ── Roster submission deadline (!theme rostertimer) ─────────────────────────────
# In-memory only, like the pick timers themes/*.py keep — resumed from the
# persisted draft['state']['roster_deadline'] on reconnect, same pattern as
# Theme.resume_timers().
_roster_timers: dict[int, asyncio.Task] = {}


# ── Overnight draft window (Eastern Time) ────────────────────────────────────
# Mirrors ATD Timer Bot's own midnight-close / 10 AM-open window, but applied
# here as a full draft pause/resume rather than a per-timer delay — GMs
# shouldn't be expected to pick between midnight and 10 AM ET. Only drafts
# this job itself paused (state['night_paused']) get auto-resumed; a draft
# the commish paused manually (!pausepackdraft / !theme pause) is left alone
# until they resume it themselves.
_ET = ZoneInfo('America/New_York')


async def _apply_night_pause(draft: dict):
    if draft['theme'] in ('anon_draft', 'anon_budget_draft', 'forced_starter','thanos'):
        return  # These clocks exclude closed hours; drafting stays open.
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    try:
        db.set_draft_status(draft['id'], 'paused')
        db.update_draft_state(draft['id'], {'night_paused': True})
        await theme.cancel(draft_ctx)
        await draft_ctx.announce(
            '🌙 **Draft window closed** (midnight ET) — auto-paused. Resumes automatically at **10:00 AM ET**.'
        )
    except Exception:
        log.exception('_apply_night_pause | failed for draft_id=%s', draft['id'])


async def _apply_morning_resume(draft: dict):
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    try:
        db.set_draft_status(draft['id'], 'active')
        db.update_draft_state(draft['id'], {'night_paused': False})
        resumed = await theme.resume_timers(draft_ctx)
        await draft_ctx.announce(
            f'☀️ **Draft window open** (10:00 AM ET) — auto-resumed, {resumed} timer(s) restarted.'
        )
    except Exception:
        log.exception('_apply_morning_resume | failed for draft_id=%s', draft['id'])


@tasks.loop(time=dt_time(hour=0, minute=0, tzinfo=_ET))
async def _nightly_pause():
    for draft in db.list_drafts(status='active'):
        if draft['theme'] == 'auto_draft':
            continue  # has its own Irish-time window instead — see below
        await _apply_night_pause(draft)


@tasks.loop(time=dt_time(hour=10, minute=0, tzinfo=_ET))
async def _morning_resume():
    for draft in db.list_drafts(status='paused'):
        if draft['theme'] == 'auto_draft':
            continue
        if draft['state'].get('night_paused'):
            await _apply_morning_resume(draft)


# ── Auto Draft overnight window (Irish Time) ─────────────────────────────────
# Same pause/resume shape as the ET window above, but on its own schedule and
# scoped only to auto_draft (excluded from the ET loops above) — this
# format's GMs are international, and unlike every other theme (which only
# gets a silent admin-channel announce()), everyone gets DMed directly plus
# a heads-up in the results channel, since missing the window here costs a
# whole round rather than just a slower pick.
@tasks.loop(seconds=2)
async def _anonymous_clock_cards():
    import clock_presenter
    for draft in db.list_drafts():
        if draft['theme'] in ('anon_budget_draft','thanos') and (draft['status'] in ('active', 'paused') or draft['state'].get('theme_clock_card')):
            try:
                await clock_presenter.publish(bot, draft['id'])
            except Exception:
                log.exception('Theme clock card failed for draft %s', draft['id'])


_IRISH_TZ = ZoneInfo('Europe/Dublin')  # handles IST/GMT DST transitions automatically


async def _auto_draft_announce_everyone(draft: dict, message: str) -> None:
    draft_ctx = DraftContext(bot, draft['id'])
    channel = await themes.auto_draft._results_channel(draft_ctx)
    if channel:
        await channel.send(message)
    for d in db.list_drafters(draft['id']):
        await draft_ctx.dm(d['user_id'], message)


async def _apply_auto_draft_warning(draft: dict):
    try:
        await _auto_draft_announce_everyone(
            draft,
            "⏰ **5 minutes** until Auto Draft pauses for the night (5:00 AM Irish time) — get your list in now if you can!",
        )
    except Exception:
        log.exception('_apply_auto_draft_warning | failed for draft_id=%s', draft['id'])


async def _apply_auto_draft_pause(draft: dict):
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    try:
        # Capture whatever time was actually left on the current round's
        # clock before cancel() wipes round_deadline — stored as a
        # duration (not the stale absolute timestamp) so _apply_auto_draft_
        # resume can pick up with that same amount left, not a fresh hour.
        state = draft_ctx.state
        deadline = state.get('round_deadline')
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining > 0:
                state['paused_remaining_seconds'] = remaining
                draft_ctx.save_state(state)

        db.set_draft_status(draft['id'], 'paused')
        db.update_draft_state(draft['id'], {'night_paused': True})
        await theme.cancel(draft_ctx)
        await _auto_draft_announce_everyone(
            draft,
            "🌙 **Auto Draft paused for the night** (5:00 AM Irish time) — resumes automatically at **3:00 PM Irish "
            "time**, continuing right where this round's clock left off. You can still DM `!list`/`!futurelist` "
            "in the meantime — it just won't resolve until the draft resumes.",
        )
    except Exception:
        log.exception('_apply_auto_draft_pause | failed for draft_id=%s', draft['id'])


async def _apply_auto_draft_resume(draft: dict):
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    try:
        db.set_draft_status(draft['id'], 'active')
        db.update_draft_state(draft['id'], {'night_paused': False})
        # Not theme.resume_timers() on purpose — that method's own DMs are
        # worded for "bot process restarted" (a per-GM "🔄 Reconnected..."
        # message), which would read strangely stacked under the clean
        # "resumed" announce this sends instead. Uses the remaining-time
        # duration _apply_auto_draft_pause stashed, so the clock picks up
        # where it left off instead of granting a fresh hour; falls back
        # to a full window only if that's missing for some reason (e.g. no
        # round was actually open at the moment the pause fired).
        settings = theme._settings(draft_ctx)
        state = draft_ctx.state
        if state.get('round_index', 0) < settings['rounds']:
            teams = state.get('teams', [])
            lists = state.get('lists', {})
            if teams and len(lists) >= len(teams):
                # Submissions stayed open through the pause (see on_list's
                # night_paused check) — if everyone already got their list
                # in overnight, resolve right now instead of opening a
                # fresh clock nobody still needs.
                async with themes.base.draft_lock(draft['id']):
                    await theme._resolve_round(draft_ctx, forced=True)
            else:
                remaining_seconds = state.pop('paused_remaining_seconds', None)
                minutes = (remaining_seconds / 60) if remaining_seconds else settings['response_deadline_minutes']
                theme._start_round_timer(draft_ctx, state, minutes)
        await _auto_draft_announce_everyone(
            draft,
            "☀️ **Auto Draft resumed** (3:00 PM Irish time) — this round's clock continues from right where it left off.",
        )
    except Exception:
        log.exception('_apply_auto_draft_resume | failed for draft_id=%s', draft['id'])


@tasks.loop(time=dt_time(hour=4, minute=55, tzinfo=_IRISH_TZ))
async def _auto_draft_night_warning():
    for draft in db.list_drafts(status='active'):
        if draft['theme'] == 'auto_draft':
            await _apply_auto_draft_warning(draft)


@tasks.loop(time=dt_time(hour=5, minute=0, tzinfo=_IRISH_TZ))
async def _auto_draft_night_pause():
    for draft in db.list_drafts(status='active'):
        if draft['theme'] == 'auto_draft':
            await _apply_auto_draft_pause(draft)


@tasks.loop(time=dt_time(hour=15, minute=0, tzinfo=_IRISH_TZ))
async def _auto_draft_day_resume():
    for draft in db.list_drafts(status='paused'):
        if draft['theme'] == 'auto_draft' and draft['state'].get('night_paused'):
            await _apply_auto_draft_resume(draft)


def _validate_submission(theme, draft_ctx, drafter: dict, picks: list[str], submitted: list[str] | None,
                          price_lookup, budget) -> tuple[bool, list[str]]:
    if not submitted:
        return False, ["nothing to submit"]
    extra_allowed = theme.filler_player_names(draft_ctx)
    ok, errors = roster.validate_roster(picks, submitted, price_lookup, budget, extra_allowed)
    if ok:
        ok, errors = theme.validate_final_roster(draft_ctx, drafter, submitted)
    return ok, errors


async def _attempt_auto_submit(draft: dict, drafter: dict) -> tuple[bool, str]:
    """Tries to submit whatever this drafter currently has arranged (same
    as !submitroster run with no arguments). If that doesn't validate (most
    commonly: over budget), falls back to the theme's best-effort optimizer
    (e.g. Pack Draft builds the highest-value legal roster from their picks
    that still fits) before giving up. Returns (submitted, detail) — detail
    is either a description of what got submitted, or why nothing could be."""
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    picks = db.get_picks(draft['id'], drafter['id'])
    if not theme.requires_roster_submission:
        return theme.roster_ready(draft_ctx, drafter), 'Completed picks are the final roster; no submission needed.'
    price_lookup, budget = theme.roster_requirements(draft_ctx)

    as_arranged = theme.current_roster_list(draft_ctx, drafter)
    ok, errors = _validate_submission(theme, draft_ctx, drafter, picks, as_arranged, price_lookup, budget)
    label = "as arranged"

    if not ok:
        arranged_errors = errors
        optimized = theme.best_affordable_roster(draft_ctx, drafter)
        ok, errors = _validate_submission(theme, draft_ctx, drafter, picks, optimized, price_lookup, budget)
        if ok:
            as_arranged = optimized
            label = "auto-optimized for budget"
        else:
            return False, '; '.join(arranged_errors)

    for linked_id in theme.linked_drafter_ids(draft_ctx, drafter):
        db.set_roster_submitted(linked_id, True)
        db.update_drafter_state(linked_id, {'final_roster': as_arranged})
    await theme.on_roster_submitted(draft_ctx, drafter)
    return True, f"{len(as_arranged)} players ({label})"


async def _resolve_roster_deadline(draft_id: int):
    """Fires once the roster deadline passes — auto-submits whatever's
    arranged (if valid) for every team that hasn't submitted yet, notifies
    each affected GM, and posts a summary to the admin channel."""
    draft = db.get_draft(draft_id)
    if not draft or draft['status'] != 'active':
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft_id)
    if not theme.requires_roster_submission:
        state = draft_ctx.state
        state.pop('roster_deadline', None)
        draft_ctx.save_state(state)
        _roster_timers.pop(draft_id, None)
        return

    seen_keys: set[str] = set()
    auto_submitted: list[str] = []
    still_missing: list[str] = []
    for d in db.list_drafters(draft_id):
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys or d['roster_submitted']:
            continue
        seen_keys.add(key)
        label = (f"Anonymous team {len(seen_keys)}" if draft['theme'] == 'partner_draft'
                 else theme.team_label(draft_ctx, d))
        ok, detail = await _attempt_auto_submit(draft, d)
        if ok:
            auto_submitted.append(f"{label} ({detail})")
            dm_text = f"⏰ Roster deadline hit — your team's roster was auto-submitted as-is ({detail})."
        else:
            still_missing.append(f"{label} — {detail}")
            dm_text = f"⏰ Roster deadline hit and your team still isn't submitted ({detail}). Submit ASAP: `!submitroster`."
        for linked_id in theme.linked_drafter_ids(draft_ctx, d):
            linked = db.get_drafter(linked_id)
            if linked:
                await draft_ctx.dm(linked['user_id'], dm_text)

    state = db.get_draft(draft_id)['state']
    state.pop('roster_deadline', None)
    db.set_draft_state(draft_id, state)
    _roster_timers.pop(draft_id, None)

    admin_channel_id = draft.get('admin_channel_id')
    if admin_channel_id:
        channel = bot.get_channel(admin_channel_id)
        if channel:
            lines = [f"⏰ **Roster deadline reached for {draft['name']}.**"]
            if auto_submitted:
                lines.append("✅ Auto-submitted: " + ', '.join(auto_submitted))
            if still_missing:
                lines.append("❌ Still missing: " + ', '.join(still_missing))
            if not auto_submitted and not still_missing:
                lines.append("Everyone had already submitted.")
            await channel.send('\n'.join(lines))


async def _start_roster_timer(draft_id: int, minutes: float):
    existing = _roster_timers.pop(draft_id, None)
    if existing and not existing.done():
        existing.cancel()

    async def _run():
        try:
            await asyncio.sleep(minutes * 60)
        except asyncio.CancelledError:
            return
        try:
            await _resolve_roster_deadline(draft_id)
        except Exception:
            log.exception('Roster deadline resolution failed for draft_id=%s', draft_id)

    _roster_timers[draft_id] = asyncio.create_task(_run())


# ── Shared lookups ────────────────────────────────────────────────────────────
def _dm_only(ctx) -> bool:
    return isinstance(ctx.channel, discord.DMChannel)


def _not_active_message(draft: dict) -> str:
    """Reply for a picking command (!pick / !list / !msg) blocked because
    the draft isn't 'active' — called out by name (the overnight window)
    when that's why, instead of a bare status string a GM has to guess at.
    Non-picking commands (!swap, !myteam, !mypicks, !add, !pack, ...) have
    no such gate and keep working through a pause either way."""
    if draft['status'] == 'paused' and draft['state'].get('night_paused'):
        return (
            "🌙 The draft window is closed for the night — picking resumes automatically at **10:00 AM ET**. "
            "You can still use `!swap`, `!myteam`, `!mypicks`, etc. in the meantime."
        )
    return f"This draft is currently `{draft['status']}`."


def _list_blocked_message(draft: dict) -> str | None:
    """Like _not_active_message, but specifically for !list/!futurelist —
    unlike every other picking command, these stay open through Auto
    Draft's own overnight auto-pause (night_paused): the round's clock is
    frozen and won't auto-resolve while paused, but there's no reason to
    stop a GM who happens to be online from getting their list in before
    it resumes. A manual commish pause (or anything else non-active) still
    blocks it, same as always. Returns None when submission should be
    allowed through."""
    if draft['status'] == 'active':
        return None
    if draft['status'] == 'paused' and draft['state'].get('night_paused'):
        return None
    return _not_active_message(draft)


def _resolve_draft(arg: str) -> dict | None:
    arg = arg.strip()
    if arg.isdigit():
        draft = db.get_draft(int(arg))
        if draft:
            return draft
    return db.get_draft_by_name(arg)


def _resolve_active_drafter(user_id: int) -> tuple[dict, dict] | None:
    """Returns (draft, drafter) for the user's current draft. If they're
    somehow in more than one active draft at once, picks the most recent —
    proper multi-draft session switching (`!use <id>`) isn't implemented yet."""
    candidates = db.get_active_drafters_for_user(user_id)
    if not candidates:
        return None
    drafter = max(candidates, key=lambda d: d['draft_id'])
    return db.get_draft(drafter['draft_id']), drafter


def _resolve_makeup_drafter(user_id: int) -> tuple[dict, dict] | None:
    """Like _resolve_active_drafter, but also reaches 'complete' drafts —
    Auto Draft's makeup claims never expire, so a GM must still be able to
    use !makeup after the draft has otherwise finished."""
    candidates = db.get_drafters_for_user(user_id, ('setup', 'active', 'paused', 'complete'))
    if not candidates:
        return None
    drafter = max(candidates, key=lambda d: d['draft_id'])
    return db.get_draft(drafter['draft_id']), drafter


def _resolve_roster_drafter(user_id: int, *, read_only: bool = False) -> tuple[dict, dict] | None:
    """Never let an excluded latest draft silently select another draft's roster."""
    candidates = db.get_drafters_for_user(user_id, ('setup', 'active', 'paused', 'complete', 'cancelled'))
    if not candidates:
        return None
    drafter = max(candidates, key=lambda d: d['draft_id'])
    draft = db.get_draft(drafter['draft_id'])
    if draft['status'] == 'cancelled' and not read_only:
        return None
    return draft, drafter


def _resolve_draft_for_channel(channel_id: int) -> dict | None:
    """Most recent draft whose admin channel is this one — lets the
    zero-argument moderator commands (!startpackdraft, !generatepacks, ...)
    work without needing a draft id every time. list_drafts() is newest-first."""
    for d in db.list_drafts():
        if d.get('admin_channel_id') == channel_id:
            return d
    return None


def _parse_settings_kv(text: str) -> dict:
    out = {}
    for token in text.split():
        if '=' not in token:
            continue
        key, _, val = token.partition('=')
        val = val.strip()
        try:
            out[key.strip()] = int(val)
        except ValueError:
            try:
                out[key.strip()] = float(val)
            except ValueError:
                out[key.strip()] = val
    return out


async def _send_chunked(ctx, text: str) -> None:
    """Splits on line boundaries and sends in <=1900-char pieces — a long
    per-team listing (!theme teams/lists/waiver with enough teams) can
    blow well past Discord's 2000-char message limit, which 400s with
    "Invalid Form Body" if sent as one message. Same approach !packstatus
    already uses."""
    chunk = ''
    for line in text.splitlines(keepends=True):
        if len(chunk) + len(line) > 1900:
            await ctx.send(chunk)
            chunk = ''
        chunk += line
    if chunk.strip():
        await ctx.send(chunk)


# ── Admin commands (server channel, administrator only) ────────────────────────
@bot.command(name='theme')
@commands.has_permissions(administrator=True)
async def cmd_theme(ctx, action: str = '', *, rest: str = ''):
    """!theme <list|drafts|create|adddrafter|settings|start|status|pause|resume|reveal|teams|lists|history|setlist|makeup|extend|waiver|available|chances|nudge|closeround> ..."""
    action = action.lower()

    if action in ('pool', 'points', 'close', 'preview', 'duo', 'trio'):
        parts = rest.split(maxsplit=1)
        draft = _resolve_draft(parts[0]) if parts else None
        if not draft or draft['theme'] != 'forced_starter':
            await ctx.send(f'Use `!theme {action} <Forced Starter draft ID>`' +
                           (' followed by player names, one per line.' if action == 'pool' else '.'))
            return
        if not ctx.guild or ctx.guild.id != draft['guild_id'] or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
            await ctx.send(f'Use Forced Starter admin commands in <#{OWNER_REPORT_CHANNEL_ID}>. Lists stay private.')
            return
        theme = themes.get_theme('forced_starter')
        draft_ctx = DraftContext(bot, draft['id'])
        try:
            if action in ('duo', 'trio'):
                result = await theme.set_duo(draft_ctx, ctx.message.mentions)
            elif action == 'pool':
                if len(parts) == 1:
                    result = theme.pool_text(draft_ctx)
                else:
                    result = await theme.set_pool(draft_ctx, parts[1])
            elif action == 'points':
                result = await theme.points_report(draft_ctx)
            elif action == 'preview':
                result = await theme.preview(draft_ctx)
            else:
                result = await theme.close(draft_ctx)
            await _send_chunked(ctx, result)
        except ValueError as exc:
            await ctx.send(str(exc))
        return

    if action in ('phase','snapped'):
        draft=_resolve_draft(rest)
        if not draft or draft['theme']!='thanos' or not ctx.guild or draft['guild_id']!=ctx.guild.id:
            await ctx.send(f'Use `!theme {action} <Thanos draft ID>` in its server.')
            return
        await _send_chunked(ctx,themes.get_theme('thanos').report(DraftContext(bot,draft['id']),snapped=action=='snapped'))
        return

    if action == 'timer':
        if ctx.author.id != OWNER_ID:
            return
        parts = rest.split()
        if len(parts) != 2 or not parts[1].isdigit():
            await ctx.send('Usage: `!theme timer <draft ID> <Timer Bot channel ID>` before starting the draft.')
            return
        draft = _resolve_draft(parts[0])
        if not draft or draft['theme'] not in ('anon_budget_draft', 'partner_draft','thanos'):
            await ctx.send('Choose an Anonymous Budget or Partner draft.')
            return
        if draft['status'] != 'setup':
            await ctx.send('Link the timer before starting the draft.')
            return
        channel = bot.get_channel(int(parts[1]))
        if not channel or not ctx.guild or channel.guild.id != draft['guild_id']:
            await ctx.send('Choose a draft channel in the same server that this bot can access.')
            return
        db.update_draft_state(draft['id'], {'timer_channel_id': channel.id})
        mode = 'thanos' if draft['theme']=='thanos' else 'partner' if draft['theme'] == 'partner_draft' else 'anon'
        await ctx.send(f'Timer channel linked. In <#{channel.id}>, run `!timermode {mode}` then `!timerlink {draft["id"]}` before starting Theme Bot.')
        return

    if action == 'list':
        lines = [f"• `{key}` — {t.display_name}" for key, t in themes.REGISTRY.items()]
        await ctx.send('**Available themes:**\n' + '\n'.join(lines))
        return

    if action == 'drafts':
        guild_id = ctx.guild.id if ctx.guild else None
        found = db.list_drafts(guild_id=guild_id)
        if not found:
            await ctx.send('No drafts created in this server yet. Try `!theme create <theme_key> <name>`.')
            return
        lines = [f"• id `{d['id']}` — **{d['name']}** — theme `{d['theme']}` — status `{d['status']}`" for d in found]
        await ctx.send('**Drafts in this server:**\n' + '\n'.join(lines))
        return

    if action == 'create':
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            await ctx.send('Usage: `!theme create <theme_key> <draft name>`')
            return
        theme_key, name = parts[0], parts[1]
        if theme_key not in themes.REGISTRY:
            await ctx.send(f"❌ Unknown theme `{theme_key}`. Try `!theme list`.")
            return
        draft_id = db.create_draft(
            guild_id=ctx.guild.id if ctx.guild else None,
            admin_channel_id=ctx.channel.id,
            theme=theme_key,
            name=name,
            settings=themes.REGISTRY[theme_key].default_settings(),
        )
        await ctx.send(f"✅ Created draft **{name}** (id `{draft_id}`, theme `{theme_key}`). Add drafters with `!theme adddrafter {draft_id} @user`.")
        return

    if action == 'adddrafter':
        parts = rest.split(maxsplit=1)
        if not parts or not ctx.message.mentions:
            await ctx.send('Usage: `!theme adddrafter <draft_id_or_name> @user`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        if draft['theme'] == 'forced_starter' and draft['state'].get('forced_opened'):
            await ctx.send('Forced Starter participants are locked after submissions open. Existing lists were kept.')
            return
        if draft['theme'] == 'forced_starter':
            try:
                result = await themes.get_theme('forced_starter').register_teams(
                    DraftContext(bot, draft['id']), parts[1] if len(parts) > 1 else '', ctx.message.mentions)
                await ctx.send(result)
            except ValueError as exc:
                await ctx.send(str(exc))
            return
        member = ctx.message.mentions[0]
        existing = db.get_drafter_by_user(draft['id'], member.id)
        if existing:
            await ctx.send(f"⚠️ {member.display_name} is already in this draft.")
            return
        seat = len(db.list_drafters(draft['id']))
        db.add_drafter(draft['id'], member.id, member.display_name, seat_index=seat)
        await ctx.send(f"✅ Added **{member.display_name}** to draft **{draft['name']}** (seat {seat}).")
        return

    if action == 'settings':
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            await ctx.send('Usage: `!theme settings <draft_id_or_name> key=value key2=value2 ...`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        patch = _parse_settings_kv(parts[1])
        if not patch:
            await ctx.send('No `key=value` pairs found.')
            return
        db.update_draft_settings(draft['id'], patch)
        await ctx.send(f"✅ Updated settings: `{patch}`")
        return

    if action == 'start':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme start <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        draft_ctx = DraftContext(bot, draft['id'])
        try:
            summary = await theme.start(draft_ctx)
        except ValueError as e:
            await ctx.send(f"❌ Can't start: {e}")
            return
        db.set_draft_status(draft['id'], 'active')
        await ctx.send(f"🚀 {summary}")
        return

    if action == 'status':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme status <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        drafters = db.list_drafters(draft['id'])
        lines = [
            f"**{draft['name']}** (id `{draft['id']}`) — theme `{draft['theme']}` — status `{draft['status']}`",
        ]
        for d in drafters:
            picks = len(db.get_picks(draft['id'], d['id']))
            if themes.get_theme(draft['theme']).requires_roster_submission:
                submitted = '✅' if d['roster_submitted'] else '—'
                lines.append(f"  • {d['display_name']} — {picks} picks — roster submitted: {submitted}")
            else:
                lines.append(f"  • {d['display_name']} — {picks} picks — no roster submission needed")
        await ctx.send('\n'.join(lines))
        return

    if action == 'team':
        parts = rest.split(maxsplit=1)
        if len(parts) < 2 or not ctx.message.mentions:
            await ctx.send('Usage: `!theme team <draft_id_or_name> @user` — looks up what team/division a GM is on, and re-DMs it to them (e.g. to confirm they\'ve fixed their DM settings after a failed send).')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        member = ctx.message.mentions[0]
        drafter = db.get_drafter_by_user(draft['id'], member.id)
        if not drafter:
            await ctx.send(f"❌ {member.display_name} isn't in this draft.")
            return
        theme = themes.get_theme(draft['theme'])
        draft_ctx = DraftContext(bot, draft['id'])
        label = theme.team_label(draft_ctx, drafter)
        if draft['theme'] == 'partner_draft' and draft['status'] != 'complete':
            role = drafter['state'].get('pair_role', '?').upper()
            label = f'Anonymous team — Partner {role}'
        div_idx = drafter.get('division')
        div_part = f" in {theme.division_label(draft_ctx, div_idx)}" if div_idx is not None else ''
        delivered = await draft_ctx.dm(
            member.id,
            f"🏀 You're drafting{div_part} — your team is **{label}**.\n"
            f"⚠️ Keep this to yourself until seeding is public — disclosing your team early costs you 5 wins.",
        )
        status = '✅ Re-sent via DM — their DMs are open again.' if delivered else "❌ Still couldn't DM them — DMs are still closed/blocked."
        await ctx.send(f"**{member.display_name}** is drafting **{label}**{div_part}.\n{status}")
        return

    if action in ('pause', 'resume'):
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send(f'Usage: `!theme {action} <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        draft_ctx = DraftContext(bot, draft['id'])
        if action == 'pause':
            db.set_draft_status(draft['id'], 'paused')
            db.update_draft_state(draft['id'], {'night_paused': False})  # manual pause, not the overnight window job
            await theme.cancel(draft_ctx)  # stop in-memory timers too — pausing shouldn't leave one ticking toward an auto-pick
            await ctx.send("⏸️ Paused — timers stopped.")
        else:
            db.set_draft_status(draft['id'], 'active')
            db.update_draft_state(draft['id'], {'night_paused': False})
            resumed = await theme.resume_timers(draft_ctx)
            await ctx.send(f"▶️ Resumed — {resumed} timer(s) restarted.")
        return

    if action == 'reveal':
        parts = rest.split(maxsplit=1)
        # Only branch into the stats lookup when the first token is a bare
        # draft ID — a multi-word draft NAME (e.g. "ATD 110 - Pack Draft")
        # would otherwise get its first space mistaken for the id/emoji
        # boundary and silently truncated into the wrong draft reference.
        if len(parts) == 2 and parts[0].isdigit():
            await _reveal_team_stats(ctx, parts[0], parts[1])
        else:
            await _reveal_draft(ctx, rest)
        return

    if action == 'cancel':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme cancel <draft_id_or_name>`')
            return
        if draft['status'] == 'cancelled':
            await ctx.send(f"**{draft['name']}** is already cancelled.")
            return
        theme = themes.get_theme(draft['theme'])
        await theme.cancel(DraftContext(bot, draft['id']))
        db.set_draft_status(draft['id'], 'cancelled')
        await ctx.send(f"🛑 Draft **{draft['name']}** cancelled — no further picks or timers will fire. It stays on record; `!theme create` a new one to start over.")
        return

    if action == 'teams':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme teams <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.list_teams(DraftContext(bot, draft['id']))
        await _send_chunked(ctx, result)
        return

    if action == 'waiver':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme waiver <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.show_waiver_order(DraftContext(bot, draft['id']))
        await _send_chunked(ctx, result)
        return

    if action == 'available':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme available <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        header, all_lines = await theme.available_players(DraftContext(bot, draft['id']))
        if not all_lines:
            await ctx.send(header)
            return
        page_size = 20
        total_pages = max(1, (len(all_lines) + page_size - 1) // page_size)
        pages = []
        for i in range(0, len(all_lines), page_size):
            chunk = all_lines[i:i + page_size]
            embed = discord.Embed(title=header, description='\n'.join(chunk), color=discord.Color.blue())
            embed.set_footer(text=f"Page {i // page_size + 1}/{total_pages}")
            pages.append(embed)
        view = _RosterPager(pages, ctx.author.id)
        view.message = await ctx.send(embed=pages[0], view=view)
        return

    if action == 'lists':
        rest_stripped = rest.strip()
        draft_arg, round_arg = rest_stripped, None
        tail = rest_stripped.rsplit(maxsplit=1)
        if len(tail) == 2 and tail[1].isdigit():
            draft_arg, round_arg = tail[0], int(tail[1])
        draft = _resolve_draft(draft_arg)
        if not draft:
            await ctx.send('Usage: `!theme lists <draft_id_or_name> [round#]`')
            return
        if draft['theme'] == 'forced_starter' and (not ctx.guild or ctx.guild.id != draft['guild_id'] or ctx.channel.id != OWNER_REPORT_CHANNEL_ID):
            await ctx.send(f'View private Forced Starter lists in <#{OWNER_REPORT_CHANNEL_ID}>.')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.current_round_lists(DraftContext(bot, draft['id']), round_arg)
        await _send_chunked(ctx, result)
        return

    if action == 'history':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme history <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.full_history(DraftContext(bot, draft['id']))
        await _send_chunked(ctx, result)
        return

    if action == 'setlist':
        parts = rest.split(maxsplit=2)
        if len(parts) < 3:
            await ctx.send('Usage: `!theme setlist <draft_id_or_name> <team#/logo/@GM> <player list>`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        theme = themes.get_theme(draft['theme'])
        if draft['theme'] == 'forced_starter':
            if not ctx.guild or ctx.guild.id != draft['guild_id'] or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
                await ctx.send(f'Use Forced Starter admin commands in <#{OWNER_REPORT_CHANNEL_ID}>. Lists stay private.')
                return
        result = await theme.admin_submit_list(DraftContext(bot, draft['id'], message=ctx.message), parts[1], parts[2])
        await ctx.send(result)
        return

    if action == 'makeup':
        parts = rest.split(maxsplit=2)
        if len(parts) < 3:
            await ctx.send('Usage: `!theme makeup <draft_id_or_name> <team#/logo/@GM> <player name>`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.admin_claim_makeup(DraftContext(bot, draft['id']), parts[1], parts[2])
        await ctx.send(result)
        return

    if action == 'extend':
        parts = rest.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].replace('.', '', 1).isdigit():
            await ctx.send('Usage: `!theme extend <draft_id_or_name> <minutes>`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.extend_round(DraftContext(bot, draft['id']), float(parts[1]))
        await ctx.send(result)
        return

    if action == 'chances':
        parts = rest.split(maxsplit=2)
        if len(parts) < 3:
            await ctx.send('Usage: `!theme chances <draft_id_or_name> <team#/logo/@GM> <player name>`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.check_chances(DraftContext(bot, draft['id']), parts[1], parts[2])
        await ctx.send(result)
        return

    if action == 'nudge':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme nudge <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.nudge_missing(DraftContext(bot, draft['id']))
        await ctx.send(result)
        return

    if action == 'closeround':
        draft = _resolve_draft(rest)
        if not draft:
            await ctx.send('Usage: `!theme closeround <draft_id_or_name>`')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.close_window(DraftContext(bot, draft['id']))
        await ctx.send(result)
        return

    if action == 'rostertimer':
        parts = rest.split()
        if len(parts) < 2:
            await ctx.send('Usage: `!theme rostertimer <draft_id_or_name> <minutes>` (or `... cancel` to clear it).')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return

        if parts[1].lower() == 'cancel':
            existing = _roster_timers.pop(draft['id'], None)
            if existing and not existing.done():
                existing.cancel()
            state = draft['state']
            had_one = state.pop('roster_deadline', None) is not None
            db.set_draft_state(draft['id'], state)
            await ctx.send(f"🗑️ Roster deadline cleared for **{draft['name']}**." if had_one else f"**{draft['name']}** didn't have a roster deadline set.")
            return

        try:
            minutes = float(parts[1])
        except ValueError:
            await ctx.send('Minutes must be a number (or `cancel`).')
            return
        if minutes <= 0:
            await ctx.send('Minutes must be positive.')
            return

        theme = themes.get_theme(draft['theme'])
        draft_ctx = DraftContext(bot, draft['id'])
        if not theme.requires_roster_submission:
            await ctx.send('No roster deadline is needed for this format. Completed picks are the final rosters.')
            return
        if not theme.is_pick_phase_complete(draft_ctx):
            await ctx.send("⚠️ Picking isn't finished yet — you can still set a deadline, but nobody can `!submitroster` until everyone's done picking.")

        deadline_ts = int(time.time() + minutes * 60)
        state = draft['state']
        state['roster_deadline'] = deadline_ts
        db.set_draft_state(draft['id'], state)
        await _start_roster_timer(draft['id'], minutes)

        seen_keys: set[str] = set()
        notified = 0
        for d in db.list_drafters(draft['id']):
            key = theme.team_key(draft_ctx, d)
            if key in seen_keys or d['roster_submitted']:
                continue
            seen_keys.add(key)
            for linked_id in theme.linked_drafter_ids(draft_ctx, d):
                linked = db.get_drafter(linked_id)
                if linked:
                    await draft_ctx.dm(
                        linked['user_id'],
                        f"⏰ You have until <t:{deadline_ts}:R> to submit your final roster (`!submitroster`) — "
                        f"whatever you have arranged when time's up gets auto-submitted for you if it's valid.",
                    )
                    notified += 1
        await ctx.send(f"⏰ Roster deadline set for **{draft['name']}**: <t:{deadline_ts}:R> ({notified} GM(s) notified).")
        return

    if action == 'divisionname':
        parts = rest.split(maxsplit=2)
        if len(parts) < 3:
            await ctx.send('Usage: `!theme divisionname <draft_id_or_name> <division_letter_or_number> <new name>`')
            return
        draft = _resolve_draft(parts[0])
        if not draft:
            await ctx.send('❌ Draft not found.')
            return
        theme = themes.get_theme(draft['theme'])
        result = await theme.set_division_name(DraftContext(bot, draft['id']), parts[1], parts[2])
        await ctx.send(result)
        return

    await ctx.send(
        "Usage: `!theme <list|drafts|create|adddrafter|settings|start|status|pause|resume|reveal|cancel|rostertimer|divisionname|teams|lists|history|setlist|makeup|extend|waiver|available|chances|nudge|closeround> ...`\n"
        "Type `!help` for the full reference."
    )


# ── Anonymous Draft / Anonymous Budget Draft admin commands ─────────────────────
@bot.command(name='setteams')
async def cmd_setteams(ctx, draft_ref: str = '', *, text: str = ''):
    """!setteams <draft_id_or_name> — owner DM/private channel. One team per line after
    the draft id: `1. 🦅 - @GM1 @GM2`. Carries the secret logo->GM mapping,
    so server use is restricted to the configured private owner channel."""
    if ctx.author.id != OWNER_ID:
        return
    if ctx.guild:
        if not OWNER_REPORT_CHANNEL_ID or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
            await ctx.send('Use your configured private owner channel or DM me to set secret teams.')
            return
        if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
            await ctx.send('Hide this channel from @everyone before setting secret teams.')
            return
    if not draft_ref or not text.strip():
        await ctx.send(
            'Usage (private owner channel or DM):\n```\n!setteams <draft_id_or_name>\n1. 🦅 - @GM1\n2. 🐻 - @GM2 @GM3\n```'
        )
        return
    draft = _resolve_draft(draft_ref)
    if not draft:
        await ctx.send('❌ Draft not found.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.setup_teams(DraftContext(bot, draft['id']), text)
    await ctx.send(result)


@bot.command(name='anonaddgm')
async def cmd_anonaddgm(ctx, *, text: str = ''):
    import member_admin
    await member_admin.execute(ctx, bot, text)


@bot.command(name='anonreplacegm')
async def cmd_anonreplacegm(ctx, *, text: str = ''):
    import member_admin
    await member_admin.execute(ctx, bot, text, replace=True)


@bot.command(name='anonremovegm')
async def cmd_anonremovegm(ctx, *, text: str = ''):
    import member_admin
    await member_admin.remove(ctx, text)


@bot.command(name='setwaiver')
@commands.has_permissions(administrator=True)
async def cmd_setwaiver(ctx, draft_ref: str = '', *, text: str = ''):
    """!setwaiver <draft_id_or_name> — admin override: paste one team per
    line, in the new tiebreaker waiver order (Auto Draft): `1. 🦅 - @GM1`.
    No secrecy here (unlike !setteams), so this works in a normal server
    channel — paste an actual lottery result straight from wherever it
    was posted."""
    if not draft_ref or not text.strip():
        await ctx.send(
            'Usage:\n```\n!setwaiver <draft_id_or_name>\n1. 🦅 - @GM1\n2. 🐻 - @GM2 @GM3\n```'
        )
        return
    draft = _resolve_draft(draft_ref)
    if not draft:
        await ctx.send('❌ Draft not found.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.set_waiver_order(DraftContext(bot, draft['id']), text)
    await ctx.send(result)


@bot.command(name='timeron', aliases=['timeroff'])
async def cmd_anontimers(ctx, *, draft_ref: str = ''):
    if not draft_ref and ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        return  # Bare commands in a linked selection channel belong to Timer Bot.
    if ctx.author.id != OWNER_ID:
        await ctx.send('Only the bot owner can change anonymous draft timers.')
        return
    if not ctx.guild:
        await ctx.send('Run this in the draft selection channel or your private channel, with a draft ID.')
        return
    draft = _resolve_draft(draft_ref) if draft_ref else _resolve_draft_for_channel(ctx.channel.id)
    if not draft and not draft_ref:
        matches = [d for d in db.list_drafts(guild_id=ctx.guild.id, status='active')
                   if d['theme'] in ('anon_draft', 'anon_budget_draft','thanos') and d['state'].get('timer_channel_id') == ctx.channel.id]
        draft = matches[0] if len(matches) == 1 else None
    if not draft or draft['guild_id'] != ctx.guild.id:
        await ctx.send('Specify the draft: `!timeron <draft ID>` or `!timeroff <draft ID>`.')
        return
    import anon_clock
    enabled = ctx.invoked_with == 'timeron'
    try:
        await anon_clock.toggle(bot, draft['id'], ctx.author.id, enabled)
    except ValueError as exc:
        await ctx.send(str(exc))
        return
    await ctx.send('Timers '+('on: remaining time resumes during 10am\u2013midnight ET.' if enabled else
                             'off: picks and next-team DMs continue; no automatic expiry.'))


@bot.command(name='anonpick')
async def cmd_anonpick(ctx, draft_ref: str = '', team_ref: str = '', *, text: str = ''):
    """Owner-only pick for an anonymous team, exclusively in the private channel."""
    if ctx.author.id != OWNER_ID:
        await ctx.send('Only the bot owner can use `!anonpick`.')
        return
    if not ctx.guild or not OWNER_REPORT_CHANNEL_ID or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        await ctx.send(f'Use `!anonpick` only in <#{OWNER_REPORT_CHANNEL_ID}>.')
        return
    if not draft_ref or not team_ref or not text.strip():
        await ctx.send('Usage: `!anonpick <draft ID> <team emoji/number> <player> [year] <price>`')
        return
    draft = _resolve_draft(draft_ref)
    if not draft:
        await ctx.send('Draft not found.')
        return
    import owner_picks
    reply = await owner_picks.submit(bot, draft['id'], ctx.author.id, ctx.channel.id, ctx.guild.id,
                                     team_ref, text, ctx.message.id)
    await ctx.send(embed=discord.Embed(title='Owner pick', description=reply, color=0x3498DB),
                   allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='anonoverride')
async def cmd_anonoverride(ctx, draft_ref: str = '', pick_number: str = '', *, team_ref: str = ''):
    """!anonoverride <draft_id_or_name> <pick_number> <team_number_or_logo> —
    safety valve if this bot's pick-number-to-team tracking ever drifts from
    Timer Bot's actual state."""
    if ctx.author.id != OWNER_ID:
        return
    if not draft_ref or not pick_number.isdigit() or not team_ref.strip():
        await ctx.send('Usage: `!anonoverride <draft_id_or_name> <pick_number> <team_number_or_logo>`')
        return
    draft = _resolve_draft(draft_ref)
    if not draft:
        await ctx.send('❌ Draft not found.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.override_pick(DraftContext(bot, draft['id']), int(pick_number), team_ref.strip())
    await ctx.send(result)


async def _reveal_draft(ctx, arg: str):
    draft = _resolve_draft(arg)
    if not draft:
        await ctx.send('Usage: `!theme reveal <draft_id_or_name>`')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    if not theme.is_pick_phase_complete(draft_ctx):
        await ctx.send("❌ Not everyone has finished picking yet — check `!theme status`.")
        return

    teams: dict[str, list] = {}
    team_divisions: dict[str, int | None] = {}
    missing: list[str] = []
    seen_keys: set[str] = set()
    for d in db.list_drafters(draft['id']):
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        label = theme.team_label(draft_ctx, d)
        if not theme.roster_ready(draft_ctx, d):
            missing.append(label)
            continue

        rows = theme.final_roster_rows(draft_ctx, d)
        div_idx = d.get('division')
        final_label = label
        if label in teams:
            # Two DIFFERENT teams (different division/seat) can land on the
            # identical team_label/team_name — e.g. two divisions both
            # independently assigned a GM "Indiana Pacers". `teams` is
            # keyed by label for the sheet header, so an unqualified second
            # occurrence silently overwrote the first team's whole column.
            # Confirmed live: reveal wrote 39 columns instead of 40 for
            # exactly this reason. Tag BOTH occurrences with their division
            # the moment a collision shows up, so neither looks like "the"
            # team and both actually make it onto the sheet.
            prior_div = team_divisions.pop(label, None)
            if prior_div is not None:
                teams[f"{label} ({theme.division_label(draft_ctx, prior_div)})"] = teams.pop(label)
            final_label = f"{label} ({theme.division_label(draft_ctx, div_idx)})" if div_idx is not None else f"{label} (2)"
        teams[final_label] = rows
        team_divisions[final_label] = div_idx

    if missing:
        if draft['theme'] == 'partner_draft':
            await ctx.send(f'Waiting on roster submissions from {len(missing)} anonymous teams.')
        else:
            await ctx.send('❌ Waiting on roster submissions from: ' + ', '.join(missing))
        return
    if not teams:
        await ctx.send('❌ No submitted rosters to reveal yet.')
        return

    loop = asyncio.get_running_loop()
    try:
        tab_name = await loop.run_in_executor(
            None, sheets.write_draft_results, ROSTER_SPREADSHEET_ID, draft['name'] or ROSTER_TAB_NAME, teams
        )
    except Exception as e:
        log.exception('Reveal | sheet write failed')
        await ctx.send(f"❌ Failed writing to the team sheet: `{e}`")
        return

    db.set_draft_status(draft['id'], 'complete')
    db.update_draft_state(draft['id'], {'identities_revealed': True, 'revealed_at': db._now()})
    await ctx.send(f"🎉 **Draft revealed!** Results written to tab **{tab_name}**.")
    for d in db.list_drafters(draft['id']):
        roster_list = (theme.final_roster_rows(draft_ctx, d) if not theme.requires_roster_submission
                       else d['state'].get('final_roster'))
        if roster_list:
            await draft_ctx.dm(d['user_id'], f"🏁 The draft has been revealed! Your final roster:\n" + '\n'.join(f'• {p}' for p in roster_list))


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _average_pick_gap_seconds(timestamps: list) -> float | None:
    """Elapsed time between a team's own consecutive picks. The draft
    auto-pauses overnight, which would otherwise inflate this with a
    multi-hour gap that has nothing to do with how long the GM actually
    took — a gap more than 3x the (outlier-resistant) median is treated as
    a pause/idle stretch and dropped rather than averaged in."""
    if len(timestamps) < 2:
        return None
    gaps = [(timestamps[i] - timestamps[i - 1]).total_seconds() for i in range(1, len(timestamps))]
    gaps = [g for g in gaps if g > 0]
    if not gaps:
        return None
    sorted_gaps = sorted(gaps)
    n = len(sorted_gaps)
    median = sorted_gaps[n // 2] if n % 2 else (sorted_gaps[n // 2 - 1] + sorted_gaps[n // 2]) / 2
    filtered = [g for g in gaps if median <= 0 or g <= median * 3]
    if not filtered:
        filtered = gaps
    return sum(filtered) / len(filtered)


async def _dm_excerpts(user_id: int, limit: int = 3) -> list[str]:
    """A few of this GM's own recent DM messages to the bot — real
    conversation, not command attempts, for the reveal-stats embed's flavor
    section. Best-effort: empty on any failure (DMs closed, no shared
    history, etc.), never raises."""
    try:
        user = bot.get_user(user_id) or await bot.fetch_user(user_id)
        channel = user.dm_channel or await user.create_dm()
        found = []
        async for msg in channel.history(limit=200):
            if msg.author.id != user_id:
                continue
            text = msg.content.strip()
            # "!" is this bot's real prefix; "/" isn't a real command here,
            # but GMs sometimes type it out of slash-command habit (e.g.
            # "/swap Cowens/ Pippen") -- filter both so a mistyped command
            # doesn't slip through as if it were a genuine remark.
            if not text or text.startswith('!') or text.startswith('/'):
                continue
            found.append(text)
            if len(found) >= limit:
                break
        return found
    except (discord.HTTPException, discord.Forbidden, AttributeError):
        return []


async def _reveal_team_stats(ctx, draft_ref: str, emoji_text: str):
    """!theme reveal <draft> <emoji> — not the full-draft reveal (that's the
    single-argument form); looks up ONE team by its logo and shows a
    scouting-report-style summary: skip count, average pick time, budget
    spent, and a couple of their own real DM messages for flavor.
    Main-server only — every other admin command here works from any guild
    an admin has permission in, but this one's restricted to where it's
    actually used."""
    if not ctx.guild or ctx.guild.id != _STATS_LOOKUP_GUILD_ID:
        await ctx.send('❌ This command only works in the main server.')
        return
    draft = _resolve_draft(draft_ref)
    if not draft:
        await ctx.send('❌ Draft not found.')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    team_name = theme.resolve_team_logo(emoji_text.strip())

    seen_keys: set[str] = set()
    matches: list[dict] = []
    for d in db.list_drafters(draft['id']):
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        if theme.team_label(draft_ctx, d) == team_name:
            matches.append(d)

    if not matches:
        await ctx.send(f"❌ No team found matching {emoji_text} (resolved to **{team_name}**).")
        return

    if len(matches) > 1:
        await ctx.send(f"⚠️ {len(matches)} teams share the name/logo **{team_name}** — showing all of them.")

    emoji_name = None
    m = re.search(r'<a?:(\w+):(\d+)>', emoji_text)
    if m:
        emoji_name = m.group(1)
    elif emoji_text.strip():
        emoji_name = emoji_text.strip()
        # Same shortcode-colon stripping as resolve_team_logo — a bare
        # ":Blazers:" needs its colons stripped before matching the
        # guild's real emoji name ("Blazers"), same reasoning as above.
        if len(emoji_name) > 2 and emoji_name.startswith(':') and emoji_name.endswith(':'):
            emoji_name = emoji_name[1:-1]
    emoji_obj = discord.utils.get(ctx.guild.emojis, name=emoji_name) if emoji_name else None

    price_lookup, budget = theme.roster_requirements(draft_ctx)

    for d in matches:
        linked_ids = theme.linked_drafter_ids(draft_ctx, d)
        linked = [l for l in (db.get_drafter(lid) for lid in linked_ids) if l]
        # Only one member of a duo/trio actually accrues skip_count (see
        # _commit_pick) — the rest sit at 0, so take whichever is highest
        # rather than assuming a particular member is "the" primary.
        skip_count = max((l['skip_count'] for l in linked), default=0)
        gm_names = ', '.join(l['display_name'] for l in linked) or d['display_name']

        picks = db.get_picks(draft['id'], d['id'])
        timestamps = db.get_pick_timestamps(draft['id'], d['id'])
        avg_gap = _average_pick_gap_seconds(timestamps)

        embed = discord.Embed(
            title=f"{str(emoji_obj) + ' ' if emoji_obj else ''}{team_name}",
            color=discord.Color.gold(),
        )
        if emoji_obj:
            embed.set_thumbnail(url=emoji_obj.url)
        embed.add_field(name='GM(s)', value=gm_names, inline=False)
        embed.add_field(name='Skipped', value=f"{skip_count} time(s)", inline=True)
        embed.add_field(name='Avg. pick time', value=_format_duration(avg_gap) if avg_gap is not None else '—', inline=True)

        if price_lookup and picks:
            priced = [(p, price_lookup.get(p) or price_lookup.get(p.lower())) for p in picks]
            priced = [(p, pr) for p, pr in priced if pr is not None]
            total = sum(pr for _p, pr in priced)
            budget_str = f"${total:.0f} / ${budget:.0f}" if budget else f"${total:.0f}"
            embed.add_field(name='Spent', value=f"{budget_str} ({len(picks)} picks)", inline=True)
            if priced:
                best_player, best_price = max(priced, key=lambda x: x[1])
                embed.add_field(name='Best pick', value=f"{best_player} — ${best_price:.0f}", inline=True)
        else:
            embed.add_field(name='Picks', value=str(len(picks)), inline=True)

        excerpts = await _dm_excerpts(linked[0]['user_id']) if linked else []
        embed.add_field(
            name='From their DMs',
            value='\n'.join(f"> {e[:200]}" for e in excerpts) if excerpts else '_Nothing on file._',
            inline=False,
        )
        embed.set_footer(text=draft['name'])
        await ctx.send(embed=embed)


# ── Pack Draft literal moderator commands ───────────────────────────────────────
# Thin wrappers over the theme hooks, kept as their own top-level commands
# (rather than folded into `!theme <verb>`) since the format's own spec names
# them explicitly and they resolve the draft implicitly from the channel —
# no draft id needed, mirroring how ATD Timer Bot resolves sessions by channel.
@bot.command(name='importorder')
@commands.has_permissions(administrator=True)
async def cmd_importorder(ctx, division: str = ''):
    """!importorder <division> — reply to that division's lotto message to set draft order, division, and
    each seat's team name (e.g. `1. Philadelphia 76ers - @Alice`)."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet — run `!theme create pack_draft <name>` first.')
        return
    if not division:
        await ctx.send('Usage: reply to the lotto message with `!importorder <division>` (e.g. `!importorder A`).')
        return
    if not ctx.message.reference:
        await ctx.send('Reply directly to the lotto message with this command.')
        return
    try:
        ref_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
    except Exception as e:
        await ctx.send(f"❌ Couldn't fetch the replied message: {e}")
        return
    team_lines = lotto.parse_team_lines(ref_msg.content)
    if not team_lines:
        await ctx.send('No valid lotto lines found in that message.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.import_draft_order(DraftContext(bot, draft['id']), division, team_lines)
    await ctx.send(result)


@bot.command(name='generatepacks')
@commands.has_permissions(administrator=True)
async def cmd_generatepacks(ctx, division: str = ''):
    """!generatepacks <division> — auto-generate that division's packs from the ADP sheet."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    if not division:
        await ctx.send('Usage: `!generatepacks <division>` (e.g. `!generatepacks A`).')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.generate_packs(DraftContext(bot, draft['id']), division)
    await ctx.send(result)


@bot.command(name='loadpacks')
@commands.has_permissions(administrator=True)
async def cmd_loadpacks(ctx, division: str = '', *, text: str = ''):
    """!loadpacks <division> then Pack N: Player, Player, ... lines — manually supply packs."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    if not division or not text:
        await ctx.send('Usage:\n```\n!loadpacks A\nPack 1: Player One, Player Two, ...\nPack 2: ...\n```')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.load_packs(DraftContext(bot, draft['id']), division, text)
    await ctx.send(result)


@bot.command(name='startpackdraft')
@commands.has_permissions(administrator=True)
async def cmd_startpackdraft(ctx):
    """!startpackdraft — start the pack draft set up in this channel."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    try:
        summary = await theme.start(draft_ctx)
    except ValueError as e:
        await ctx.send(f"❌ Can't start: {e}")
        return
    db.set_draft_status(draft['id'], 'active')
    await ctx.send(f"🚀 {summary}")


@bot.command(name='pausepackdraft')
@commands.has_permissions(administrator=True)
async def cmd_pausepackdraft(ctx):
    """!pausepackdraft — pause the pack draft set up in this channel."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    db.set_draft_status(draft['id'], 'paused')
    db.update_draft_state(draft['id'], {'night_paused': False})  # manual pause, not the overnight window job
    theme = themes.get_theme(draft['theme'])
    await theme.cancel(DraftContext(bot, draft['id']))  # stop in-memory timers too — pausing shouldn't leave one ticking toward an auto-pick
    await ctx.send('⏸️ Paused — timers stopped.')


@bot.command(name='resumepackdraft')
@commands.has_permissions(administrator=True)
async def cmd_resumepackdraft(ctx):
    """!resumepackdraft — resume the pack draft set up in this channel."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    db.set_draft_status(draft['id'], 'active')
    db.update_draft_state(draft['id'], {'night_paused': False})
    theme = themes.get_theme(draft['theme'])
    resumed = await theme.resume_timers(DraftContext(bot, draft['id']))
    await ctx.send(f'▶️ Resumed — {resumed} timer(s) restarted.')


@bot.command(name='packskip')
@commands.has_permissions(administrator=True)
async def cmd_packskip(ctx, *, target: str = ''):
    """!packskip @user — force-skip a drafter's current pick, same as a timeout."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    if not ctx.message.mentions:
        await ctx.send('Usage: `!packskip @user`')
        return
    member = ctx.message.mentions[0]
    drafter = db.get_drafter_by_user(draft['id'], member.id)
    if not drafter:
        await ctx.send(f"❌ {member.display_name} isn't in this draft.")
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.force_skip(DraftContext(bot, draft['id']), drafter)
    await ctx.send(result)


@bot.command(name='addteammate')
@commands.has_permissions(administrator=True)
async def cmd_addteammate(ctx):
    """!addteammate @existing_gm @new_gm — add a new GM to an existing GM's
    team/seat (turns a solo seat into a duo, or a duo into a trio)."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    # ctx.message.mentions isn't guaranteed to preserve the order they were
    # typed in (a known discord.py quirk) — regex the raw content instead,
    # same as lotto.py already does, so "existing" and "new" can't get
    # silently swapped.
    ids = [int(uid) for uid in re.findall(r'<@!?(\d+)>', ctx.message.content)]
    if len(ids) < 2:
        await ctx.send('Usage: `!addteammate @existing_gm @new_gm`')
        return
    existing_id, new_id = ids[0], ids[1]
    theme = themes.get_theme(draft['theme'])
    result = await theme.add_teammate(DraftContext(bot, draft['id']), existing_id, new_id)
    await ctx.send(result)


@bot.command(name='movedrafter')
@commands.has_permissions(administrator=True)
async def cmd_movedrafter(ctx, *, rest: str = ''):
    """!movedrafter @user <division> <seat> — move a GM to a different
    division/seat (e.g. `!movedrafter @user C 4`). Only supported before
    that GM has made any picks — moving them after would orphan their
    picks against the wrong division's pool."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    ids = [int(uid) for uid in re.findall(r'<@!?(\d+)>', ctx.message.content)]
    if not ids:
        await ctx.send('Usage: `!movedrafter @user <division> <seat>` (e.g. `!movedrafter @user C 4`)')
        return
    remainder = re.sub(r'<@!?\d+>', '', rest).strip()
    parts = remainder.split()
    if len(parts) != 2 or not parts[1].isdigit():
        await ctx.send('Usage: `!movedrafter @user <division> <seat>` (e.g. `!movedrafter @user C 4`)')
        return
    division_ref, seat_str = parts
    theme = themes.get_theme(draft['theme'])
    result = await theme.move_drafter(DraftContext(bot, draft['id']), ids[0], division_ref, int(seat_str))
    await ctx.send(result)


@bot.command(name='divisionroster')
@commands.has_permissions(administrator=True)
async def cmd_divisionroster(ctx):
    """!divisionroster — every GM, grouped by division and seat (works
    before !startpackdraft too, unlike !packstatus)."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.division_roster(DraftContext(bot, draft['id']))
    chunk = ''
    for line in result.splitlines(keepends=True):
        if len(chunk) + len(line) > 1900:
            await ctx.send(chunk)
            chunk = ''
        chunk += line
    if chunk.strip():
        await ctx.send(chunk)


@bot.command(name='packstatus')
@commands.has_permissions(administrator=True)
async def cmd_packstatus(ctx):
    """!packstatus — moderator-facing per-division progress (pack sizes/queues, not contents)."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    result = await theme.admin_status(DraftContext(bot, draft['id']))
    # 5 divisions x 8 seats' worth of lines can blow well past Discord's
    # 2000-char message limit — chunk on line boundaries instead of sending
    # it as one message (which 400s with "Invalid Form Body").
    chunk = ''
    for line in result.splitlines(keepends=True):
        if len(chunk) + len(line) > 1900:
            await ctx.send(chunk)
            chunk = ''
        chunk += line
    if chunk.strip():
        await ctx.send(chunk)


class _RosterPager(discord.ui.View):
    """◀️/▶️ paginator, one team per page — 40 teams across 5 divisions is
    too much to dump as a wall of chunked text messages."""

    def __init__(self, pages: list[discord.Embed], author_id: int):
        super().__init__(timeout=300)
        self.pages = pages
        self.index = 0
        self.author_id = author_id
        self.message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self):
        self.prev_button.disabled = self.index == 0
        self.next_button.disabled = self.index == len(self.pages) - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the commish who ran this command can page through it.", ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label='◀️ Previous', style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index -= 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label='Next ▶️', style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index += 1
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)


def _team_roster_embed(theme, draft_ctx: DraftContext, d: dict) -> discord.Embed:
    """One team's submission status/roster as a Discord embed — shared by
    !submittedrosters (one page per team) and the auto-post to the admin
    channel whenever a fresh !submitroster comes in."""
    label = theme.team_label(draft_ctx, d)
    gm_names = ', '.join(
        gm['display_name'] for lid in theme.linked_drafter_ids(draft_ctx, d)
        if (gm := db.get_drafter(lid))
    ) or d['display_name']

    if not theme.roster_ready(draft_ctx, d):
        return discord.Embed(
            title=f"❌ {label}",
            description=f"**GM:** {gm_names}\n\n_" + ('Not submitted yet.' if theme.requires_roster_submission else 'Picking is not finished yet.') + '_',
            color=discord.Color.red(),
        )

    rows = theme.final_roster_rows(draft_ctx, d)
    total = 0.0
    priced = False
    player_lines = []
    for i, row in enumerate(rows, 1):
        if isinstance(row, (tuple, list)):
            player, year, price = row
            extra = f" ({year})" if year else ''
            price_part = f" — {price}" if price else ''
            if price:
                try:
                    total += float(price.lstrip('$'))
                    priced = True
                except ValueError:
                    pass
            player_lines.append(f"{i}. {player}{extra}{price_part}")
        else:
            player_lines.append(f"{i}. {row}")
    total_line = f"\n**Total:** ${total:.0f}" if priced else ''
    description = f"**GM:** {gm_names}{total_line}\n\n" + '\n'.join(player_lines)
    return discord.Embed(title=f"✅ {label}", description=description, color=discord.Color.green())


def _dedup_teams(theme, draft_ctx: DraftContext, draft_id: int) -> list[dict]:
    """One drafter row per team (duo/trio seats share one), in draft order."""
    seen_keys: set[str] = set()
    team_drafters: list[dict] = []
    for d in db.list_drafters(draft_id):
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        team_drafters.append(d)
    return team_drafters


@bot.command(name='submittedrosters')
@commands.has_permissions(administrator=True)
async def cmd_submittedrosters(ctx):
    """!submittedrosters — commish-only: page through every team's
    submission status, and the submitted roster for anyone who's already
    turned one in, one team per page. Unlike !allteams (owner-only, shows
    raw in-progress picks), this shows the actual final submission — safe
    for any admin, since pre-reveal secrecy is about hiding rosters from
    OTHER GMs, not from the commish."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    team_drafters = _dedup_teams(theme, draft_ctx, draft['id'])
    if not team_drafters:
        await ctx.send('No drafters yet.')
        return

    submitted_count = sum(1 for d in team_drafters if theme.roster_ready(draft_ctx, d))
    pages = []
    for i, d in enumerate(team_drafters):
        embed = _team_roster_embed(theme, draft_ctx, d)
        status_label = 'submitted' if theme.requires_roster_submission else 'ready'
        embed.set_footer(text=f"{draft['name']} — Team {i + 1}/{len(team_drafters)} — {submitted_count}/{len(team_drafters)} {status_label}")
        pages.append(embed)

    view = _RosterPager(pages, ctx.author.id)
    view.message = await ctx.send(embed=pages[0], view=view)


@bot.command(name='missingyears')
@commands.has_permissions(administrator=True)
async def cmd_missingyears(ctx):
    """!missingyears — commish-only: DM every GM whose SUBMITTED roster has
    a player with no year set (via !addyear), listing exactly who's missing
    one. Only checks teams that have already submitted — nothing to check
    for anyone still mid-draft."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    seen_keys: set[str] = set()
    notified = 0
    clean = 0
    for d in db.list_drafters(draft['id']):
        if not d['roster_submitted']:
            continue
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        rows = theme.final_roster_rows(draft_ctx, d)
        if not rows or not isinstance(rows[0], (tuple, list)):
            continue  # this theme doesn't track per-player years at all
        missing = [player for player, year, _price in rows if not year]
        if not missing:
            clean += 1
            continue

        label = theme.team_label(draft_ctx, d)
        missing_str = ', '.join(f"**{p}**" for p in missing)
        for linked_id in theme.linked_drafter_ids(draft_ctx, d):
            linked = db.get_drafter(linked_id)
            if linked:
                await draft_ctx.dm(
                    linked['user_id'],
                    f"⚠️ Your submitted roster for **{label}** is missing a year for: {missing_str}.\n"
                    f"Run `!addyear <player> <year>` to add it before reveal.",
                )
        notified += 1

    await ctx.send(
        f"📋 Checked {len(seen_keys)} submitted team(s) — {notified} notified about missing years, "
        f"{clean} already complete."
    )


@bot.command(name='teamlist')
@commands.has_permissions(administrator=True)
async def cmd_teamlist(ctx):
    """!teamlist — commish-only: every team's name, logo, and GM(s),
    10 per page."""
    draft = _resolve_draft_for_channel(ctx.channel.id)
    if not draft:
        await ctx.send('No draft is set up in this channel yet.')
        return
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])
    guild = bot.get_guild(draft['guild_id']) if draft.get('guild_id') else None

    # Several emoji names can map to the same team in EMOJI_TEAM_MAP (e.g.
    # "Heat"/"Heat2"/"MIA" all -> "Miami Heat") — the map only stores names,
    # not IDs, so a real renderable <:name:id> tag has to come from the
    # guild's actual emoji list. Reversing to team -> emoji NAME just gives
    # us something to look up there.
    team_to_emoji_name: dict[str, str] = {}
    for emoji_name, team_name in EMOJI_TEAM_MAP.items():
        team_to_emoji_name.setdefault(team_name, emoji_name)

    team_drafters = _dedup_teams(theme, draft_ctx, draft['id'])
    if not team_drafters:
        await ctx.send('No drafters yet.')
        return

    lines = []
    for d in team_drafters:
        label = theme.team_label(draft_ctx, d)
        gm_names = ', '.join(
            gm['display_name'] for lid in theme.linked_drafter_ids(draft_ctx, d)
            if (gm := db.get_drafter(lid))
        ) or d['display_name']

        logo = ''
        emoji_name = team_to_emoji_name.get(label)
        if emoji_name and guild:
            emoji_obj = discord.utils.get(guild.emojis, name=emoji_name)
            if emoji_obj:
                logo = f"{emoji_obj} "
        lines.append(f"{logo}**{label}** — GM: {gm_names}")

    per_page = 10
    pages = []
    for i in range(0, len(lines), per_page):
        chunk = lines[i:i + per_page]
        embed = discord.Embed(
            title=f"Teams — {draft['name']}",
            description='\n'.join(chunk),
            color=discord.Color.blue(),
        )
        embed.set_footer(text=f"Teams {i + 1}-{i + len(chunk)} of {len(lines)}")
        pages.append(embed)

    view = _RosterPager(pages, ctx.author.id)
    view.message = await ctx.send(embed=pages[0], view=view)


# ── DM commands (drafters) ──────────────────────────────────────────────────────
@bot.command(name='steal')
async def cmd_steal(ctx, *, draft_ref: str = ''):
    import steal_report
    await steal_report.show(ctx,draft_ref)


@bot.command(name='nextpick')
async def cmd_nextpick(ctx):
    if not _dm_only(ctx):
        return
    import upcoming_picks
    try:
        await ctx.send(embed=upcoming_picks.embed(ctx.author.id), allowed_mentions=discord.AllowedMentions.none())
    except ValueError as exc:
        await ctx.send(str(exc))


@bot.command(name='market')
async def cmd_market(ctx):
    import market
    if not await market.channel_check(ctx):
        return
    embed = discord.Embed(title='Suspect Market', color=0xD4AF37,
        description=('**Extra suspect guess - 5 wins each**\n'
                     '`!buys suspect <quantity>`\nExample: `!buys suspect 2` costs **10 wins**.\n\n'
                     'Confirm your purchase before any wins are charged.\n'
                     'Maximum **10 purchased guesses per team per draft**, shared by partners. The free guess is unchanged.\n'
                     'Purchases apply to your current anonymous draft, until identities are revealed.\n'
                     'Each target team can receive at most **5 guesses** across both partners. Blocked guesses cost no attempt.\n'
                     'Use guesses in <#1566394824288894976>.'))
    await ctx.reply(embed=embed, mention_author=False, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='buys')
async def cmd_buys(ctx, *, text: str = ''):
    import market
    if not await market.channel_check(ctx):
        return
    try:
        await market.buy(ctx, text)
    except ValueError as exc:
        await ctx.reply(str(exc), mention_author=False, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='suspect')
async def cmd_suspect(ctx, member: discord.Member = None, *, emoji: str = ''):
    """!suspect @GM :emoji: — one shared identity guess per team per draft."""
    import suspects
    if not ctx.guild:
        await ctx.reply('Use `!suspect @GM :emoji:` in the draft’s server.', mention_author=False)
        return
    if ctx.channel.id not in suspects.ALLOWED_CHANNEL_IDS:
        await ctx.reply('Head to <#1566394824288894976> to make your guess. Your guess has not been used; your remaining attempts are unchanged.',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if member is None or not emoji.strip():
        await ctx.reply('Usage: `!suspect @GM :emoji:`. Example: `!suspect @theflightmike :Nets:`.', mention_author=False)
        return
    draft, error = suspects.resolve_draft(ctx.guild.id, ctx.channel.id, ctx.author.id)
    if error:
        await ctx.reply('No guess was submitted. I could not select your anonymous draft; ask the commissioner to check it.',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    result = await suspects.guess(bot, draft['id'], ctx.message.id, ctx.author.id, member.id, emoji)
    status = result['status']
    if status == 'replay':
        return
    if status == 'ineligible':
        await ctx.reply('That team is outside the 16-team playoff pool. **No guess was used; your remaining attempts are unchanged.**',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if status == 'target_limit':
        await ctx.reply('This team has already received **5 suspect guesses** and cannot be guessed again this draft. **No guess was used; your remaining attempts are unchanged.**',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if status == 'limit' or status == 'caught' and result.get('remaining') == 0:
        await ctx.reply('You have no lives left. Use `!market` to buy extra guesses.',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if status == 'correct':
        penalty = ('5 wins' if result['penalty_kind'] == 'wins' else '10 percentage points of odds in your next playoff matchup')
        # An embed keeps this announcement out of Team Sheet Bot's pick parser.
        embed = discord.Embed(description=f'{member.mention} You have been caught out being the GM of {result["logo"]}, you lose {penalty}',
                              color=discord.Color.orange())
        embed.set_footer(text=f'Team suspect attempts remaining: {result["remaining"]}')
        await ctx.reply(embed=embed, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if status == 'wrong':
        remaining = result.get('remaining', 0)
        reply = ('Your guess was wrong. '+
                 (f'Your team has **{remaining} guess(es) left**.' if remaining else
                  'Your team has no lives left. Use `!market` to buy extra guesses.'))
        if result.get('target_limit_reached'):
            reply += ' This team has now reached its limit of 5 guesses and cannot be guessed again this draft.'
    elif status in ('closed', 'revealed'):
        reply = 'Suspect is closed for this draft. No guess was submitted.'
    elif status == 'changed':
        reply = 'The draft changed while checking. Try again; no attempt was used.'
    else:
        reply = 'No guess was submitted. Check the GM and team emoji. No attempt was used.'
    await ctx.reply(reply, mention_author=False, allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='guessesleft', aliases=['suspectleft'])
async def cmd_guessesleft(ctx, draft_id: int = None):
    """List individual GM names with guesses left, without team identities."""
    import suspects
    if not ctx.guild or ctx.channel.id not in suspects.ALLOWED_CHANNEL_IDS:
        await ctx.reply('Use `!guessesleft` in <#1566394824288894976> or the private admin channel.',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    if draft_id is None:
        draft, error = suspects.resolve_draft(ctx.guild.id, ctx.channel.id, ctx.author.id)
        if error:
            await ctx.reply('Specify the anonymous draft ID: `!guessesleft 30`.',
                            mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            return
    else:
        draft = db.get_draft(draft_id)
    if not draft or draft['guild_id'] != ctx.guild.id or draft['theme'] not in suspects.ANON_THEMES:
        await ctx.reply('Choose an anonymous draft in this server: `!guessesleft <draft ID>`.',
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        return
    async with themes.base.draft_lock(draft['id']):
        draft = db.get_draft(draft['id'])
        if draft['status'] not in ('active', 'paused', 'complete') or draft['state'].get('identities_revealed'):
            await ctx.reply('Suspect guesses are closed for this draft.', mention_author=False)
            return
        eligible = suspects.guessers_with_attempts(draft)
    names = []
    for gm in eligible:
        member = ctx.guild.get_member(gm['user_id'])
        # Usernames avoid nicknames containing team logos. No mentions or duo
        # grouping: each GM appears independently in alphabetical order.
        name = member.name if member else re.sub(r'<a?:[^:<>]+:\d+>', '', gm['display_name']).strip()
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(name))
        names.append(name or 'Unknown GM')
    names.sort(key=str.casefold)
    pages = ['']
    for name in names:
        line = f'• {name}\n'
        if len(pages[-1]) + len(line) > 3500:
            pages.append('')
        pages[-1] += line
    for page in pages:
        await ctx.send(embed=discord.Embed(title='GMs with guesses left',
                       description=page or 'No GMs have guesses remaining.', color=0xD4AF37),
                       allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='suspectseeding')
async def cmd_suspectseeding(ctx, draft_id: int, *, entries: str = ''):
    """Owner private: !suspectseeding <draft ID> then 16 team emojis/lotto numbers."""
    if ctx.author.id != OWNER_ID or not ctx.guild or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        return
    if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
        await ctx.send('Hide this channel from @everyone before releasing seeding.')
        return
    import suspects
    try:
        draft = await suspects.release_seeding(bot,draft_id,ctx.guild.id,ctx.author.id,entries)
    except ValueError as exc:
        await ctx.send(str(exc),allowed_mentions=discord.AllowedMentions.none())
        return
    await ctx.send(suspects.phase_summary(draft)+'\nAttempts and previous penalties are preserved. Apply all win deductions before publishing final seeds.',
                   allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='suspectstatus')
async def cmd_suspectstatus(ctx, draft_id: int):
    """Owner private phase/pool and penalty status."""
    if ctx.author.id != OWNER_ID or not ctx.guild or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        return
    if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
        await ctx.send('Hide this channel from @everyone before viewing this report.')
        return
    import suspects
    draft = db.get_draft(draft_id)
    if not draft or draft['guild_id'] != ctx.guild.id or draft['theme'] not in suspects.ANON_THEMES:
        await ctx.send('Choose an anonymous draft in this server.')
        return
    await ctx.send(suspects.phase_summary(draft),allowed_mentions=discord.AllowedMentions.none())
    odds = [row for row in db.suspect_attempts(draft['id'])
            if row['correct'] and row['penalty_kind'] == 'odds_percent']
    if odds:
        await _send_chunked(ctx, '**Playoff odds deductions**\n' + '\n'.join(
            f'<@{row["target_id"]}> — −{row["penalty_amount"]} percentage points: caught by a correct suspect'
            for row in odds))
    await cmd_suspects.callback(ctx,draft_ref=str(draft_id))


@bot.command(name='suspectstats')
async def cmd_suspectstats(ctx, *, draft_ref: str = ''):
    """Owner-only private aggregate report: !suspectstats <draft ID>."""
    if ctx.author.id != OWNER_ID:
        return
    if not ctx.guild or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        await ctx.send('Use your private admin channel for `!suspectstats <draft ID>`.')
        return
    if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
        await ctx.send('Hide this channel from @everyone before viewing suspect statistics.')
        return
    import suspects
    draft = _resolve_draft(draft_ref)
    if not draft or draft['guild_id'] != ctx.guild.id or draft['theme'] not in suspects.ANON_THEMES:
        await ctx.send('Choose an anonymous draft in this server. Example: `!suspectstats 30` for ATD 114.')
        return
    from suspect_report import render_report
    stats = db.suspect_statistics(draft['id'], include_gms=True)
    for gm in stats['gms']:
        member = ctx.guild.get_member(gm['user_id'])
        if member:
            gm['name'] = member.name
    picture = await asyncio.to_thread(render_report, draft['name'], stats)
    await ctx.send(file=discord.File(picture, filename='suspect-stats.png'),
                   allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='suspects')
async def cmd_suspects(ctx, *, draft_ref: str = ''):
    """Owner-only private penalty ledger: !suspects <draft ID>."""
    if ctx.author.id != OWNER_ID:
        return
    if not ctx.guild or not OWNER_REPORT_CHANNEL_ID or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        await ctx.send('Use your configured private owner channel for the suspect penalty ledger.')
        return
    if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
        await ctx.send('Hide this channel from @everyone before viewing the penalty ledger.')
        return
    draft = _resolve_draft(draft_ref)
    if not draft or draft['guild_id'] != ctx.guild.id:
        await ctx.send('Usage: `!suspects <draft ID>` for a draft in this server.')
        return
    import suspects
    from suspect_report import render_penalties, load_catch_logos
    data = suspects.penalty_report(draft)
    saved_names = {d['user_id']: d['display_name'] for d in db.list_drafters(draft['id'])}
    def gm_name(uid):
        member = ctx.guild.get_member(uid)
        return member.name if member else saved_names.get(uid) or str(uid)
    for entry in data['summary']:
        entry['names'] = [gm_name(uid) for uid in entry['member_ids']]
    for catch in data['catches']:
        catch['target_name'] = gm_name(catch['target_id'])
        catch['guesser_name'] = gm_name(catch['guesser_id'])
    logos = await load_catch_logos(data['catches'])
    picture = await asyncio.to_thread(render_penalties, draft['name'], data, logos)
    await ctx.send(file=discord.File(picture, filename='suspect-penalties.png'),
                   allowed_mentions=discord.AllowedMentions.none())


@bot.command(name='pick')
async def cmd_pick(ctx, *, text: str = ''):
    """!pick <player> — make your pick (Pack Draft, Anonymous Draft)."""
    if ctx.guild:
        import public_picks
        try:resolved=public_picks.resolve(ctx.guild.id,ctx.channel.id,ctx.author.id,public_picks.is_commissioner(ctx.author))
        except ValueError as exc:
            await ctx.send(str(exc));return
        if resolved is None:return
    else:
        resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        await ctx.send(_not_active_message(draft))
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_pick(DraftContext(bot, draft['id'], message=ctx.message), drafter, text)
    # Themes may already have replied directly to ctx.message themselves
    # (e.g. a makeup-pick confirmation) — only send this if there's more to say.
    if reply:
        await ctx.send(reply)


@bot.command(name='activate')
async def cmd_activate(ctx):
    """!activate — propose activating your nation's one-time power (Nation Flux)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        await ctx.send(_not_active_message(draft))
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.propose_power(DraftContext(bot, draft['id']), drafter)
    await ctx.send(reply)


@bot.command(name='airreact')
async def cmd_airreact(ctx):
    """!airreact — Air's reactive counter-power while another nation's vote is open (Nation Flux)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        await ctx.send(_not_active_message(draft))
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.air_react(DraftContext(bot, draft['id']), drafter)
    await ctx.send(reply)


@bot.command(name='mylist')
async def cmd_mylist(ctx):
    """Show the GM's own Forced Starter ballot privately, including after close."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_makeup_drafter(ctx.author.id)
    if not resolved or resolved[0]['theme'] != 'forced_starter':
        await ctx.send('You are not registered in a current Forced Starter session.')
        return
    draft, drafter = resolved
    await ctx.send(await themes.get_theme('forced_starter').on_status(DraftContext(bot, draft['id']), drafter))


@bot.command(name='list')
async def cmd_list(ctx, *, text: str = ''):
    """!list Player One, Player Two, Player Three — submit your round list (Anonymous Partner Draft)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    blocked = _list_blocked_message(draft)
    if blocked:
        await ctx.send(blocked)
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_list(DraftContext(bot, draft['id']), drafter, text)
    await ctx.send(reply)


@bot.command(name='makeup')
async def cmd_makeup(ctx, *, text: str = ''):
    """!makeup <player name> — claim a pick owed from a round you were skipped
    in (Auto Draft). Unlike every other picking command, this still works
    after the draft is marked 'complete' — makeup claims don't expire."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_makeup_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in a draft that supports makeup picks right now.")
        return
    draft, drafter = resolved
    if draft['status'] == 'cancelled':
        await ctx.send(_not_active_message(draft))
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.claim_makeup(DraftContext(bot, draft['id']), drafter, text)
    await ctx.send(reply)


@bot.command(name='futurelist')
async def cmd_futurelist(ctx, *, text: str = ''):
    """!futurelist <round#> Player One, Player Two, ... — pre-submit a list
    for a round that hasn't opened yet (Auto Draft), for GMs in a timezone
    that won't have them online when it does. Auto-applied the moment that
    round actually opens."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    blocked = _list_blocked_message(draft)
    if blocked:
        await ctx.send(blocked)
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.queue_future_list(DraftContext(bot, draft['id']), drafter, text)
    await ctx.send(reply)


@bot.command(name='msg')
async def cmd_msg(ctx, *, text: str = ''):
    """!msg <text> — relay a message to your partner (Anonymous Partner Draft)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        await ctx.send(_not_active_message(draft))
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_message(DraftContext(bot, draft['id']), drafter, text)
    await ctx.send(reply)


@bot.command(name='status')
async def cmd_status(ctx):
    """!status — what you're currently waiting on."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_status(DraftContext(bot, draft['id']), drafter)
    await ctx.send(f"**{draft['name']}** ({theme.display_name}) — status `{draft['status']}`\n{reply}")


@bot.command(name='pack')
async def cmd_pack(ctx):
    """!pack — resend your current active pack (Pack Draft)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    reply = await theme.resend_current(DraftContext(bot, draft['id']), drafter)
    await ctx.send(reply)


@bot.command(name='mypicks')
async def cmd_mypicks(ctx):
    """!mypicks — everything you've drafted so far, secretly (sorted by price where available)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    picks = db.get_picks(draft['id'], drafter['id'])
    text = await theme.format_picks(DraftContext(bot, draft['id']), drafter, picks)
    await ctx.send(text)


@bot.command(name='myteam', aliases=['team', 'roster'])
async def cmd_myteam(ctx):
    """!myteam — your current roster/lineup view."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_roster_drafter(ctx.author.id, read_only=True)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    if draft['theme'] in ('anon_draft', 'anon_budget_draft', 'partner_draft'):
        import roster_bridge
        result = await roster_bridge.show(DraftContext(bot, draft['id'], ctx.message), drafter)
        if isinstance(result, discord.Embed):
            await ctx.send(embed=result)
        else:
            await ctx.send(result)
        return
    theme = themes.get_theme(draft['theme'])
    picks = db.get_picks(draft['id'], drafter['id'])
    text = await theme.format_team(DraftContext(bot, draft['id']), drafter, picks)
    await ctx.send(text)


@bot.command(name='add')
async def cmd_add(ctx, *, player: str = ''):
    """!add <player> — place a drafted player into an open roster slot automatically."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    if not player.strip():
        await ctx.send('Usage: `!add <player>`')
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    reply = await theme.add_player(DraftContext(bot, draft['id']), drafter, player.strip())
    await ctx.send(reply)


@bot.command(name='allteams')
async def cmd_allteams(ctx, *, arg: str = ''):
    """!allteams <draft_id_or_name> — owner-only: every team's picks so far,
    bypassing the normal hidden-until-reveal rule. Private owner channel only."""
    if ctx.author.id != OWNER_ID:
        return
    if not ctx.guild or not OWNER_REPORT_CHANNEL_ID or ctx.channel.id != OWNER_REPORT_CHANNEL_ID:
        await ctx.send('This command is only available in your configured private owner channel.')
        return
    if ctx.channel.permissions_for(ctx.guild.default_role).view_channel:
        await ctx.send('Hide this channel from @everyone before using the owner report.')
        return
    if not arg:
        await ctx.send('Usage: `!allteams <draft_id_or_name>`')
        return
    draft = _resolve_draft(arg)
    if not draft:
        await ctx.send('❌ Draft not found.')
        return

    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    teams: list[tuple[str, list[str]]] = []
    seen_keys: set[str] = set()
    for d in db.list_drafters(draft['id']):
        key = theme.team_key(draft_ctx, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        label = theme.team_label(draft_ctx, d)
        picks = db.get_picks(draft['id'], d['id'])
        teams.append((label, picks))

    if not teams:
        await ctx.send('No drafters yet.')
        return

    header = f"**All teams — {draft['name']}** (owner view — status `{draft['status']}`, bypasses reveal)\n"
    chunk = header
    for label, picks in teams:
        block = f"\n**{label}** ({len(picks)} picks): " + (', '.join(picks) if picks else '_none yet_') + '\n'
        if len(chunk) + len(block) > 1900:
            await ctx.send(chunk)
            chunk = ''
        chunk += block
    if chunk.strip():
        await ctx.send(chunk)


@bot.command(name='swap')
async def cmd_swap(ctx, *, text: str = ''):
    """!swap <Player A> / <Player B> — swap two players' roster slots.
    !swap <Player> / <slot number> — move a player to a specific slot (see `!mypicks` for numbers)."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_roster_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("Your latest draft is cancelled or no draft is assigned. Start your next draft before editing its roster.")
        return
    draft, drafter = resolved
    if '/' not in text:
        await ctx.send('Usage: `!swap <Player A> / <Player B>` or `!swap <Player> / <slot number>`')
        return
    arg_a, arg_b = (p.strip() for p in text.split('/', 1))
    if not arg_a or not arg_b:
        await ctx.send('Usage: `!swap <Player A> / <Player B>` or `!swap <Player> / <slot number>`')
        return
    theme = themes.get_theme(draft['theme'])
    if draft['theme'] in ('anon_draft', 'anon_budget_draft', 'partner_draft'):
        import roster_bridge
        await ctx.send(await roster_bridge.edit(DraftContext(bot, draft['id'], ctx.message), drafter, 'swap', text))
        return
    reply = await theme.swap_slots(DraftContext(bot, draft['id']), drafter, arg_a, arg_b)
    await ctx.send(reply)


@bot.command(name='addyear')
async def cmd_addyear(ctx, *, text: str = ''):
    """!addyear <Player> <Year> — set or update a drafted player's year."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_roster_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("Your latest draft is cancelled or no draft is assigned. Start your next draft before editing its roster.")
        return
    draft, drafter = resolved
    parts = text.rsplit(maxsplit=1)
    if len(parts) != 2:
        await ctx.send('Usage: `!addyear <Player> <Year>` (e.g. `!addyear LeBron James 2013`)')
        return
    player, year = parts
    theme = themes.get_theme(draft['theme'])
    if draft['theme'] in ('anon_draft', 'anon_budget_draft', 'partner_draft'):
        import roster_bridge
        await ctx.send(await roster_bridge.edit(DraftContext(bot, draft['id'], ctx.message), drafter, 'addyear', text))
        return
    reply = await theme.set_player_year(DraftContext(bot, draft['id']), drafter, player, year)
    await ctx.send(reply)


@bot.command(name='pref')
async def cmd_pref(ctx, *, text: str = ''):
    """!pref <Player A>, <Player B>, ... — standing pick-priority list, auto-picked
    the instant one of them is in a pack you receive (no need to be online).
    !pref clear to remove it. !pref with no arguments shows your current list."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    reply = await theme.set_preferences(DraftContext(bot, draft['id']), drafter, text)
    await ctx.send(reply)


@bot.command(name='submitroster')
async def cmd_submitroster(ctx, *, text: str = ''):
    """!submitroster Player One, Player Two, ... — submit your final roster for validation.
    Run with no arguments to submit your current !mypicks arrangement instead, if every slot is filled."""
    if not _dm_only(ctx):
        return
    resolved = _resolve_active_drafter(ctx.author.id)
    if not resolved:
        await ctx.send("You're not in an active draft right now.")
        return
    draft, drafter = resolved
    theme = themes.get_theme(draft['theme'])
    draft_ctx = DraftContext(bot, draft['id'])

    if not theme.requires_roster_submission:
        await ctx.send('No roster submission is needed for this format. Your completed picks are your final roster.')
        return

    if not theme.is_pick_phase_complete(draft_ctx, drafter):
        scope = 'your division' if drafter.get('division') is not None else 'everyone'
        await ctx.send(f"Picking isn't finished yet — hang tight until {scope}'s done.")
        return

    if text.strip():
        submitted = [p.strip() for p in text.replace('\n', ',').split(',') if p.strip()]
    else:
        submitted = theme.current_roster_list(draft_ctx, drafter)
    if not submitted:
        await ctx.send(
            'List your final roster, comma- or line-separated: `!submitroster Player One, Player Two, ...`\n'
            'Or fill every slot first (see `!mypicks` / `!swap`) and run `!submitroster` with no arguments.'
        )
        return

    picks = db.get_picks(draft['id'], drafter['id'])
    price_lookup, budget = theme.roster_requirements(draft_ctx)
    ok, errors = roster.validate_roster(picks, submitted, price_lookup, budget, theme.filler_player_names(draft_ctx))
    if ok:
        ok, errors = theme.validate_final_roster(draft_ctx, drafter, submitted)
    if not ok:
        await ctx.send('❌ Roster rejected:\n' + '\n'.join(f'• {e}' for e in errors))
        return

    for linked_id in theme.linked_drafter_ids(draft_ctx, drafter):
        db.set_roster_submitted(linked_id, True)
        db.update_drafter_state(linked_id, {'final_roster': submitted})

    await ctx.send(f"✅ Roster accepted ({len(submitted)} players). Teams are revealed once everyone has submitted.")
    if draft.get('admin_channel_id'):
        channel = bot.get_channel(draft['admin_channel_id'])
        if channel:
            fresh_drafter = db.get_drafter(drafter['id'])
            team_drafters = _dedup_teams(theme, draft_ctx, draft['id'])
            submitted_count = sum(1 for d in team_drafters if d['roster_submitted'])
            if draft['theme'] == 'partner_draft':
                await channel.send(f"Roster accepted — {submitted_count}/{len(team_drafters)} anonymous teams submitted.")
            else:
                embed = _team_roster_embed(theme, draft_ctx, fresh_drafter)
                embed.set_footer(text=f"{draft['name']} — {submitted_count}/{len(team_drafters)} teams submitted")
                await channel.send('📋 New roster submitted:', embed=embed)
    await theme.on_roster_submitted(draft_ctx, drafter)


@bot.command(name='thanoshelp')
async def cmd_thanoshelp(ctx):
    embed=discord.Embed(title='Thanos Draft',color=0x9B59B6,
        description='No Flux. R1–5: $90 cap and normal budget snake. After R5: 150 undrafted ADP players snap. '
                    'R6–8: roundless, ADP only, no cap. After everyone has eight players: unsnap. '
                    'R9–10: roundless, off-ADP players allowed for $0. Players keep their starting prices.')
    embed.add_field(name='GM commands',inline=False,
        value='In the selection channel: `1. :YourEmoji: Player Name $Price Year` — your team emoji is required; year is optional.\n'
              '`!status` — phase, roster count and spending. `!mypicks` / `!myteam` — your players.\n'
              'Duos/trios: any teammate can post the team’s pick.\n'
              'Draft List: after the owner enables Thanos mode, DM that bot `!setlist` with ranked player/price lines. No `!fluxpick`.')
    embed.add_field(name='Commissioner setup',inline=False,
        value='`!theme create thanos <name>`\n`!setteams <ID>` followed by lottery-ordered logo/GM lines (owner private channel).\n'
              '`!theme timer <ID> <selection channel ID>`\nIn selection: `!timermode thanos`, then `!timerlink <ID>`.\n'
              '`!theme start <ID>` — uses the existing ADP sheet and the normal timer (60/45/30 minutes)\n'
              'Draft List owner: `!draftmode thanos <ID>` enables lists for all registered GMs.')
    embed.add_field(name='Controls',inline=False,
        value='`!theme phase <ID>` · `!theme snapped <ID>` · `!theme available <ID>`\n'
              '`!theme pause <ID>` / `!theme resume <ID>` (also retries held board transitions)\n'
              '`!timerboard` in selection — who is on the clock and who picks next.\n'
              '`!timerskip` in selection, or owner `!anonpick <ID> <team logo/number> <player> [year] $price` in the private channel.\n'
              'Roundless priority: least spent → fewest players → earliest last pick → lottery slot. Teams with owed picks must make them up before receiving another roundless turn.')
    await ctx.send(embed=embed)


@bot.command(name='help')
async def cmd_help(ctx):
    embed = discord.Embed(
        title='ATD Draft Theme Bot',
        description='DM me these commands during a draft. Which ones apply depends on the draft format.',
        color=discord.Color.blue(),
    )
    embed.add_field(name='Anonymous identity guesses',
                    value='`!suspect @GM :emoji:` — only in <#1566394824288894976> or the owner’s private channel; one free attempt per team per anonymous draft, shared by partners. `!market` buys extras for 5 wins each. '
                          '`!guessesleft` — names of GMs with guesses remaining; no team identities. '
                          'Correct catch: −5 wins before seeding; −10 percentage points of playoff odds after seeding. '
                          '5-win penalties continue through voting; `!suspectseeding <draft ID>` switches to the 16-team playoff pool and 10-point odds penalties. Guesses close at official GM reveal. `!suspects <draft ID>` — owner-only private penalty ledger.',
                    inline=False)
    embed.add_field(name='Suspect statistics (owner)',
                    value='`!suspectstats <draft ID>` — private admin channel: guesses used, correct/incorrect, accuracy, extra guesses bought and total market win cost.',
                    inline=False)
    embed.add_field(
        name='Drafting',
        value=(
            '`!pick <player>` — make your pick (Pack Draft)\n'
            '`!pack` — resend your current pack (Pack Draft)\n'
            '`!list P1, P2, P3` — submit your round list (Anonymous Partner Draft / Auto Draft)\n'
            '`!futurelist <round#> P1, P2, ...` — pre-submit a list for a round that hasn\'t opened yet, for '
            'other timezones (Auto Draft)\n'
            '`!makeup <player>` — claim a pick owed from a skipped round, free/uncontested, never expires '
            '(Auto Draft)\n'
            '`!msg <text>` — message your partner (Anonymous Partner Draft)\n'
            '`!status` — what you\'re currently waiting on\n'
            '`!mypicks` — everything you\'ve drafted so far, sorted by price (privately)\n'
            '`!pref <Player A>, <Player B>, ...` — standing pick-priority list, auto-picked the instant '
            'one is in a pack you receive (Pack Draft)\n'
            '`!activate` — propose activating your nation\'s one-time power (Nation Flux)\n'
            '`!airreact` — Air\'s reactive counter-power, only while another nation\'s vote is open (Nation Flux)'
        ),
        inline=False,
    )
    embed.add_field(
        name='After picking',
        value=(
            '`!myteam` — your current roster/lineup view (Pack Draft)\n'
            '`!add <Player>` — auto-place a drafted player into an open slot (Pack Draft)\n'
            '`!swap <Player A> / <Player B>` — swap two players\' roster slots (Pack Draft)\n'
            '`!swap <Player> / <slot>` — move a player to a specific slot, 1-10 (Pack Draft)\n'
            '`!addyear <Player> <Year>` — set a drafted player\'s year (Pack Draft)\n'
            '`!submitroster P1, P2, ...` — submit your final roster in formats requiring submission\n'
            '`!submitroster` (no arguments) — submit your current arrangement, once every slot is filled\n'
            'Anonymous Budget and Partner Draft use completed picks automatically; no roster submission.'
        ),
        inline=False,
    )
    if not isinstance(ctx.channel, discord.DMChannel):
        embed.add_field(
            name='Admin (this channel)',
            value=(
                '`!theme list` / `drafts` / `create` / `adddrafter` / `settings` / `start` / '
                '`status` / `team` / `pause` / `resume` / `reveal` / `cancel`'
            ),
            inline=False,
        )
        embed.add_field(
            name='Pack Draft moderator commands',
            value=(
                'Resolve implicitly from this channel — no draft id needed:\n'
                '`!importorder <division>` — reply to that division\'s lotto message\n'
                '`!generatepacks <division>` / `!loadpacks <division>` — build that division\'s packs\n'
                '`!startpackdraft` / `!pausepackdraft` / `!resumepackdraft`\n'
                '`!packskip @user` — force a skip\n'
                '`!packstatus` — per-division progress\n'
                '`!addteammate @existing_gm @new_gm` — add a GM to an existing team (solo → duo/trio)\n'
                '`!movedrafter @user <division> <seat>` — move a GM to a different division/seat (before they\'ve picked)\n'
                '`!divisionroster` — everyone, grouped by division and seat\n'
                '`!submittedrosters` — every team\'s submission status, and the roster for anyone who\'s submitted\n'
                '`!missingyears` — DM every submitted GM missing a year on one of their players\n'
                '`!teamlist` — every team\'s name, logo, and GM(s), 10 per page'
            ),
            inline=False,
        )
        embed.add_field(
            name='Anonymous Draft moderator commands',
            value=(
                '`!anonremovegm <id> @LeavingGM` — owner private channel only; keeps the team and history, including after drafting\n'
                '`!setteams <id>` — **owner DM/private owner channel**, secret logo→GM mapping\n'
                '`!theme start <id>` — opens pick #1; turn order runs itself from here\n'
                '`!anonoverride <id> <pick#> <team#/logo>` — safety valve to force-open a pick\n'
                'Picks post automatically to the results channel as each one finalizes.'
            ),
            inline=False,
        )
        embed.add_field(
            name='Nation Flux moderator commands',
            value=(
                '`!setteams <id>` — **owner DM/private owner channel**, `EARTH`/`FIRE`/`WATER`/`AIR` headers, 8 teams each\n'
                '`!theme start <id>` — opens pick #1 in all 4 nations at once\n'
                'Each nation votes to activate its own one-time power with `!activate` / `!airreact`; '
                'prices are read live from the Flux Bot sheet, never typed by a GM.'
            ),
            inline=False,
        )
        embed.add_field(
            name='Auto Draft commands',
            value=(
                '`!setteams <id>` — owner DM/private owner channel; logos must match emoji_map.py; order sets the starting waiver '
                'order\n'
                '`!setwaiver <id>` — admin override of the waiver order, same `1. <logo> - @GM` format, '
                'anytime\n'
                '`!theme start <id>` — opens round 1 for every team at once\n'
                '`!theme teams <id>` — every team, GM(s), and anything outstanding (makeups, queued future '
                'lists)\n'
                '`!addteammate @existing_gm @new_gm` — add a GM to a team mid-draft (up to 3); backfills their '
                '`!mypicks`\n'
                '`!theme lists <id> [round#]` — submitted lists for current round, or a past round\'s saved '
                'history\n'
                '`!theme history <id>` — every team\'s list + outcome for every round resolved so far, all '
                'in one place\n'
                '`!theme setlist <id> <team#/logo/@GM> <player list>` — submit a list on a team\'s behalf, '
                'same validation as `!list`\n'
                '`!theme waiver <id>` — the full tiebreaker waiver order, 1st to last'
            ),
            inline=False,
        )
        embed.add_field(
            name='Auto Draft commands (cont.)',
            value=(
                '`!theme available <id>` — undrafted players, 20/page with button paging; shows demand '
                '(# of GMs listing, best rank). R1 sorts by least-listed; R2+ by ADP\n'
                '`!theme chances <id> <team#/logo/@GM> <player>` — win/lose/tie that player, and who the '
                'waiver order favors on a tie\n'
                '`!theme makeup <id> <team#/logo/@GM> <player>` — claim an owed makeup pick for a team\n'
                '`!theme extend <id> <minutes>` — adds time to the round\'s deadline, not a reset\n'
                '`!theme nudge <id>` — DMs a reminder to teams still missing a list\n'
                '`!theme closeround <id>` — closes the round immediately, resolving with whatever\'s '
                'submitted so far'
            ),
            inline=False,
        )
        embed.add_field(
            name='Auto Draft — Round 1 pool & makeups',
            value=(
                'Round 1 is locked to a 30-player pool — names outside it are rejected outright. A team '
                'that\'s skipped or strikes out entirely (every name taken/lost a tiebreak) gets a random '
                'leftover pool name in R1; from R2 on, it instead owes a free, uncontested, never-expiring '
                'makeup pick via `!makeup <player>`. Holding MJ or LeBron once Rounds 6-10 arrive (any round '
                'they got it) locks that team at the back, permanently — GMs are warned the instant either '
                'name appears on any still-undrafted list, any round.'
            ),
            inline=False,
        )
        embed.add_field(
            name='Auto Draft — round resolution',
            value=(
                'Each round, every team DMs `!list P1, P2, ..., P10`; submissions ping the results channel. '
                'Ties go to whoever\'s higher in the START-of-round order (no randomness). Waiver position '
                'tracks each team\'s MOST RECENT pick\'s ADP (round win, R1 fallback, or `!makeup`) — better '
                'player = further back, recomputed immediately ("ADP tax"). Picks post as `<logo> <Player>` '
                'for ATD Team Sheet Bot; the recap lists them sorted by ADP with real pick numbers shown.'
            ),
            inline=False,
        )
        embed.add_field(
            name='Auto Draft — schedule',
            value=(
                'The draft auto-pauses 5:00 AM-3:00 PM **Irish time** every day (its own separate window from '
                'the ET one other themes use) — a 5-minute warning, the pause, and the resume all DM every GM '
                'and post in the results channel. GMs in other timezones can also pre-submit a future round\'s '
                'list ahead of time with `!futurelist <round#> P1, P2, ...`, auto-applied the moment that round '
                'opens.'
            ),
            inline=False,
        )
    await ctx.send(embed=embed)


@bot.event
async def on_ready():
    log.info('ATD Draft Theme Bot ready — %s', bot.user)
    import team_logos
    await team_logos.repair(bot)
    import timer_bridge
    await timer_bridge.start(bot)
    import flux_gate
    try:
        await flux_gate.recover(bot)
        import anon_lists
        await anon_lists.recover_flux(bot)
    except Exception:
        log.exception('Could not recover Flux completion messages; round holds remain in place')
    resumed_total = 0
    for draft in db.list_drafts(status='active'):
        theme = themes.get_theme(draft['theme'])
        draft_ctx = DraftContext(bot, draft['id'])
        try:
            resumed_total += await theme.resume_timers(draft_ctx)
        except Exception:
            log.exception('on_ready | failed to resume timers for draft_id=%s', draft['id'])

        deadline = draft['state'].get('roster_deadline')
        if deadline:
            remaining = deadline - time.time()
            try:
                if remaining <= 0:
                    await _resolve_roster_deadline(draft['id'])
                else:
                    await _start_roster_timer(draft['id'], remaining / 60)
                resumed_total += 1
            except Exception:
                log.exception('on_ready | failed to resume roster deadline for draft_id=%s', draft['id'])
    if resumed_total:
        log.info('on_ready | resumed %d timer(s) lost to a restart', resumed_total)

    for draft in db.list_drafts(status='paused'):
        if draft['theme'] in ('anon_draft', 'anon_budget_draft') and draft['state'].get('night_paused'):
            await _apply_morning_resume(draft)

    # Catch up on the overnight window if a restart happened while it should
    # already be closed/open — otherwise a draft could sit wrongly active (or
    # wrongly paused) for up to ~22h until the next scheduled tick fires.
    if datetime.now(_ET).hour < 10:
        for draft in db.list_drafts(status='active'):
            if draft['theme'] != 'auto_draft':
                await _apply_night_pause(draft)
    else:
        for draft in db.list_drafts(status='paused'):
            if draft['theme'] != 'auto_draft' and draft['state'].get('night_paused'):
                await _apply_morning_resume(draft)

    # Same catch-up, for Auto Draft's separate Irish-time window.
    irish_hour = datetime.now(_IRISH_TZ).hour
    if 5 <= irish_hour < 15:
        for draft in db.list_drafts(status='active'):
            if draft['theme'] == 'auto_draft':
                await _apply_auto_draft_pause(draft)
    else:
        for draft in db.list_drafts(status='paused'):
            if draft['theme'] == 'auto_draft' and draft['state'].get('night_paused'):
                await _apply_auto_draft_resume(draft)

    if not _anonymous_clock_cards.is_running():
        _anonymous_clock_cards.start()
    if not _nightly_pause.is_running():
        _nightly_pause.start()
    if not _morning_resume.is_running():
        _morning_resume.start()
    if not _auto_draft_night_warning.is_running():
        _auto_draft_night_warning.start()
    if not _auto_draft_night_pause.is_running():
        _auto_draft_night_pause.start()
    if not _auto_draft_day_resume.is_running():
        _auto_draft_day_resume.start()


async def _handle_dm_shortcut(message: discord.Message):
    """Anonymous Draft's proposal prompt tells a teammate to just reply `1`
    or `2` — bare, with no `!` prefix. discord.py's command framework only
    ever looks at prefixed messages, so a bare "1"/"2" silently went
    nowhere. Route it through the same on_pick path `!pick 1`/`!pick 2`
    already handles correctly."""
    resolved = _resolve_active_drafter(message.author.id)
    if not resolved:
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_pick(DraftContext(bot, draft['id'], message=message), drafter, message.content.strip())
    if reply:
        await message.channel.send(reply)


async def _handle_public_pick(message: discord.Message):
    """Thanos GMs pick with the standard `1. <logo> Player $Price` line."""
    import public_picks
    text = message.content.strip()
    if not public_picks.NUMBERED_PICK_RE.fullmatch(text):
        return
    try:
        resolved = public_picks.resolve(message.guild.id, message.channel.id, message.author.id,
                                        public_picks.is_commissioner(message.author))
    except ValueError:
        return  # Spectators may post numbered messages without a bot reply.
    if not resolved:
        return
    draft, drafter = resolved
    if draft['status'] != 'active':
        await message.reply(_not_active_message(draft), mention_author=False)
        return
    theme = themes.get_theme(draft['theme'])
    reply = await theme.on_pick(DraftContext(bot, draft['id'], message=message), drafter, text)
    if reply:
        await message.reply(reply, mention_author=False)


@bot.event
async def on_message(message: discord.Message):
    import flux_gate
    import anon_lists
    await anon_lists.observe_flux(bot, message)
    await flux_gate.observe(bot, message)
    await anon_lists.observe_flux(bot, message, run=True)
    await bot.process_commands(message)

    if not message.author.bot:
        if isinstance(message.channel, discord.DMChannel) and message.content.strip() in ('1', '2'):
            await _handle_dm_shortcut(message)
        elif message.guild:
            await _handle_public_pick(message)


@bot.event
async def on_command_error(ctx, error):
    if ctx.command and ctx.command.name == 'suspect' and isinstance(error, commands.UserInputError):
        await ctx.reply('Usage: `!suspect @GM :emoji:`. Mention a server member and include one team emoji.', mention_author=False)
        return
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.CheckFailure):
        return
    log.error('Command error in %s: %s', ctx.command, error)
    try:
        await ctx.send(f"❌ Error: `{error}`")
    except Exception:
        pass


if __name__ == '__main__':
    bot.run(DISCORD_TOKEN)
