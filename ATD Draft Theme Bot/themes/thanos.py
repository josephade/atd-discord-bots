"""Thanos: five budget snake rounds, a snap, then two roundless stages.

Draft state is authoritative. The existing ADP hides snapped rows in place. The original, priced pool is frozen at start: no Flux.
"""
import asyncio
import math
import logging
import random
import re
import time

import db
import sheets
import anon_clock
from config import POOL_SPREADSHEET_ID, POOL_TAB_NAME
from flux_rules import key, amount
from suspects import logo_matches
from .base import draft_lock
from .anon_draft import AnonDraftTheme, _timer
from .anon_budget_draft import budget_price_record

log=logging.getLogger(__name__)

PICK_NUMBER_RE=re.compile(r'(\d+)\s*[.:)](?!\d)\s*')
LOGO_RE=re.compile(r'(<a?:[^:>]+:\d+>|:[^:\s]+:|[\U0001F000-\U0001FFFF⌀-⏿☀-➿︀-️‍]+)\s*')
PRICE_RE=re.compile(r'\(?\s*(-?\$\s*-?\d+(?:\.\d+)?)\s*\)?')
POSITION_RE=re.compile(r'\s+(?:bench(?:\s+(?:PG|SG|SF|PF|C))?|PG|SG|SF|PF|C)\s*$',re.I)


def _logo_team(logo):
    """Team named by an emoji, ignoring its server, ~N suffix and variant."""
    from team_logos import _NAMES
    custom=re.search(r'<a?:([^:<>]+):\d+>',logo) or re.search(r':([^:\s]+):',logo)
    name=re.sub(r'~\d+$','',custom[1] if custom else logo.strip()).casefold()
    squeeze=lambda value:re.sub(r'[^a-z0-9]','',value.casefold())
    # Try the name as written first: 76ers and TOR2 are real names.
    plain=squeeze(name);base=re.sub(r'^(?:old|\d+)|(?:old|\d+)+$','',plain)
    for candidate in (name,plain,base):
        if candidate in _NAMES:return _NAMES[candidate].casefold()
        if candidate in ('wolves','twolves','minnesota'):return 'minnesota timberwolves'
        found={t.casefold() for t in _NAMES.values() if candidate and candidate in (squeeze(t),squeeze(t.split()[-1]))}
        if len(found)==1:return found.pop()
    return name


def own_logo(raw,logo):
    """Any version of the GM's team logo counts; the author identifies the team."""
    return logo_matches(raw,logo) or _logo_team(raw)==_logo_team(logo)


def logo_team_index(raw,teams,pick_number):
    """Team a commissioner's logo names; shared franchises use the pick number."""
    matches=[i for i,t in enumerate(teams) if own_logo(raw,t['logo'])]
    owed=[i for i in matches if any(p['pick_number']==pick_number for p in teams[i].get('open_picks',[]))]
    exact=[i for i in matches if logo_matches(raw,teams[i]['logo'])]
    for group in (owed,matches,exact):
        if len(group)==1:return group[0]
    return None


BUDGET=90  # R1–5 cap per team.
PHASES={'snake':f'R1–5 · ${BUDGET} cap · budget snake',
        'snap_pending':'Applying the snap — picks held',
        'middle':'R6–8 · roundless · ADP only · no spending cap',
        'unsnap_pending':'Restoring snapped players — picks held',
        'late':'R9–10 · roundless · off-ADP players allowed · no spending cap',
        'complete':'Draft complete'}


def count(team):
    return len(team.get('pick_prices',{}))


def stage_limit(state):
    return 5 if state.get('thanos_phase')=='snake' else 8 if state.get('thanos_phase')=='middle' else 10


def roundless_order(state):
    """Timer Bot ordering: spend, roster size, last pick, lottery slot.

    Pending makeups/active skips are excluded until resolved, rather than
    recursively scheduling another automatically skipped turn for them.
    """
    limit=stage_limit(state)
    eligible=[i for i,t in enumerate(state['teams']) if count(t)<limit and not t.get('open_picks')]
    return sorted(eligible,key=lambda i:(state['teams'][i].get('budget_spent',0),
                  count(state['teams'][i]),state['teams'][i].get('last_pick_number',0),i))


def canonical(state, player):
    book={k:dict(player=v['player'],current=amount(v['price'])) for k,v in state.get('thanos_pool',{}).items()}
    return budget_price_record(book,player)


class ThanosTheme(AnonDraftTheme):
    key='thanos'
    display_name='Thanos Draft'
    requires_roster_submission=False

    def default_settings(self):
        return {**super().default_settings(),'rounds':10,'budget':BUDGET,'require_price':True,
                'require_flux':False,'snap_count':150,'base_timer_minutes':60,
                'round_timer_schedule':True,'decay_minutes':10,'floor_minutes':0,
                'pool_spreadsheet_id':POOL_SPREADSHEET_ID,'pool_tab':POOL_TAB_NAME}

    def _settings(self,ctx):
        # Structural rules cannot be silently changed with generic settings.
        return {**super()._settings(ctx),'rounds':10,'budget':BUDGET,'require_price':True,'require_flux':False,
                'snap_count':150,'round_timer_schedule':True,'decay_minutes':10,'floor_minutes':0}

    async def setup_teams(self,ctx,text):
        if ctx.draft['status']!='setup':return 'Teams are locked after this draft starts.'
        return await super().setup_teams(ctx,text)

    async def start(self,ctx):
        if ctx.draft['status']!='setup':raise ValueError('This draft has already started. Use `!theme resume <ID>`; do not start it again.')
        teams=ctx.state.get('teams',[])
        if not teams:raise ValueError('Register teams with `!setteams <ID>` before starting.')
        if not ctx.state.get('timer_channel_id'):
            raise ValueError('Set the selection channel first: `!theme timer <ID> <channel ID>`.')
        settings=self._settings(ctx)
        if settings['base_timer_minutes']<=0:raise ValueError('Set a positive base_timer_minutes for the timer.')
        source=settings.get('pool_spreadsheet_id') or POOL_SPREADSHEET_ID
        tab=settings.get('pool_tab') or POOL_TAB_NAME
        if not source:raise ValueError('Set pool_spreadsheet_id to the ADP spreadsheet ID.')
        # Reuse an existing snapshot/board after a failed start. Never replace
        # it with changed prices or a second random pool.
        if not ctx.state.get('thanos_pool'):
            pool=await asyncio.to_thread(sheets.load_thanos_pool,source,tab)
            if len(pool)<8*len(teams)+150:
                raise ValueError(f'The pool needs at least {8*len(teams)+150} priced players for {len(teams)} teams and a 150-player snap; found {len(pool)}.')
            state=ctx.state
            state.update(thanos_pool=pool,thanos_phase='snake',thanos_turns={},thanos_next_number=1,
                         last_finalized_pick_number=0,live_pick_number=None)
            ctx.save_state(state)
        board=await asyncio.to_thread(sheets.ensure_thanos_board,source,tab,ctx.draft_id,ctx.state['thanos_pool'])
        state=ctx.state;state['thanos_board']=board;ctx.save_state(state)
        await self._public(ctx,f'**Thanos Draft** · No Flux\nR1–5: ${BUDGET} cap and normal budget snake. After R5: 150 undrafted players snap. '
                           'R6–8: roundless, ADP only, no cap. After R8: unsnap. R9–10: roundless, off-ADP players allowed.\n'
                           f'ADP: <{board["url"]}>\nGMs: pick in this channel with `1. :YourEmoji: Player Name $Price Year`. Your team emoji is required; year is optional.')
        # The caller marks the draft active after start returns. The existing
        # opener accepts that setup state, as it does for other themes.
        await self._schedule(ctx)
        return f'Thanos started · {len(teams)} teams · normal timer (R1–2: 60 min, R3–6: 45 min, R7–10: 30 min). ADP: {board["url"]}'

    async def _public(self,ctx,text):
        channel=ctx.bot.get_channel(ctx.state.get('timer_channel_id')) if ctx.bot else None
        if channel:await channel.send(text)
        else:await ctx.announce(text)

    async def _transition(self,ctx):
        state=ctx.state;phase=state['thanos_phase'];teams=state['teams']
        if phase=='snake' and state.get('thanos_snake_finished') and all(count(t)>=5 for t in teams):
            taken={key(p['player']) for t in teams for p in t.get('pick_prices',{}).values()}
            candidates=[k for k in state['thanos_pool'] if k not in taken]
            if len(candidates)<150:raise ValueError('Fewer than 150 undrafted ADP players remain. Picks are held; check the board.')
            state.update(thanos_snapped=random.SystemRandom().sample(sorted(candidates),150),thanos_phase='snap_pending')
            ctx.save_state(state);phase='snap_pending'
        if phase=='snap_pending':
            try:await asyncio.to_thread(sheets.set_thanos_snap,ctx.state['thanos_board'],ctx.state['thanos_pool'],ctx.state['thanos_snapped'],True)
            except Exception as exc:
                log.exception('Thanos snap board update failed for draft %s',ctx.draft_id)
                await self._public(ctx,'Snap board update failed. Picks are held and the chosen 150 players are saved. Commissioner: retry with `!theme resume '+str(ctx.draft_id)+'`.')
                return False
            state=ctx.state;state['thanos_phase']='middle';ctx.save_state(state)
            await self._public(ctx,f'**SNAP! 150 undrafted ADP players are unavailable.** R6–8 are now roundless. The ${BUDGET} cap is removed; spending still determines priority. Off-ADP players are blocked.')
        state=ctx.state
        if state['thanos_phase']=='middle' and all(count(t)>=8 for t in state['teams']):
            state['thanos_phase']='unsnap_pending';ctx.save_state(state)
        if ctx.state['thanos_phase']=='unsnap_pending':
            try:await asyncio.to_thread(sheets.set_thanos_snap,ctx.state['thanos_board'],ctx.state['thanos_pool'],ctx.state['thanos_snapped'],False)
            except Exception:
                log.exception('Thanos unsnap board update failed for draft %s',ctx.draft_id)
                await self._public(ctx,'Unsnap board update failed. Picks are held. Commissioner: retry with `!theme resume '+str(ctx.draft_id)+'`.')
                return False
            state=ctx.state;state['thanos_phase']='late';ctx.save_state(state)
            await self._public(ctx,'**UNSNAP! The 150 players have returned at their unchanged prices.** R9–10 are roundless, with no spending cap. Off-ADP players are now allowed for $0.')
        return True

    async def _schedule(self,ctx):
        if ctx.state.get('live_pick_number') is not None:return
        if not await self._transition(ctx):return
        state=ctx.state;teams=state['teams'];phase=state['thanos_phase']
        if all(count(t)>=10 for t in teams):
            state.update(thanos_phase='complete',scheduled_turns_finished=True,live_pick_number=None)
            ctx.save_state(state);db.set_draft_status(ctx.draft_id,'complete')
            await self._public(ctx,'**Thanos Draft complete!** Every team has 10 players.')
            return
        if phase=='snake':
            number=state.get('thanos_next_number',1)
            if number>5*len(teams):
                state['thanos_snake_finished']=True;ctx.save_state(state)
                if all(count(t)>=5 for t in teams):await self._schedule(ctx)
                else:await self._public(ctx,'R1–5 turns finished. Waiting for all skipped picks to be made up before the snap. No team is on the clock.')
                return
            index=self._team_index_for_pick(number,len(teams),5)
            round_number=(number-1)//len(teams)+1
        else:
            order=roundless_order(state)
            if not order:
                await self._public(ctx,f'All available teams have reached {stage_limit(state)} players. Waiting for outstanding makeup picks before the next stage.')
                return
            index=order[0];number=state.get('thanos_next_number',1);round_number=count(teams[index])+1
        state=ctx.state
        state.setdefault('thanos_turns',{})[str(number)]={'team':index,'round':round_number}
        state.update(live_pick_number=number,thanos_next_number=number+1)
        ctx.save_state(state)
        await self._open_pick_for_team(ctx,index,number)

    async def _advance_live_pick(self,ctx,pick_number):
        state=ctx.state
        if state.get('live_pick_number')!=pick_number:return
        state['live_pick_number']=None;ctx.save_state(state)
        await self._schedule(ctx)

    def _start_team_timer(self,ctx,state,team_idx,minutes):
        super()._start_team_timer(ctx,state,team_idx,minutes)
        # Theme remains able to expire a turn if the linked Timer process is
        # unavailable. Both callbacks share the draft lock and stale-token
        # checks, so duplicate expiry requests cannot skip two turns.
        team=ctx.state['teams'][team_idx]
        if ctx.state.get('timers_off') or team.get('timer_deadline') is None:return
        number=team['timer_pick_number']
        async def expire():await self._resolve_on_timeout(ctx,team_idx,number)
        _timer.start((ctx.draft_id,team_idx),max(0,team['timer_deadline']-time.time())/60,expire)

    async def validate_round_price(self,ctx,player,price,entry=None):
        state=ctx.state;phase=state.get('thanos_phase','snake')
        if phase not in ('snake','middle','late'):return 'Picks are held while the phase changes. Check `!status`.'
        try:record=canonical(state,player)
        except ValueError as exc:return str(exc)
        if record.get('off_sheet') and phase=='middle':return f'{player} is not on this draft’s ADP. Off-ADP players are blocked in R6–8 and return in R9–10.'
        if phase=='middle' and key(record['player']) in state.get('thanos_snapped',[]):return f'{record["player"]} is snapped and unavailable until everyone has eight players.'
        if price is None or amount(price)!=record['current']:return f'{record["player"]} costs ${record["current"]:g}. Submit it with that price.'
        return None

    def _check_budget(self,ctx,team,price):
        if price is None or not math.isfinite(float(price)):return 'Include a finite price, even $0.'
        if ctx.state.get('thanos_phase')=='snake' and price>0 and team.get('budget_spent',0)+price>BUDGET:
            return f'Your team has ${max(0,BUDGET-team.get("budget_spent",0)):g} left of its ${BUDGET} R1–5 budget.'
        return None

    def _budget_note(self,ctx,team):
        if ctx.state.get('thanos_phase')=='snake':return f'R1–5 budget remaining: **${max(0,BUDGET-team.get("budget_spent",0)):g}** of **${BUDGET}**.\n'
        return f'**No spending cap.** Total spent for roundless priority: **${team.get("budget_spent",0):g}**.\n'

    def _parse_submission(self,ctx,text):
        # The standard selection line allows `$Price Year` or `Year $Price`,
        # with an optional bench/position note for Team Sheet Bot.
        text=POSITION_RE.sub('',text)
        price=PRICE_RE.search(text)
        if price:text=POSITION_RE.sub('',text[:price.start()]+' '+text[price.end():])+' '+re.sub(r'\s','',price[1])
        parsed=super()._parse_submission(ctx,text)
        if parsed:
            player,year,price=parsed
            try:player=canonical(ctx.state,player)['player']
            except ValueError:pass
            return player,year,price
        return None

    def _timer_minutes(self,ctx,team,pick_number):
        turn=ctx.state.get('thanos_turns',{}).get(str(pick_number),{})
        round_number=turn.get('round',(pick_number-1)//max(1,len(ctx.state['teams']))+1)
        return anon_clock.minutes(self._settings(ctx),(round_number-1)*len(ctx.state['teams'])+1,
                                  len(ctx.state['teams']),team.get('skip_count',0))

    def _pick_instructions(self,ctx):
        number=ctx.state.get('live_pick_number') or 1
        return f"Submit in <#{ctx.state.get('timer_channel_id')}>: `{number}. :YourEmoji: Player Name $Price Year` (team emoji required, year optional)"

    async def on_pick(self,ctx,drafter,text):
        message=getattr(ctx,'message',None)
        if message is not None and (not getattr(message,'guild',None) or message.channel.id!=ctx.state.get('timer_channel_id')):
            return self._pick_instructions(ctx)+'. Direct picks are accepted only in the selection channel.'
        async with draft_lock(ctx.draft_id):
            if ctx.draft['status']!='active':return 'The draft is paused or has finished. No pick was accepted.'
            from public_picks import is_commissioner
            commissioner=message is not None and is_commissioner(getattr(message,'author',None))
            state=ctx.state
            text=text.strip()
            numbered=PICK_NUMBER_RE.match(text)
            if numbered:text=text[numbered.end():]
            logo=LOGO_RE.match(text)
            index=drafter['state'].get('team_index') if drafter else None
            if commissioner and logo:
                # Commissioners pick for whichever team's logo they post.
                index=logo_team_index(logo[1],state['teams'],int(numbered[1]) if numbered else state.get('live_pick_number'))
                if index is None:return f'{logo[1]} does not match one team in this draft. No pick was accepted.'
            if index is None or index>=len(state['teams']):
                if not commissioner:return 'You are not registered on a team in this draft.'
                index=None
            team=state['teams'][index] if index is not None else None
            if not commissioner and drafter['id'] not in team['member_ids']:return 'You are not registered on this team.'
            if logo:
                if not commissioner and not own_logo(logo[1],team['logo']):return f"Use your own team logo when submitting a pick. Your registered logo is {team['logo']}."
                text=text[logo.end():]
            elif message is not None:
                number=numbered[1] if numbered else ctx.state.get('live_pick_number') or 1
                return f'Include your team emoji: `{number}. :YourEmoji: Player Name $Price Year`. No pick was accepted.'
            parsed=self._parse_submission(ctx,text)
            if not parsed:return f"Use `{numbered[1] if numbered else ctx.state.get('live_pick_number') or 1}. :YourEmoji: Player Name $Price Year`. Include a price, even $0."
            player,year,price=parsed
            error=await self.validate_round_price(ctx,player,price)
            if error:return error
            taken=self._already_taken(ctx,player)
            if taken:return f'{player} has already been drafted by {taken}.'
            if not team['open_picks']:return 'Your team is not on the clock and has no skipped pick to make up. Use Draft List to leave options.'
            entry=team['open_picks'][0]
            if numbered and int(numbered[1])!=entry['pick_number']:return f"Your next owed pick is #{entry['pick_number']}. No pick was accepted."
            error=self._check_budget(ctx,team,price)
            if error:return error
            # A complete standard line is already the public record that the
            # sheet bots read. Reposting it would register a duplicate pick.
            typed=message is not None and not (getattr(message,'content','') or '').startswith('!')
            if typed and numbered and logo and not logo[1].startswith(':') and '$' in text:
                entry['public_message_id']=message.id
            await self._finalize_pick(ctx,index,entry,player,year,price)
            if typed:
                try:await message.add_reaction('✅')
                except Exception:log.warning('Could not react to Thanos pick message %s',message.id)
            return ''

    async def _finalize_pick(self,ctx,team_idx,entry,player,year,price):
        state=ctx.state;team=state['teams'][team_idx]
        current=next((p for p in team['open_picks'] if p['pick_number']==entry['pick_number']),None)
        if current is None:return
        if entry.get('public_message_id'):current['public_message_id']=entry['public_message_id']
        error=await self.validate_round_price(ctx,player,price,entry=current)
        error=error or self._check_budget(ctx,team,price)
        if not error:player=canonical(state,player)['player']
        if count(team)>=stage_limit(state):error='Your team has reached this stage’s roster limit.'
        taken=self._already_taken(ctx,player)
        if taken:error=f'{player} has already been drafted by {taken}.'
        if error:
            current.update(proposal=None,pending_from=[]);ctx.save_state(state)
            if state.get('live_pick_number')==current['pick_number'] and team.get('timer_deadline') is None and not state.get('timers_off'):
                # An invalid proposal resolved at expiry must not strand the
                # draft or grant a fresh full clock.
                team['timer_pick_number']=current['pick_number'];ctx.save_state(state)
                self._start_team_timer(ctx,state,team_idx,0)
            for mid in team['member_ids']:await ctx.dm(db.get_drafter(mid)['user_id'],error+' No pick was accepted; submit another player.')
            return
        from anon_lists import clear_team,prune_taken
        clear_team(team)
        # Save before base finalizer re-reads state. The original turn's round
        # remains in thanos_turns even when this is a later makeup.
        team['last_pick_number']=entry['pick_number']
        was_live=state.get('live_pick_number')==entry['pick_number']
        ctx.save_state(state)
        await super()._finalize_pick(ctx,team_idx,current,player,year,price)
        await prune_taken(ctx,{key(player):team['logo']},exclude=team['member_ids'])
        if not was_live and ctx.draft['status'] in ('active','setup') and ctx.state.get('live_pick_number') is None:
            await self._schedule(ctx)

    async def _try_consume_queued_pick(self,ctx,state,team_idx,entry):
        from anon_lists import consume
        if await consume(ctx,state,team_idx,entry):return True
        for mid in state['teams'][team_idx]['member_ids']:
            drafter=db.get_drafter(mid);queued=drafter['state'].get('queued_pick')
            if queued:
                error=await self.validate_round_price(ctx,queued['player'],queued['price'],entry=entry)
                if error:
                    db.update_drafter_state(mid,{'queued_pick':None});await ctx.dm(drafter['user_id'],error)
        return await super()._try_consume_queued_pick(ctx,ctx.state,team_idx,entry)

    async def resume_timers(self,ctx):
        if ctx.draft['status']!='active':return 0
        # Recover an interrupted phase transition or turn opening using the
        # saved dynamic assignment, never the base snake lookup.
        if ctx.state.get('live_pick_number') is None:
            async with draft_lock(ctx.draft_id):await self._schedule(ctx)
            return 1
        state=ctx.state;live=state['live_pick_number'];turn=state['thanos_turns'][str(live)]
        if not any(t.get('timer_pick_number')==live for t in state['teams']):
            async with draft_lock(ctx.draft_id):await self._open_pick_for_team(ctx,turn['team'],live)
            return 1
        return await super().resume_timers(ctx)

    async def on_status(self,ctx,drafter):
        state=ctx.state;index=drafter['state'].get('team_index')
        if index is None:return 'You are not assigned to a team yet.'
        team=state['teams'][index]
        return f'**Thanos · {team["logo"]} · {count(team)}/10 players**\n{PHASES[state.get("thanos_phase","snake")]}\n'+self._budget_note(ctx,team)

    async def override_pick(self,ctx,pick_number,team_ref):
        return 'Thanos turn order is computed automatically. Use `!theme resume <ID>` to recover a held transition, or `!anonpick <ID> <team> <player> [year] $price` for an owed/current pick.'

    async def available_players(self,ctx):
        state=ctx.state;taken={key(p['player']) for t in state['teams'] for p in t.get('pick_prices',{}).values()}
        unavailable=set(state.get('thanos_snapped',[])) if state.get('thanos_phase')=='middle' else set()
        rows=[f'{p["player"]} — ${p["price"]:g}' for k,p in state.get('thanos_pool',{}).items() if k not in taken|unavailable]
        return f'**Thanos · {len(rows)} available ADP players**',rows

    def report(self,ctx,snapped=False):
        state=ctx.state
        if snapped:
            selected=state.get('thanos_snapped',[])
            return '**Snapped players · '+str(len(selected))+'**\n'+'\n'.join(f'{state["thanos_pool"][k]["player"]} — ${state["thanos_pool"][k]["price"]:g}' for k in sorted(selected))
        return f'**Thanos · {PHASES[state.get("thanos_phase","snake")]}**\n'+str(len(state.get('thanos_snapped',[])))+' players selected for the snap.\nBoard: '+state.get('thanos_board',{}).get('url','Not created yet.')

    def board(self,ctx):
        '''Public pick order for !timerboard: on clock, upcoming, then owed makeups.'''
        state=ctx.state;teams=state.get('teams',[]);live=state.get('live_pick_number')
        phase=state.get('thanos_phase','snake')
        current=state.get('thanos_turns',{}).get(str(live),{}).get('team') if live is not None else None
        def row(index,pick=None,**flags):
            team=teams[index]
            names=' / '.join(db.get_drafter(mid)['display_name'] for mid in team['member_ids'])
            return dict(logo=team['logo'],name=names,spent=team.get('budget_spent',0),picks=count(team),
                        last=team.get('last_pick_number',0),skips=team.get('skip_count',0),pick=pick,**flags)
        rows=[row(current,live if phase=='snake' else None,on_clock=True)] if current is not None else []
        if phase=='snake':
            first=state.get('thanos_next_number',1);end=min(5*len(teams),first+len(teams)-1)
            rows+=[row(self._team_index_for_pick(n,len(teams),5),n) for n in range(first,end+1)]
        elif phase!='complete':
            rows+=[row(i) for i in roundless_order(state) if i!=current]
        owed=[row(i,owed=[p['pick_number'] for p in t['open_picks'] if p.get('skipped')])
              for i,t in enumerate(teams) if any(p.get('skipped') for p in t.get('open_picks',[]))]
        return dict(title='Thanos Draft — '+('Snake' if phase=='snake' else 'Roundless')+' Pick Order',
                    phase=PHASES[phase],pick=live,rows=rows,owed=owed)

    def clock_snapshot(self,ctx):
        draft=ctx.draft;state=ctx.state;settings=self._settings(ctx);now=time.time()
        live=state.get('live_pick_number');current=None;clocks=[]
        for i,team in enumerate(state.get('teams',[])):
            number=team.get('timer_pick_number')
            if number is None:continue
            turn=state.get('thanos_turns',{}).get(str(number),{})
            clock=dict(token=f'a:{i}:{number}',pick=number,round=turn.get('round',count(team)+1),
                       logo=team['logo'],deadline=team.get('timer_deadline'),
                       timer_minutes=self._timer_minutes(ctx,team,number),gm_ids=[db.get_drafter(mid)['user_id'] for mid in team['member_ids']])
            clock.update(anon_clock.clock_details(clock['deadline'],settings,now))
            if number==live:current=clock
            if clock['deadline'] is not None:clocks.append(clock)
        phase=state.get('thanos_phase','snake')
        wait=None
        if phase in ('snap_pending','unsnap_pending'):
            wait=PHASES[phase]+'. Commissioner: retry with `!theme resume '+str(ctx.draft_id)+'`.'
        elif not live and phase!='complete':
            wait='Waiting for outstanding makeup picks before the next stage. No team is on the clock.'
        return dict(draft_id=ctx.draft_id,mode='anon',presenter='theme',title='Thanos Draft',status=draft['status'],
                    public_picks=True,submission_channel=state.get('timer_channel_id'),
                    rounds=10,current=current,clocks=clocks if draft['status']=='active' and anon_clock.running(state,settings,now) else [],
                    phase_note=PHASES[phase],waiting_for_stage=wait,waiting_for_flux=None,
                    timers_off=bool(state.get('timers_off')),window_closed=settings.get('timer_window_et',True) and not anon_clock.in_window(now),
                    window_notice=anon_clock.window_info(draft,now),
                    window_delivery_complete=state.get('theme_window_delivery',{}).get('key') if state.get('theme_window_delivery',{}).get('complete') else None,
                    announcement_revision=state.get('announcement_revision',0),transitioning=bool(live and not current),finished=phase=='complete')
