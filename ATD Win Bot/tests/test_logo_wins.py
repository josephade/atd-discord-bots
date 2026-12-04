import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,Mock

from logo_wins import build_logo_wins,canonical_team,find_logos,team_key,logo_emoji_index
from test_wins import command_namespace,typing


def entry(*owners):
    return {'drafters':list(owners)}


class LogoWinTotalsTests(unittest.TestCase):
    def test_emoji_inventory_is_scanned_once_and_lookups_do_not_rescan(self):
        visits=[]
        def inventory():
            for i in range(8081):
                visits.append(i)
                yield ('Lakers~9' if i == 8080 else f'unrelated_{i}', f'<:logo:{i}>')
        index=logo_emoji_index(inventory())
        for _ in range(161):
            self.assertEqual(index[team_key('Los Angeles Lakers')],'<:logo:8080>')
        self.assertEqual(len(visits),8081)

    def test_unknown_symbol_is_not_mapped_to_an_empty_alias(self):
        self.assertEqual(canonical_team('🛸'),'🛸')

    def test_ten_fifty_win_drafts_total_five_hundred_and_count_duo_once(self):
        history={f'ATD {i}':{'Los Angeles Lakers':entry('A','B')} for i in range(1,11)}
        logos,gaps=build_logo_wins(history,lambda *args:50)
        self.assertEqual((logos[0]['wins'],logos[0]['counted'],logos[0]['average']),(500,10,50))
        self.assertEqual(gaps['counted'],10)

    def test_emoji_variants_and_d1_aliases_merge_without_double_counting(self):
        history={'ATD 1':{'<:Lakers:123>':entry('A')},
                 'ATD 1-D1':{'Los Angeles Lakers':entry('B')},
                 'ATD 2':{':Lakers~9:':entry('A')}}
        logos,_=build_logo_wins(history,lambda *args:50)
        self.assertEqual(len(logos),1)
        self.assertEqual((logos[0]['wins'],logos[0]['counted']),(100,2))

    def test_distinct_teams_remain_distinct_and_laker_query_works(self):
        names=['Los Angeles Lakers','Minneapolis Lakers','Houston Rockets','Denver Rockets']
        history={f'ATD {i}':{name:entry('A')} for i,name in enumerate(names,1)}
        logos,_=build_logo_wins(history,lambda *args:50)
        self.assertEqual(len(logos),4)
        self.assertEqual(find_logos(logos,'Laker')[0]['name'],'Los Angeles Lakers')
        self.assertEqual(len(find_logos(logos,'Rockets')),2)

    def test_missing_conflicting_zero_invalid_and_division_results(self):
        history={f'ATD {i}':{'Lakers':entry('A')} for i in range(1,6)}
        history['ATD 1-D2']={'Lakers':entry('A')}
        values={'1':0,'2':None,'3':-5,'4':90,'5':40}
        logos,gaps=build_logo_wins(history,lambda n,*args:values[n])
        logo=logos[0]
        self.assertEqual((logo['wins'],logo['counted'],logo['average'],logo['missing']),(40,2,20,4))
        self.assertEqual(gaps['unsupported_divisions'],1)
        self.assertIsNone(next(r for r in logo['results'] if r['division']==2)['wins'])

    def test_multi_team_gm_result_is_not_borrowed_for_two_logos(self):
        history={'ATD 1':{'Lakers':entry('A'),'Boston Celtics':entry('A','B')}}
        calls=[]
        def lookup(n,owners,title):
            calls.append(owners)
            return 50 if owners else None
        logos,_=build_logo_wins(history,lookup)
        byname={x['name']:x for x in logos}
        self.assertEqual(byname['Los Angeles Lakers']['counted'],0)
        self.assertEqual(byname['Boston Celtics']['wins'],50)
        self.assertNotIn('A',[owner for owners in calls for owner in owners])

    def test_owner_aliases_are_considered_when_checking_multi_team_ambiguity(self):
        history={'ATD 1':{'Lakers':entry('A'),'Boston Celtics':entry('Old A')}}
        logos,_=build_logo_wins(history,lambda n,owners,t:50 if owners else None,
                                owner_key=lambda owner:'A')
        self.assertTrue(all(x['counted']==0 for x in logos))


class LogoWinsCommandTests(unittest.IsolatedAsyncioTestCase):
    def setup_command(self):
        ns=command_namespace()
        tree=ast.parse((Path(__file__).resolve().parents[1]/'bot.py').read_text(encoding='utf-8'))
        names={'LogoWinsView','_logo_wins_emoji','cmd_logowins'}
        nodes=[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
        for n in nodes:
            if not isinstance(n,ast.ClassDef):n.decorator_list=[]
        ns.update(asyncio=asyncio,build_logo_wins=build_logo_wins,find_logos=find_logos,
                  canonical_team=canonical_team,team_key=team_key,logo_emoji_index=logo_emoji_index,
                  _get_raw=AsyncMock(return_value=[['Name','Draft 1','Draft 2'],['GM','50','40']]),
                  _load_lottos=lambda:{'ATD 1':{'Lakers':entry('GM')},'ATD 2':{'Lakers':entry('GM')}},
                  _resolve_emoji=lambda q:q,_lookup_emoji_team=lambda name:'Los Angeles Lakers')
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'bot.py','exec'),ns)
        return ns

    async def test_leaderboard_uses_rendered_logos_and_total_average(self):
        ns=self.setup_command()
        class Emoji:
            name='Lakers'
            def __str__(self):return '<:Lakers:123>'
        ctx=NS(typing=typing,send=AsyncMock(),guild=NS(emojis=[Emoji()]))
        await ns['cmd_logowins'](ctx)
        sent=ctx.send.call_args.kwargs
        self.assertIn('<:Lakers:123>',sent['embed'].description)
        self.assertIn('90W',sent['embed'].description)
        self.assertIn('45.0 avg',sent['embed'].description)
        self.assertNotIn('```',sent['embed'].description)

    async def test_team_detail_lists_missing_draft_and_excludes_it_from_average(self):
        ns=self.setup_command()
        ns['_load_lottos']=lambda:{f'ATD {n}':{'Lakers':entry('GM')} for n in (1,2,3)}
        ctx=NS(typing=typing,send=AsyncMock(),guild=NS(emojis=[]))
        await ns['cmd_logowins'](ctx,args='Laker')
        desc=ctx.send.call_args.kwargs['embed'].description
        self.assertIn('90 wins',desc)
        self.assertIn('45.0 AVG',desc)
        self.assertIn('1 appearances without usable wins',desc)
        self.assertIn('ATD 3',desc)
        self.assertIn('Wins unavailable',desc)

    async def test_ambiguous_team_query_explains_choices(self):
        ns=self.setup_command()
        ns['_load_lottos']=lambda:{'ATD 1':{'Denver Rockets':entry('GM'),'Houston Rockets':entry('Other')}}
        ctx=NS(typing=typing,send=AsyncMock(),guild=NS(emojis=[]))
        await ns['cmd_logowins'](ctx,args='Rockets')
        desc=ctx.send.call_args.kwargs['embed'].description
        self.assertIn('Several teams match',desc)
        self.assertIn('Denver Rockets',desc)

    async def test_leaderboard_has_fifteen_teams_per_page_and_continuing_ranks(self):
        ns=self.setup_command()
        ns['_get_raw'].return_value=[['Name']+[f'Draft {i}' for i in range(1,17)],['GM']+['50']*16]
        ns['_load_lottos']=lambda:{f'ATD {i}':{f'Team {i:02}':entry('GM')} for i in range(1,17)}
        ctx=NS(typing=typing,send=AsyncMock(),guild=NS(emojis=[]))
        await ns['cmd_logowins'](ctx)
        view=ctx.send.call_args.kwargs['view']
        self.assertEqual(view.per_page,15)
        self.assertEqual(view.total_pages,2)
        self.assertIn('**15.**',view.get_embed().description)
        self.assertNotIn('**16.**',view.get_embed().description)
        view.page=1
        self.assertIn('**16.**',view.get_embed().description)
