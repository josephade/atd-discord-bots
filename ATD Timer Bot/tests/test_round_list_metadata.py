from datetime import datetime,timezone
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock,Mock
import discord
from test_timer_pause import functions


class RoundListMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_clock_identifies_team_for_multi_team_gms(self):
        team={'user_ids':[1,2],'name':'Duo','emoji':'<:OKST:123>'}
        ds=NS(current_team=team,current_team_idx=29,overall_pick=150,round_number=5,
              pick_in_round=30,effective_timer=lambda *args:2700,save=Mock())
        s=NS(draft=ds,channel_id=1,channel=NS(send=AsyncMock(return_value=NS(created_at=datetime.now(timezone.utc)))))
        ns=dict(DraftSession=object,datetime=datetime,timezone=timezone,discord=discord,
                log=Mock(),_pick_title=lambda s:'Round 5 of 10 - Pick 150',
                _team_mentions=lambda t:'<@1> <@2>',_pick_format=lambda s:'Player $Price',
                _dm_team=AsyncMock())
        functions(ns,'_ping_current')
        await ns['_ping_current'](s)
        embed=s.channel.send.call_args.kwargs['embed']
        self.assertEqual([(f.name,f.value) for f in embed.fields],[('Team','<:OKST:123>')])
