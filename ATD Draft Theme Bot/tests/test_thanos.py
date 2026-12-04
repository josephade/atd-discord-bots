"""Real SQLite, mocked Discord/Sheets; all Thanos stages and recovery paths."""
import copy
import ast
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import db
from test_readiness import fake_sheets as sheets
import themes
from themes.base import DraftContext,_draft_locks
from themes.thanos import ThanosTheme,roundless_order,count
from themes.anon_draft import _timer,_proposal_timer
from flux_rules import key


class ThanosTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old_db=db.DB_PATH
        db.DB_PATH=str(Path(self.tmp.name)/'theme.db');db.init_db();_draft_locks.clear()
        self.theme=ThanosTheme();self.settings={**self.theme.default_settings(),'timer_window_et':False,'pool_spreadsheet_id':'test-sheet-id'}
        self.id=db.create_draft(1,2,'thanos','Thanos test',self.settings)
        self.a=db.add_drafter(self.id,101,'GM A');self.b=db.add_drafter(self.id,102,'GM B')
        teams=[]
        for i,mid in enumerate((self.a,self.b)):
            teams.append(dict(index=i,logo=f'Team {i}',member_ids=[mid],budget_spent=0,open_picks=[],timer_pick_number=None,timer_deadline=None,skip_count=0))
            db.update_drafter_state(mid,{'team_index':i})
        db.set_draft_state(self.id,{'teams':teams,'timer_channel_id':2})
        self.channel=SimpleNamespace(send=AsyncMock(),id=2)
        self.bot=Mock();self.bot.get_channel.return_value=self.channel
        self.user=SimpleNamespace(send=AsyncMock());self.bot.get_user.return_value=self.user
        self.ctx=DraftContext(self.bot,self.id)
        self.pool={key(f'Player{i}'):dict(player=f'Player{i}',price=10,row=i+1) for i in range(450)}
        self.patches=[patch.object(sheets,'load_thanos_pool',return_value=self.pool,create=True),
                      patch.object(sheets,'ensure_thanos_board',return_value=dict(sheet='test-sheet-id',tab='Thanos test',gid=1,url='https://example.com/board'),create=True),
                      patch.object(sheets,'set_thanos_snap',create=True)]
        for p in self.patches:p.start()
        await self.theme.start(self.ctx);db.set_draft_status(self.id,'active')

    async def asyncTearDown(self):
        for i in range(2):_timer.cancel((self.id,i));_proposal_timer.cancel((self.id,i))
        for p in reversed(self.patches):p.stop()
        db.DB_PATH=self.old_db;self.tmp.cleanup()

    async def pick_current(self,player=None,price=10):
        state=self.ctx.state;number=state['live_pick_number']
        self.assertIsNotNone(number)
        turn=state['thanos_turns'][str(number)];index=turn['team']
        if player is None:
            taken={key(p['player']) for t in state['teams'] for p in t.get('pick_prices',{}).values()}
            blocked=set(state.get('thanos_snapped',[])) if state['thanos_phase']=='middle' else set()
            player=next(p['player'] for k,p in state['thanos_pool'].items() if k not in taken|blocked)
        drafter=db.get_drafter(state['teams'][index]['member_ids'][0])
        result=await self.theme.on_pick(self.ctx,drafter,f'{player} ${price}')
        self.assertEqual(result,'')
        return index

    async def test_complete_real_flow_snake_snap_roundless_unsnap_and_completion(self):
        order=[await self.pick_current() for _ in range(10)]
        self.assertEqual(order,[0,1,1,0,0,1,1,0,0,1]) # no R3/R6 flips
        self.assertEqual(self.ctx.state['thanos_phase'],'middle')
        snapped=self.ctx.state['thanos_snapped'];self.assertEqual(len(set(snapped)),150)
        taken={key(p['player']) for t in self.ctx.state['teams'] for p in t['pick_prices'].values()}
        self.assertFalse(taken.intersection(snapped))
        sheets.set_thanos_snap.assert_called_once()
        self.assertTrue(sheets.set_thanos_snap.call_args.args[-1])
        bad=self.ctx.state['thanos_pool'][snapped[0]]['player']
        self.assertIn('snapped',await self.theme.validate_round_price(self.ctx,bad,10))
        self.assertIn('R9',await self.theme.validate_round_price(self.ctx,'Unknown Hooper',0))
        # Spending already above $100 is permitted in the middle stage.
        state=self.ctx.state
        for t in state['teams']:t['budget_spent']=150
        self.ctx.save_state(state)
        for _ in range(6):await self.pick_current()
        self.assertEqual(self.ctx.state['thanos_phase'],'late')
        self.assertEqual([count(t) for t in self.ctx.state['teams']],[8,8])
        self.assertEqual(sheets.set_thanos_snap.call_count,2)
        self.assertFalse(sheets.set_thanos_snap.call_args.args[-1])
        self.assertIsNone(await self.theme.validate_round_price(self.ctx,bad,10))
        self.assertIsNone(await self.theme.validate_round_price(self.ctx,'Unknown Hooper',0))
        await self.pick_current('Unknown Hooper',0)
        for _ in range(3):await self.pick_current()
        self.assertEqual(self.ctx.state['thanos_phase'],'complete')
        self.assertEqual(self.ctx.draft['status'],'complete')
        self.assertEqual([count(t) for t in self.ctx.state['teams']],[10,10])
        self.assertTrue(self.theme.is_pick_phase_complete(self.ctx))

    async def test_caps_missing_and_wrong_prices_and_double_pick_are_rejected(self):
        member=db.get_drafter(self.a)
        self.assertIn('Include a price',await self.theme.on_pick(self.ctx,member,'Player0'))
        self.assertIn('costs $10',await self.theme.on_pick(self.ctx,member,'Player0 $9'))
        state=self.ctx.state;state['teams'][0]['budget_spent']=85;self.ctx.save_state(state)
        self.assertIn('$5',await self.theme.on_pick(self.ctx,member,'Player0 $10'))
        self.assertEqual(db.get_picks(self.id,self.a),[])
        state=self.ctx.state;state['teams'][0]['budget_spent']=0;self.ctx.save_state(state)
        await self.pick_current('Player0')
        before=self.ctx.state
        self.assertIn('already',await self.theme.on_pick(self.ctx,db.get_drafter(self.b),'Player0 $10'))
        self.assertEqual(before,self.ctx.state)

    async def test_roundless_repeats_cheapest_team_and_tiebreaks_match_timer(self):
        teams=[dict(budget_spent=20,pick_prices={str(i):{} for i in range(5)},last_pick_number=10,open_picks=[]),
               dict(budget_spent=40,pick_prices={str(i):{} for i in range(5)},last_pick_number=9,open_picks=[])]
        state=dict(thanos_phase='middle',teams=teams)
        self.assertEqual(roundless_order(state),[0,1])
        teams[0]['pick_prices']['next']={};teams[0]['budget_spent']=30
        self.assertEqual(roundless_order(state),[0,1])
        teams[0]['budget_spent']=40
        self.assertEqual(roundless_order(state),[1,0])
        teams[1]['open_picks']=[dict(skipped=True)]
        self.assertEqual(roundless_order(state),[0])
        teams[0]['pick_prices']={str(i):{} for i in range(8)}
        self.assertEqual(roundless_order(state),[])

    async def test_skipped_snake_pick_holds_snap_until_makeup_then_spends_once(self):
        state=self.ctx.state;entry=state['teams'][0]['open_picks'][0]
        async with _draft_locks.setdefault(self.id,__import__('asyncio').Lock()):
            await self.theme._skip_locked(self.ctx,0,entry,'Test skip')
        while self.ctx.state.get('live_pick_number') is not None:await self.pick_current()
        self.assertEqual(self.ctx.state['thanos_phase'],'snake')
        self.assertNotIn('thanos_snapped',self.ctx.state)
        # A first-round skip auto-skips that team's remaining snake turns.
        for _ in range(5):
            self.assertTrue(self.ctx.state['teams'][0]['open_picks'])
            result=await self.theme.on_pick(self.ctx,db.get_drafter(self.a),f'Player{300+count(self.ctx.state["teams"][0])} $10')
            self.assertEqual(result,'')
        self.assertEqual(self.ctx.state['thanos_phase'],'middle')
        self.assertEqual(self.ctx.state['teams'][0]['budget_spent'],50)

    async def test_restart_retries_same_snap_and_preserves_dynamic_clock(self):
        for _ in range(9):await self.pick_current()
        sheets.set_thanos_snap.side_effect=RuntimeError('Sheets down')
        await self.pick_current()
        self.assertEqual(self.ctx.state['thanos_phase'],'snap_pending')
        selected=list(self.ctx.state['thanos_snapped'])
        self.assertIsNone(self.ctx.state['live_pick_number'])
        sheets.set_thanos_snap.side_effect=None
        fresh=ThanosTheme();await fresh.resume_timers(self.ctx)
        self.assertEqual(self.ctx.state['thanos_snapped'],selected)
        self.assertEqual(self.ctx.state['thanos_phase'],'middle')
        data=fresh.clock_snapshot(self.ctx)
        self.assertEqual(data['current']['round'],6)
        deadline=data['current']['deadline'];await fresh.resume_timers(self.ctx)
        self.assertAlmostEqual(fresh.clock_snapshot(self.ctx)['current']['deadline'],deadline,delta=.1)

    async def test_draft_list_uses_phase_validation_and_flux_is_disabled(self):
        import anon_lists
        self.assertFalse(anon_lists.flux_window(self.ctx.draft,db.get_drafter(self.a))[0])
        payload=dict(version='test-version',expected_revision=0,picks=[dict(player='Unknown Hooper',price=1),dict(player='Player0',price=10)])
        await anon_lists.update(self.bot,self.id,101,1,payload)
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])
        self.assertEqual(self.ctx.state['teams'][0]['budget_spent'],10)

    async def test_public_duo_pick_and_replayed_finalizer_only_spend_once(self):
        mate=db.add_drafter(self.id,103,'Co-GM')
        db.update_drafter_state(mate,{'team_index':0})
        state=self.ctx.state;state['teams'][0]['member_ids'].append(mate);self.ctx.save_state(state)
        original=copy.deepcopy(self.ctx.state['teams'][0]['open_picks'][0])
        result=await self.theme.on_pick(self.ctx,db.get_drafter(mate),'Player0 $10')
        self.assertEqual(result,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])
        self.assertEqual(db.get_picks(self.id,mate),['Player0'])
        await self.theme._finalize_pick(self.ctx,0,original,'Player0','',10)
        self.assertEqual(self.ctx.state['teams'][0]['budget_spent'],10)

    async def test_normal_budget_off_adp_is_free_before_snap_and_names_are_canonical(self):
        self.assertIsNone(await self.theme.validate_round_price(self.ctx,'Unknown Hooper',0))
        self.assertIn('costs $0',await self.theme.validate_round_price(self.ctx,'Unknown Hooper',5))
        import anon_lists
        state=self.ctx.state;state['thanos_pool']['special hoopster']=dict(player='Special Hoopster',price=10,row=451)
        self.ctx.save_state(state)
        payload=dict(version='canonical-test',expected_revision=0,picks=[dict(player='Special',price=10)])
        await anon_lists.update(self.bot,self.id,101,1,payload)
        self.assertEqual(db.get_picks(self.id,self.a),['Special Hoopster'])
        self.assertIn('already',await self.theme.on_pick(self.ctx,db.get_drafter(self.b),'Special Hoopster $10'))

    async def test_second_start_and_flux_settings_cannot_reset_the_game(self):
        before=self.ctx.state
        with self.assertRaises(ValueError):await self.theme.start(self.ctx)
        self.assertEqual(before,self.ctx.state)
        db.update_draft_settings(self.id,{'require_flux':True,'budget':500,'rounds':20,'snap_count':1})
        settings=self.theme._settings(self.ctx)
        self.assertEqual((settings['budget'],settings['rounds'],settings['snap_count']),(90,10,150))
        self.assertFalse(settings['require_flux'])
        from flux_gate import hold_for_round
        self.assertFalse(hold_for_round(self.ctx,self.ctx.state,2))

    async def test_public_channel_routes_and_dm_cannot_submit_or_queue(self):
        import public_picks
        draft,member=public_picks.resolve(1,2,101)
        self.assertEqual(draft['id'],self.id)
        self.assertEqual(member['id'],self.a)
        self.assertIsNone(public_picks.resolve(1,99,101))
        self.assertIsNone(public_picks.resolve(9,2,101))
        with self.assertRaises(ValueError):public_picks.resolve(1,2,999)
        dm=SimpleNamespace(guild=None,channel=SimpleNamespace(id=900))
        reply=await self.theme.on_pick(DraftContext(self.bot,self.id,message=dm),member,'Player0 $10')
        self.assertIn('<#2>',reply)
        self.assertEqual(db.get_picks(self.id,self.a),[])
        state=self.ctx.state;state['teams'][0]['logo']='<:Pacers:123>';self.ctx.save_state(state)
        message=SimpleNamespace(id=5,content='!pick <:Pacers:123> Player0 $10',guild=SimpleNamespace(id=1),channel=SimpleNamespace(id=2))
        reply=await self.theme.on_pick(DraftContext(self.bot,self.id,message=message),member,'<:Pacers:123> Player0 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])

    async def post(self,member_id,content):
        import public_picks
        self.assertTrue(public_picks.NUMBERED_PICK_RE.fullmatch(content))
        message=SimpleNamespace(id=77,content=content,guild=SimpleNamespace(id=1),channel=SimpleNamespace(id=2),add_reaction=AsyncMock())
        return message,await self.theme.on_pick(DraftContext(self.bot,self.id,message=message),db.get_drafter(member_id),content)

    def pick_lines(self):
        return [c.args[0] for c in self.channel.send.call_args_list if c.args and c.args[0][:1].isdigit()]

    async def test_team_emoji_is_mandatory(self):
        state=self.ctx.state;state['teams'][0]['logo']='<:Pacers:123>';self.ctx.save_state(state)
        message,reply=await self.post(self.a,'1. Player0 $10')
        self.assertIn('Include your team emoji',reply)
        message.add_reaction.assert_not_called()
        self.assertEqual(db.get_picks(self.id,self.a),[])
        self.assertEqual(self.ctx.state['live_pick_number'],1)
        message,reply=await self.post(self.a,'1. <:Pacers:123> Player0 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])
        message.add_reaction.assert_awaited_once_with('✅')

    async def test_other_server_copy_of_own_logo_is_accepted(self):
        from themes.thanos import own_logo
        names=('MIN','Min','MIN~1','MIN~2','MIN~6','MIN~7','MIN2','MIN_Old','Minn','Wolves','Timberwolves','Timberwolves_Old','MinnesotaTimberwolves')
        for typed in names:
            for registered in [f'<:{n}:1>' for n in names]+['<:MIN:1> Timberwolves',':MIN~3:']:
                self.assertTrue(own_logo(f'<:{typed}:999>',registered),(typed,registered))
            for other in ('<:MIL:2>','<:MIA:2>','<:MEM:2>','<:Knicks:2>','<:76ers:2>','🐺'):
                self.assertFalse(own_logo(f'<:{typed}:999>',other),(typed,other))
        self.assertFalse(own_logo('<:TOR2:1>','<:Knicks:2>'))
        self.assertTrue(own_logo('<:76ers~2:1>','<:76ers:2>'))
        state=self.ctx.state;state['teams'][0]['logo']='<:MIN:1>';state['teams'][1]['logo']='<:Minn:2>';self.ctx.save_state(state)
        message,reply=await self.post(self.a,'1. <:MIN:999> Player0 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])
        message.add_reaction.assert_awaited_once_with('✅')

    async def test_commissioner_can_pick_for_any_team_by_logo(self):
        import public_picks
        person=lambda uid,admin=False,roles=(),bot=False:SimpleNamespace(id=uid,bot=bot,guild_permissions=SimpleNamespace(administrator=admin),
                                                                 roles=[SimpleNamespace(name=r) for r in roles])
        state=self.ctx.state
        state['teams'][0]['logo']='<:MIN:1>';state['teams'][1]['logo']='<:Hornets:2>'
        self.ctx.save_state(state)
        async def send(author,content):
            message=SimpleNamespace(id=78,content=content,author=author,guild=SimpleNamespace(id=1),channel=SimpleNamespace(id=2),add_reaction=AsyncMock())
            _,member=public_picks.resolve(1,2,author.id,public_picks.is_commissioner(author))
            return message,await self.theme.on_pick(DraftContext(self.bot,self.id,message=message),member,content)
        # The Hornets GM has no commissioner powers: still own team only.
        _,reply=await send(person(102),'1. <:MIN~6:9> Player0 $10')
        self.assertIn('Use your own team logo',reply)
        commissioner=person(102,roles=['LeComissioner'])
        for content,expected in (('1. <:Knicks:5> Player0 $10','does not match one team'),('1. Player0 $10','team emoji'),
                                 ('1. <:MIN:9> Player0 $9','costs $10'),('1. <:Hornets:2> Player0 $10','not on the clock'),
                                 ('2. <:MIN:9> Player0 $10','#1')):
            _,reply=await send(commissioner,content)
            self.assertIn(expected,reply)
        self.assertEqual(db.get_picks(self.id,self.a),[])
        message,reply=await send(commissioner,'1. <:MIN~6:9> Player0 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])
        self.assertEqual(db.get_picks(self.id,self.b),[])
        message.add_reaction.assert_awaited_once_with('✅')
        # An administrator who is not a GM in this draft can also enter picks.
        _,reply=await send(person(999,admin=True),'2. <:Hornets:2> Player1 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.b),['Player1'])
        self.assertFalse(public_picks.is_commissioner(person(5,admin=True,bot=True)))
        with self.assertRaises(ValueError):await send(person(998),'3. <:Hornets:2> Player2 $10')

    async def test_budget_cap_is_90_in_the_snake_stage(self):
        state=self.ctx.state;team=state['teams'][0]
        team['budget_spent']=80
        self.assertFalse(self.theme._check_budget(self.ctx,team,10))
        self.assertIn('$10 left of its $90',self.theme._check_budget(self.ctx,team,11))
        # A team already over the cap can still finish with $0 players.
        team['budget_spent']=95
        self.assertFalse(self.theme._check_budget(self.ctx,team,0))
        self.assertIn('$0 left of its $90',self.theme._check_budget(self.ctx,team,1))

    async def test_unicode_team_emoji_is_accepted(self):
        state=self.ctx.state;state['teams'][0]['logo']='🦅';self.ctx.save_state(state)
        _,reply=await self.post(self.a,'1. 🦅 Player0 $10')
        self.assertEqual(reply,'')
        self.assertEqual(db.get_picks(self.id,self.a),['Player0'])

    async def test_complete_standard_line_is_not_reposted_but_following_queued_pick_is(self):
        state=self.ctx.state;state['teams'][0]['logo']='<:Pacers:123>';self.ctx.save_state(state)
        db.update_drafter_state(self.b,{'queued_pick':{'player':'Player1','year':'','price':10}})
        _,reply=await self.post(self.a,'1. <:Pacers:123> Player0 $10 2013')
        self.assertEqual(reply,'')
        self.assertEqual(self.ctx.state['teams'][0]['pick_prices']['1'],{'player':'Player0','year':'2013','price':10})
        self.assertEqual(self.pick_lines(),['2. Team 1 Player1 $10'])

    async def test_standard_line_rejects_wrong_number_logo_and_price(self):
        state=self.ctx.state;state['teams'][0]['logo']='<:Pacers:123>';self.ctx.save_state(state)
        for text,expected in (('4. <:Pacers:123> Player0 $10','#1'),('1. <:Bulls:9> Player0 $10','own team logo'),
                              ('1. <:Pacers:123> Player0 $9','costs $10'),('1. <:Pacers:123> Player0','Include a price')):
            message,reply=await self.post(self.a,text)
            self.assertIn(expected,reply)
            message.add_reaction.assert_not_called()
        self.assertEqual(db.get_picks(self.id,self.a),[])
        self.assertEqual(self.pick_lines(),[])

    async def test_standard_line_field_orders_and_ordinary_chat(self):
        import public_picks
        for text in ('Player0 $10 2013','Player0 2013 $10',"Player0 '13 ($10) Bench PF",'Player0 $10 2013 SF'):
            player,year,price=self.theme._parse_submission(self.ctx,text)
            self.assertEqual((player,year[-2:],price),('Player0','13',10),text)
        for text in ('10.5 is too high','nice pick','1','1. Team A\n2. Team B','!pick Player0 $10'):
            self.assertIsNone(public_picks.NUMBERED_PICK_RE.fullmatch(text),text)

    async def test_board_shows_snake_then_roundless_order_and_owed_makeups(self):
        board=self.theme.board(self.ctx)
        self.assertEqual([(r['pick'],r['name']) for r in board['rows']],[(1,'GM A'),(2,'GM B'),(3,'GM B')])
        self.assertTrue(board['rows'][0]['on_clock'])
        for _ in range(10):await self.pick_current()
        board=self.theme.board(self.ctx);state=self.ctx.state
        live=state['thanos_turns'][str(state['live_pick_number'])]['team']
        self.assertIn('Roundless',board['title'])
        self.assertEqual([r['logo'] for r in board['rows']],[f'Team {live}',f'Team {1-live}'])
        self.assertEqual((board['rows'][0]['spent'],board['rows'][0]['picks']),(50,5))
        entry=state['teams'][live]['open_picks'][0]
        async with _draft_locks.setdefault(self.id,__import__('asyncio').Lock()):
            await self.theme._skip_locked(self.ctx,live,entry,'Test skip')
        board=self.theme.board(self.ctx)
        self.assertEqual([r['logo'] for r in board['rows']],[f'Team {1-live}'])
        self.assertEqual([(r['logo'],r['owed'],r['skips']) for r in board['owed']],[(f'Team {live}',[entry['pick_number']],1)])

    async def test_board_is_only_returned_by_the_bridge_on_request_for_thanos(self):
        from aiohttp.test_utils import TestClient,TestServer
        import timer_bridge
        async with TestClient(TestServer(timer_bridge.create_app(self.bot,'key'))) as client:
            url=f'/clock/{self.id}?channel=2&guild=1';headers={'Authorization':'Bearer key'}
            self.assertNotIn('board',await (await client.get(url,headers=headers)).json())
            self.assertEqual((await (await client.get(url+'&board=1',headers=headers)).json())['board']['pick'],1)

    async def test_normal_schedule_uses_actual_roundless_round_and_skip_penalties(self):
        team=self.ctx.state['teams'][0]
        state=self.ctx.state
        for rnd,expected in ((1,60),(2,60),(3,45),(6,45),(7,30),(10,30)):
            state['thanos_turns']['99']={'team':0,'round':rnd};self.ctx.save_state(state)
            team['skip_count']=0
            self.assertEqual(self.theme._timer_minutes(self.ctx,team,99),expected)
            team['skip_count']=2
            self.assertEqual(self.theme._timer_minutes(self.ctx,team,99),expected-20)
        team['skip_count']=3
        self.assertEqual(self.theme._timer_minutes(self.ctx,team,99),0)
        snapshot=self.theme.clock_snapshot(self.ctx)
        self.assertTrue(snapshot['public_picks'])
        from clock_card import clock_embed
        self.assertIn('1. :YourEmoji: Player Name $Price Year',clock_embed(snapshot).description)
        self.assertNotIn('privately',clock_embed(snapshot).description)


if __name__=='__main__':unittest.main()


class BoardIOTests(unittest.TestCase):
    def functions(self,book):
        tree=ast.parse((Path(__file__).resolve().parents[1]/'sheets.py').read_text(encoding='utf-8'))
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('load_thanos_pool','set_thanos_snap','ensure_thanos_board')]
        ns={'_client':Mock(return_value=SimpleNamespace(open_by_key=Mock(return_value=book)))}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'sheets.py','exec'),ns)
        return ns

    def test_pool_uses_displayed_value_and_rejects_duplicate_or_missing_prices(self):
        ws=Mock();book=Mock();book.worksheet.return_value=ws
        ws.get_all_values.return_value=[['Position','Player','ADP','Value'],['Guard','A Player','1.5','$12']]
        load=self.functions(book)['load_thanos_pool']
        self.assertEqual(load('book','ADP')['a player']['price'],12)
        ws.get_all_values.return_value.append(['Big','A Player','2','$12'])
        with self.assertRaises(ValueError):load('book','ADP')
        ws.get_all_values.return_value=[['Position','Player','ADP','Value'],['Guard','A Player','1.5','']]
        with self.assertRaises(ValueError):load('book','ADP')

    def test_snap_hides_only_selected_adp_rows_and_unsnap_restores_same_rows(self):
        book=Mock();ws=Mock();ws.id=222;ws.col_values.return_value=['Player','A','B','C'];book.get_worksheet_by_id.return_value=ws
        hide=self.functions(book)['set_thanos_snap']
        board=dict(sheet='book',gid=222);pool={'a':dict(player='A',row=1),'c':dict(player='C',row=3)}
        for flag in (True,False):
            hide(board,pool,['a','c'],flag)
            requests=book.batch_update.call_args.args[0]['requests']
            self.assertEqual([r['updateDimensionProperties']['range']['sheetId'] for r in requests],[222,222])
            self.assertEqual([r['updateDimensionProperties']['range']['startIndex'] for r in requests],[1,3])
            self.assertTrue(all(r['updateDimensionProperties']['properties']['hiddenByUser']==flag for r in requests))
        before=book.batch_update.call_count;ws.col_values.return_value=['Player','C','B','A']
        with self.assertRaises(ValueError):hide(board,pool,['a','c'],True)
        self.assertEqual(before,book.batch_update.call_count)

    def test_board_uses_existing_adp_and_preserves_cells_and_preexisting_hidden_rows(self):
        board=Mock();board.id=222;board.col_values.return_value=['Player','A Player']
        book=Mock();book.worksheet.return_value=board
        book.fetch_sheet_metadata.return_value={'sheets':[{'properties':{'sheetId':222},'data':[{'startRow':0,'rowMetadata':[{}, {'hiddenByUser':True}]}]}]}
        ns=self.functions(book)
        result=ns['ensure_thanos_board']('book','ADP',35,{'a player':dict(player='A Player',price=13,row=1)})
        self.assertEqual(result['gid'],222)
        self.assertEqual(result['tab'],'ADP')
        self.assertEqual(result['initially_hidden_rows'],[1])
        board.update.assert_not_called();board.duplicate.assert_not_called()
        book.add_worksheet.assert_not_called()
