import ast
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from round_lists import split_round_header, select_list, consume_list, track_scheduled
from test_autopick import namespace
from test_default_years import namespace as parser_namespace


def slot(name, emoji=':Morgan:', channel=1):
    return {'picks':[{'player':name}], 'emoji':emoji, 'channel_id':channel}


class RoundListTests(unittest.TestCase):
    def test_headers_and_legacy_syntax(self):
        self.assertEqual(split_round_header('round 5\nPlayer A $10'), ('5','Player A $10'))
        self.assertEqual(split_round_header('Player A $10'), (None,'Player A $10'))
        for raw in ('round 0\nPlayer','round 11\nPlayer','round x\nPlayer'):
            with self.assertRaises(ValueError): split_round_header(raw)

    def test_team_channel_and_round_are_independent(self):
        entry={'emoji':':Other:', 'picks':[], 'round_lists':{'5':slot('A'),'6':slot('B')}}
        turn=dict(round=5,team_emoji=':Morgan:',channel_id=1)
        picks,key,emoji=select_list(entry,turn)
        self.assertEqual((picks[0]['player'],key,emoji),('A','5',':Morgan:'))
        self.assertEqual(select_list(entry,dict(turn,team_emoji=':Other:'))[0],[])
        self.assertEqual(select_list(entry,dict(turn,channel_id=2))[0],[])
        self.assertEqual(select_list(entry,dict(turn,team_emoji=None))[0],[])
        consume_list(entry,key,picks)
        self.assertIn('6',entry['round_lists'])
        self.assertEqual(select_list(entry,dict(turn,round=6))[0][0]['player'],'B')

    def test_reload_and_fresh_replacements_survive_old_pick_completion(self):
        entry=json.loads(json.dumps({'round_lists':{'5':slot('A'),'6':slot('B')}}))
        old=entry['round_lists']['5']['picks']
        entry['round_lists']['5']=slot('New')
        self.assertFalse(consume_list(entry,'5',old))
        self.assertEqual(entry['round_lists']['5']['picks'][0]['player'],'New')

    def test_manual_team_pick_consumes_only_its_round_and_price_is_required(self):
        entry={'round_lists':{'5':slot('A'),'6':slot('B')}}
        turn=dict(round=5,price_required=True)
        changed,_=track_scheduled(entry,1,turn,2,'150. :Morgan: Manual Player')
        self.assertFalse(changed)
        changed,_=track_scheduled(entry,1,turn,2,'150. :Morgan: Manual Player $10')
        self.assertTrue(changed)
        self.assertEqual(list(entry['round_lists']),['6'])

    def test_other_team_taking_a_future_option_removes_it_and_returns_notice(self):
        entry={'round_lists':{'6':slot('Shawn Kemp')}}
        changed,notices=track_scheduled(entry,1,dict(round=5),2,'145. :Other: Shawn Kemp $10')
        self.assertTrue(changed)
        self.assertEqual(notices,[('6','Shawn Kemp')])
        self.assertEqual(entry['round_lists']['6']['picks'],[])


class BackToBackAutoPickTests(unittest.IsolatedAsyncioTestCase):
    async def test_timer_prompt_selects_round_list_only_for_its_team(self):
        ns=namespace()
        user=NS(id=74,display_name='GM')
        channel=NS(id=1)
        spy=AsyncMock()
        ns.update(DRAFT_CHANNEL_ID=1,TIMER_BOT_ID=999,_last_autopick=None,
                  bot=NS(user=NS(id=1000),process_commands=AsyncMock()),
                  _PICK_NUM_RE=re.compile(r'Pick\s+(\d+)',re.I),_do_auto_pick=spy,
                  _data={'74':{'enabled':True,'picks':[],'emoji':':Other:',
                               'round_lists':{'5':slot('A'),'6':slot('B')}}})
        embed=NS(title='Round 5 of 10 - Pick 150',description="it's your turn $Price",
                 fields=[NS(name='Team',value=':Morgan:')])
        message=NS(author=NS(id=999,bot=True),channel=channel,content='',mentions=[user],embeds=[embed])
        await ns['on_message'](message)
        await asyncio.sleep(0)
        spy.assert_awaited_once_with(channel,user,150)
        spy.reset_mock()
        embed.fields[0].value=':Other:'
        await ns['on_message'](message)
        await asyncio.sleep(0)
        spy.assert_not_awaited()

    async def test_last_pick_round_5_then_first_pick_round_6(self):
        ns=namespace()
        user=NS(id=74,display_name='GM',send=AsyncMock())
        channel=NS(id=1,send=AsyncMock())
        ns.update(_data={'74':{'enabled':True,'emoji':':Other:','picks':[],
                  'round_lists':{'5':slot('Shawn Kemp'),'6':slot('Terry Porter')}},
                         '75':{'emoji':':Morgan:','picks':[],
                  'round_lists':{'5':slot('Another option'),'6':slot('Next round')}}},
                  _last_autopick=None,_resolve_emoji_input=lambda x:x,_is_valid_emoji=lambda x:True,
                  _save_data=Mock(),_fetch_availability=Mock(return_value={}),
                  _fetch_roster_names=Mock(return_value=set()),
                  _flux_turn=dict(round=5,team_emoji=':Morgan:',channel_id=1,pick_num=150,user_ids=[74,75]))
        await ns['_do_auto_pick_inner'](channel,user,150,set())
        self.assertIn('150. :Morgan: Shawn Kemp',channel.send.call_args.args[0])
        self.assertNotIn('5',ns['_data']['74']['round_lists'])
        self.assertIn('6',ns['_data']['74']['round_lists'])
        self.assertIn('6',ns['_data']['75']['round_lists'])
        ns['_flux_turn']=dict(round=6,team_emoji=':Morgan:',channel_id=1,pick_num=151,user_ids=[74,75])
        await ns['_do_auto_pick_inner'](channel,user,151,set())
        self.assertIn('151. :Morgan: Terry Porter',channel.send.call_args.args[0])
        self.assertEqual(channel.send.await_count,2)
        self.assertEqual(ns['_data']['74']['round_lists'],{})


class RoundListCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_save_replace_clear_one_round_without_touching_the_other(self):
        tree=ast.parse((Path(__file__).resolve().parents[1]/'bot.py').read_text(encoding='utf-8'))
        nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
               and n.name in ('cmd_setlist','cmd_clearpicks','_ensure_user')]
        for n in nodes:n.decorator_list=[]
        ns=parser_namespace()
        def discard(coro):coro.close()
        ns.update(split_round_header=split_round_header,select_list=select_list,
                  _dm_only=lambda ctx:True,_data={},_save_data=Mock(),
                  _ensure_team_emoji=AsyncMock(return_value=':Morgan:'),
                  _confirm_team_setup=AsyncMock(),_user_draft_channel={},DRAFT_CHANNEL_ID=1,
                  asyncio=NS(create_task=discard))
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'commands','exec'),ns)
        ctx=NS(author=NS(id=74),send=AsyncMock())
        await ns['cmd_setlist'](ctx,text='round 5\nShawn Kemp $10')
        await ns['cmd_setlist'](ctx,text='round 6\nTerry Porter $5')
        await ns['cmd_setlist'](ctx,text='round 5\nPaul George $20')
        self.assertEqual(ns['_data']['74']['round_lists']['6']['picks'][0]['player'],'Terry Porter')
        await ns['cmd_clearpicks'](ctx,text='round 5')
        self.assertEqual(list(ns['_data']['74']['round_lists']),['6'])
        await ns['cmd_clearpicks'](ctx)
        self.assertEqual(ns['_data']['74']['round_lists'],{})
