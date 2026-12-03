import csv
import io
import json
import os
import sys
import tempfile
import unittest

from aiohttp import CookieJar
from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pricing
import security
import server
from config import Settings
from store import Store

SECRET = 'test-secret'
PASSWORD = 'correct horse'


class FakeEmail:
    def __init__(self, error=None):
        self.sent = []
        self.error = error

    def __call__(self, settings, recipient, link, answered, total):
        if self.error:
            raise self.error
        self.sent.append(dict(recipient=recipient, link=link, answered=answered, total=total))


class SiteTestCase(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(
            session_secret=SECRET,
            ip_hash_salt='salt',
            db_path=os.path.join(self.tmp.name, 'test.sqlite3'),
            admin_password=PASSWORD,
            public_base_url='https://vote.example',
            cookie_secure=False,
        )
        self.email = FakeEmail()
        self.exports = []
        self.review_exports = []
        app = server.create_app(self.settings, email_sender=self.email, sheets_exporter=self.fake_export, review_sheets_exporter=self.fake_review_export)
        self.store = app[server.STORE]
        self.store.set_setting('voting_open', '1')
        return app

    def fake_export(self, settings, tabs):
        self.exports.append(tabs)
        return 'https://sheets.example/results'

    def fake_review_export(self, settings, tabs):
        self.review_exports.append(tabs)
        return {tab['mode']:f"https://sheets.example/{tab['mode']}" for tab in tabs.values()}

    async def new_client(self):
        client = TestClient(TestServer(self.app), cookie_jar=CookieJar(unsafe=True))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def start_voter(self, client=None, username='Hoops Fan'):
        client = client or self.client
        response = await client.post('/api/session', json={'username': username})
        self.assertEqual(response.status, 200, await response.text())
        return client

    async def next_card(self, client=None):
        response = await (client or self.client).get('/api/card')
        self.assertEqual(response.status, 200)
        return await response.json()

    async def vote_next(self, client=None, index=2):
        card = await self.next_card(client)
        response = await (client or self.client).put(
            f"/api/votes/{card['player']['id']}",
            json={'answer_type': 'option', 'price': card['options'][index]},
        )
        self.assertEqual(response.status, 200, await response.text())
        return card

    async def login_admin(self, client=None):
        response = await (client or self.client).post('/api/admin/login', json={'password': PASSWORD})
        self.assertEqual(response.status, 200)

    async def player_row(self, player_id, client=None):
        response = await (client or self.client).get('/api/admin/players')
        data = await response.json()
        return next(row for row in data['players'] if row['id'] == player_id)


class ConfirmPriceTests(SiteTestCase):
    async def test_new_add_shortlist_portraits_and_name_formatting(self):
        names=['Donte Divincenzo','Vin Baker','Lionel Hollins','Fast Eddie Johnson',
               'Patrick Beverley','Otis Thorpe','Roy Tarpley','M.L. Carr','T.R. Dunn',
               'Tom Gugliotta','Sarunas Marciulionis','Aaron Nesmith','Jack Marin','Eric Gordon',
               'Robert Reid','Antawn Jamison','David Wesley','Vernon Maxwell','Ty Jerome',
               'Dennis Scott','Cason Wallace','Tim Thomas','Al Harrington','Chris Kaman',
               'Antonio Davis','Al Jefferson','Jamaal Magloire','Rudy Tomjanovich','B.J. Armstrong','Alperen Sengun']
        self.store.replace_review_candidates('add',names)
        self.store.set_setting('ballot_mode','add')
        await self.start_voter()
        card=await self.next_card()
        for player in card['players']:
            self.assertIsNotNone(player['photo'],player['name'])
            response=await self.client.get(player['photo']['url'])
            self.assertEqual(response.status,200,player['name'])
            self.assertGreater(len(await response.read()),5000)
        photos=server.load_photos()
        self.assertEqual(server.photo_for(photos,'M. L. Carr'),photos['M.L. Carr'])
        self.assertEqual(server.photo_for(photos,'Donte Divincenzo'),photos['Donte DiVincenzo'])
        self.assertIsNone(server.photo_for(photos,'Some Other Player'))
        self.assertIsNone(server.photo_for({'A-B':{'url':'/a'},'AB':{'url':'/b'}},'A B'))

    async def test_historic_confirmation_portraits_are_mapped_and_served(self):
        names=['Jamal Mashburn','Fred Brown','Lou Hudson','Clifford Robinson']
        await self.configure([{'name':name,'prices':[2,3,4]} for name in names])
        await self.start_voter()
        card=await self.next_card()
        self.assertEqual([p['name'] for p in card['players']],names)
        for player in card['players']:
            self.assertIsNotNone(player['photo'],player['name'])
            self.assertTrue(player['photo']['url'].startswith('/static/review-photos/'))
            response=await self.client.get(player['photo']['url'])
            self.assertEqual(response.status,200,player['name'])
            self.assertTrue(response.headers['Content-Type'].startswith('image/'))
            self.assertGreater(len(await response.read()),1000)

    async def test_two_price_drafts_preserve_blank_third_and_sort_completed_prices(self):
        await self.login_admin()
        response=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Kawhi Leonard','prices':[34,33]}]})
        self.assertEqual(response.status,200)
        self.assertEqual(self.store.confirm_drafts()[0]['prices'],[33,34])
        self.assertEqual(self.store.review_candidates('confirm'),[])
        response=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Kawhi Leonard','prices':[34,32,33]}]})
        self.assertEqual(response.status,200)
        self.assertEqual(self.store.review_candidates('confirm')[0]['prices'],[32,33,34])
        self.assertEqual(self.store.confirm_drafts(),[])

    async def test_unpriced_players_save_as_drafts_and_only_complete_players_reach_voters(self):
        await self.login_admin()
        response=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Kevin Garnett','prices':[]},{'name':'Larry Bird','prices':[]}]})
        self.assertEqual(response.status,200)
        self.assertEqual(self.store.review_candidates('confirm'),[])
        self.assertEqual(len(self.store.confirm_drafts()),2)
        data=await(await self.client.get('/api/admin/reviews')).json()
        self.assertEqual(len(data['confirm_drafts']),2)
        self.assertEqual((await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'confirm'})).status,409)
        await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Kevin Garnett','prices':[35,38,40]},{'name':'Larry Bird','prices':[]}]})
        self.assertEqual((await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'confirm'})).status,200)
        await self.start_voter()
        card=await self.next_card()
        self.assertEqual([p['name'] for p in card['players']],['Kevin Garnett'])
        self.assertEqual(card['players'][0]['prices'],[35,38,40])
        response=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Kevin Garnett','prices':[]}]})
        self.assertEqual(response.status,409)

    async def test_confirm_voter_delete_restore_updates_totals(self):
        await self.configure();await self.start_voter()
        first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'price':44})
        uid=self.store.mode_voters('confirm')[0]['id']
        self.assertEqual((await self.client.delete(f'/api/admin/reviews/confirm/voters/{uid}',json={'reason':'Test voter'})).status,200)
        self.assertEqual(server.confirm_dashboard(self.store)['total_votes'],0)
        self.assertEqual(server.confirm_dashboard(self.store)['total_voters'],0)
        self.assertEqual((await self.client.post(f'/api/admin/reviews/confirm/voters/{uid}/restore',json={})).status,200)
        self.assertEqual(server.confirm_dashboard(self.store)['players'][0]['leaders'],[44])

    async def configure(self, players=None):
        await self.login_admin()
        response=await self.client.put('/api/admin/confirm/players',json={'players':players if players is not None else [{'name':'Michael Jordan','prices':[40,44,48]},{'name':'Toumani Camara','prices':[0,2,4]}]})
        self.assertEqual(response.status,200,await response.text())
        response=await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'confirm'})
        self.assertEqual(response.status,200,await response.text())

    async def test_three_prices_vote_edit_ties_and_separate_participation(self):
        await self.start_voter()
        await self.vote_next()
        await self.configure()
        self.assertEqual((await self.client.get('/api/card')).status,401)
        await self.start_voter()
        card=await self.next_card()
        self.assertEqual((card['mode'],card['total']),('confirm',2))
        self.assertEqual(card['players'][0]['prices'],[40,44,48])
        first=card['players'][0]['id'];zero=card['players'][1]['id']
        for price in [41,True,'44',None]:
            self.assertEqual((await self.client.put(f'/api/review/votes/{first}',json={'price':price})).status,400)
        response=await self.client.put(f'/api/review/votes/{zero}',json={'price':0})
        self.assertEqual(response.status,200)
        self.assertEqual((await response.json())['answered'],1)
        await self.client.put(f'/api/review/votes/{first}',json={'price':44})
        other=await self.new_client();await self.start_voter(other,'Second Price Voter')
        await other.put(f'/api/review/votes/{first}',json={'price':48})
        data=await(await self.client.get('/api/admin/players')).json();d=data['review_dashboard']
        self.assertEqual((d['total_voters'],d['total_votes']),(2,3))
        self.assertEqual(d['players'][0]['leaders'],[44,48])
        await self.client.put(f'/api/review/votes/{first}',json={'price':48})
        d=(await(await self.client.get('/api/admin/players')).json())['review_dashboard']
        self.assertEqual(d['players'][0]['counts'],[0,0,2])
        self.assertEqual(d['players'][0]['leaders'],[48])
        self.assertEqual(len(self.store.mode_voters('pricing')),1)
        self.assertEqual(len(self.store.all_votes()),1)
        uid=self.store.mode_voters('confirm')[0]['id']
        detail=await(await self.client.get(f'/api/admin/voters/{uid}')).json()
        self.assertEqual([v['choice'] for v in detail['decisions']],[48,0])

    async def test_configuration_validation_and_options_locked_after_votes(self):
        self.assertEqual((await self.client.put('/api/admin/confirm/players',json={'players':[]})).status,401)
        await self.login_admin()
        self.assertEqual((await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'confirm'})).status,409)
        for prices in [[1,2,3,4],[1,1,2],[False,1,2],[-1,1,2],[1,2,101],['1',2,3],[1,2,2.5]]:
            r=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Test','prices':prices}]})
            self.assertEqual(r.status,400,prices)
        await self.configure()
        await self.start_voter()
        first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'price':44})
        response=await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Michael Jordan','prices':[40,45,48]}]})
        self.assertEqual(response.status,409)
        self.assertEqual(self.store.review_candidates('confirm')[0]['prices'],[40,44,48])
        self.assertEqual((await self.client.put('/api/admin/confirm/players',json={'players':[]})).status,409)

    async def test_archive_restore_exclusion_and_reset_preserve_other_modes(self):
        await self.configure()
        await self.start_voter()
        first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'price':44})
        await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Another Player','prices':[1,2,3]}]})
        self.assertEqual(server.confirm_dashboard(self.store)['total_votes'],0)
        await self.client.put('/api/admin/confirm/players',json={'players':[{'name':'Michael Jordan','prices':[40,44,48]}]})
        self.assertEqual(server.confirm_dashboard(self.store)['total_votes'],1)
        uid=self.store.mode_voters('confirm')[0]['id'];self.store.delete_voter(uid,'test exclusion')
        self.assertEqual(server.confirm_dashboard(self.store)['total_votes'],0)
        self.store.clear_voting_data()
        self.assertEqual(len(self.store.confirm_votes()),0)


class ReviewModeTests(SiteTestCase):
    async def test_deleted_review_name_can_restart_without_restoring_old_answers(self):
        await self.start_voter(username='Test');await self.vote_next();await self.login_admin()
        await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'add'})
        await self.start_voter(username='Test')
        old_id=self.store.mode_voters('add')[0]['id'];first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'choice':'yes'})
        await self.client.delete(f'/api/admin/reviews/add/voters/{old_id}',json={'reason':'Delete test entry'})
        me=await(await self.client.get('/api/me')).json()
        self.assertIsNone(me['voter']);self.assertTrue(me['session_deleted'])
        await self.start_voter(username='Test')
        new_id=self.store.mode_voters('add')[0]['id'];self.assertNotEqual(old_id,new_id)
        self.assertEqual((await self.next_card())['answered'],0)
        self.assertTrue(self.store.review_removed(old_id,'add'))
        self.assertEqual(self.store.review_results('add')[0]['yes'],0)
        self.assertEqual(len(self.store.all_votes()),1)
        outsider=await self.new_client()
        self.assertEqual((await outsider.post('/api/session',json={'username':'test'})).status,409)
        self.assertEqual((await self.client.post(f'/api/admin/reviews/add/voters/{old_id}/restore',json={})).status,409)

    async def test_deleted_name_reuse_from_fresh_browser_and_mode_specific_duplicates(self):
        await self.start_voter(username='Mode Test');await self.login_admin()
        await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'add'})
        fresh=await self.new_client();await self.start_voter(fresh,username='Mode Test')
        uid=self.store.mode_voters('add')[0]['id']
        self.assertEqual((await self.client.post('/api/session',json={'username':'Mode Test'})).status,409)
        await self.client.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':'Fresh browser deletion test'})
        new=await self.new_client();await self.start_voter(new,username='Mode Test')
        self.assertNotEqual(self.store.mode_voters('add')[0]['id'],uid)

    async def test_review_delete_restore_is_scoped_and_preserves_pricing_votes(self):
        await self.start_voter();await self.vote_next();await self.activate()
        first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'choice':'yes'})
        uid=self.store.mode_voters('add')[0]['id']
        outsider=await self.new_client()
        self.assertEqual((await outsider.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':'test'})).status,401)
        self.assertEqual((await self.client.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':''})).status,400)
        response=await self.client.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':'Remove test voter'})
        self.assertEqual(response.status,200,await response.text())
        data=await(await self.client.get('/api/admin/voters')).json()
        self.assertEqual(data['voters'],[])
        self.assertEqual(data['removed_voters'][0]['reason'],'Remove test voter')
        self.assertEqual(self.store.review_results('add')[0]['yes'],0)
        self.assertEqual(server.review_dashboard(self.store,'add')['total_votes'],0)
        self.assertEqual(len(self.store.all_votes()),1)
        self.assertEqual(len(self.store.mode_voters('pricing')),1)
        self.assertEqual((await self.client.get('/api/card')).status,401)
        response=await self.client.post(f'/api/admin/reviews/add/voters/{uid}/restore',json={})
        self.assertEqual(response.status,200)
        self.assertEqual(self.store.review_results('add')[0]['yes'],1)
        self.assertEqual((await self.next_card())['answered'],1)
        await self.client.put('/api/admin/reviews/remove/players',json={'players':['Another Player']})
        await self.activate('remove')
        self.assertEqual((await self.client.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':'stale tab'})).status,409)

    async def test_delete_zero_answer_review_voter_and_reset(self):
        await self.activate()
        uid=self.store.mode_voters('add')[0]['id']
        self.assertEqual((await self.client.delete(f'/api/admin/reviews/add/voters/{uid}',json={'reason':'Empty test session'})).status,200)
        self.assertEqual(len(self.store.mode_voters('add')),0)
        self.assertEqual(len(self.store.removed_review_voters('add')),1)
        self.store.clear_voting_data()
        self.assertEqual(self.store.removed_review_voters('add'),[])

    async def test_admin_participation_and_responses_are_separate_per_mode(self):
        pricing_client = await self.new_client()
        await self.start_voter(pricing_client, 'Pricing Only')
        await self.vote_next(pricing_client)
        await self.login_admin()
        await self.client.put('/api/admin/settings/ballot-mode', json={'mode':'add'})
        add_client = await self.new_client()
        await self.start_voter(add_client, 'Add Only')
        add_card = await self.next_card(add_client)
        await add_client.put(f"/api/review/votes/{add_card['players'][0]['id']}", json={'choice':'yes'})
        add_empty = await self.new_client()
        await self.start_voter(add_empty, 'Add Not Started')
        data = await (await self.client.get('/api/admin/players')).json()
        self.assertEqual((data['review_dashboard']['total_voters'],data['review_dashboard']['total_votes'],data['review_dashboard']['yes']),(2,1,1))
        self.assertEqual(data['overview']['total_voters'], 1)
        voters = (await (await self.client.get('/api/admin/voters')).json())['voters']
        self.assertEqual({v['username'] for v in voters},{'Add Only','Add Not Started'})
        voter = next(v for v in voters if v['username']=='Add Only')
        detail = await (await self.client.get(f"/api/admin/voters/{voter['id']}")).json()
        self.assertEqual(detail['mode'], 'add')
        self.assertEqual(detail['decisions'][0]['choice'], 'yes')
        await self.client.put('/api/admin/reviews/remove/players', json={'players':['Review Remove Player']})
        await self.client.put('/api/admin/settings/ballot-mode', json={'mode':'remove'})
        remove_client = await self.new_client()
        await self.start_voter(remove_client, 'Remove Only')
        remove_card = await self.next_card(remove_client)
        await remove_client.put(f"/api/review/votes/{remove_card['players'][0]['id']}", json={'choice':'no'})
        data = await (await self.client.get('/api/admin/players')).json()
        self.assertEqual((data['review_dashboard']['total_voters'],data['review_dashboard']['total_votes'],data['review_dashboard']['no']),(1,1,1))
        await self.client.put('/api/admin/settings/ballot-mode', json={'mode':'pricing'})
        voters = (await (await self.client.get('/api/admin/voters')).json())['voters']
        self.assertEqual([v['username'] for v in voters], ['Pricing Only'])
        self.assertEqual(len(self.store.all_votes()),1)
        self.assertEqual(len(self.store.mode_review_votes('add')),1)
        self.assertEqual(len(self.store.mode_review_votes('remove')),1)

    async def activate(self, mode='add', confirm=True):
        await self.login_admin()
        response = await self.client.put('/api/admin/settings/ballot-mode', json={'mode': mode})
        self.assertEqual(response.status, 200, await response.text())
        if confirm:
            await self.start_voter()

    async def test_mode_changes_require_name_again_without_duplicate_sessions(self):
        await self.start_voter()
        await self.vote_next()
        await self.activate(confirm=False)
        me = await (await self.client.get('/api/me')).json()
        self.assertTrue(me['needs_name_confirmation'])
        self.assertEqual((await self.client.get('/api/card')).status, 401)
        first = self.store.review_candidates('add')[0]
        self.assertEqual((await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': 'yes'})).status, 401)
        await self.start_voter()
        self.assertFalse((await (await self.client.get('/api/me')).json())['needs_name_confirmation'])
        await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': 'yes'})
        revision = self.store.get_setting('ballot_revision')
        await self.activate('add', confirm=False)
        self.assertEqual(self.store.get_setting('ballot_revision'), revision)
        self.assertEqual((await self.next_card())['answered'], 1)
        await self.activate('pricing', confirm=False)
        self.assertEqual((await self.client.get('/api/card')).status, 401)
        await self.start_voter()
        self.assertEqual((await self.next_card())['answered'], 1)
        self.assertEqual(len(self.store.voters()), 1)

    async def test_seed_and_admin_auth(self):
        self.assertEqual(len(self.store.review_candidates('add')), 26)
        self.assertEqual(len(self.store.review_candidates('remove')), 0)
        self.assertEqual((await self.client.get('/api/admin/reviews')).status, 401)
        self.assertEqual(self.store.ballot_mode(), 'pricing')

    async def test_shortlist_save_reports_duplicates_counts_and_preserves_votes(self):
        await self.start_voter()
        await self.activate()
        first=self.store.review_candidates('add')[0]
        await self.client.put(f"/api/review/votes/{first['id']}",json={'choice':'yes'})
        response=await self.client.put('/api/admin/reviews/add/players',json={
            'players':['1. Toumani Camara','toumani camara','','John Salley','TOUMANI   CAMARA']})
        self.assertEqual(response.status,200)
        data=await response.json()
        self.assertEqual((data['count'],data['submitted_count']),(2,4))
        self.assertEqual(data['duplicates'],[{'name':'Toumani Camara','count':3,'lines':[1,2,5]}])
        self.assertEqual([p['name'] for p in data['players']],['Toumani Camara','John Salley'])
        self.assertEqual(self.store.review_candidates('add')[0]['id'],first['id'])
        self.assertEqual(self.store.review_answers(self.store.voters()[0]['id'])[first['id']],'yes')
        response=await self.client.put('/api/admin/reviews/remove/players',json={'players':['John Salley']})
        data=await response.json()
        self.assertEqual((data['count'],data['submitted_count'],data['duplicates']),(1,1,[]))

    async def test_existing_pricing_session_review_edit_and_switch_back(self):
        await self.start_voter()
        original = await self.vote_next()
        await self.activate()
        card = await self.next_card()
        self.assertEqual(card['total'], 26)
        self.assertTrue(all(p['photo'] and p['photo']['url'].startswith('/static/review-photos/') for p in card['players']))
        player = card['players'][0]
        for choice in ['yes', 'no', 'unsure']:
            response = await self.client.put(f"/api/review/votes/{player['id']}", json={'choice': choice})
            self.assertEqual(response.status, 200, await response.text())
            self.assertEqual((await response.json())['answered'], 1)
        row = self.store.review_results('add')[0]
        self.assertEqual((row['yes'], row['no'], row['unsure']), (0, 0, 1))
        await self.activate('pricing')
        self.assertEqual((await self.next_card())['answered'], 1)
        self.assertEqual(len(self.store.all_votes()), 1)

    async def test_shortlist_replace_preserves_answers_and_seed_does_not_reset(self):
        await self.start_voter()
        await self.activate()
        first = self.store.review_candidates('add')[0]
        await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': 'yes'})
        for names in [['New player'], [first['name'], 'New player']]:
            response = await self.client.put('/api/admin/reviews/add/players', json={'players': names})
            self.assertEqual(response.status, 200)
        self.store.seed_reviews(['Should not appear'])
        self.assertEqual(self.store.review_results('add')[0]['yes'], 1)
        self.assertEqual(len(self.store.review_candidates('add')), 2)

    async def test_empty_and_malformed_lists_modes_choices(self):
        await self.start_voter()
        await self.login_admin()
        self.assertEqual((await self.client.put('/api/admin/settings/ballot-mode', json={'mode': 'remove'})).status, 409)
        for mode in [[], {}, 'invalid']:
            self.assertEqual((await self.client.put('/api/admin/settings/ballot-mode', json={'mode': mode})).status, 400)
        await self.activate()
        self.assertEqual((await self.client.put('/api/admin/reviews/add/players', json={'players': []})).status, 409)
        first = self.store.review_candidates('add')[0]
        for choice in [[], {}, 'invalid']:
            self.assertEqual((await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': choice})).status, 400)

    async def test_stale_votes_and_closed_review(self):
        await self.start_voter()
        card = await self.next_card()
        await self.activate()
        self.assertEqual((await self.client.put(f"/api/votes/{card['player']['id']}", json={'answer_type': 'other', 'price': 5})).status, 409)
        first = self.store.review_candidates('add')[0]
        self.store.set_setting('voting_open', '0')
        self.assertEqual((await self.next_card())['mode'], 'add')
        self.assertEqual((await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': 'yes'})).status, 403)
        self.store.set_setting('voting_open', '1')
        await self.activate('pricing')
        self.assertEqual((await self.client.put(f"/api/review/votes/{first['id']}", json={'choice': 'yes'})).status, 409)

    async def test_remove_list_dedup_and_review_exclusion(self):
        await self.start_voter()
        await self.login_admin()
        response = await self.client.put('/api/admin/reviews/remove/players', json={'players': ['1. Player One', 'player one', 'Player Two']})
        self.assertEqual(response.status, 200)
        await self.activate('remove')
        player = (await self.next_card())['players'][0]
        await self.client.put(f"/api/review/votes/{player['id']}", json={'choice': 'yes'})
        voter = self.store.db.execute('SELECT id FROM voters').fetchone()
        self.store.delete_voter(voter['id'], 'test')
        self.assertEqual(self.store.review_results('remove')[0]['yes'], 0)
        self.store.clear_voting_data()
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM review_votes').fetchone()[0], 0)


class VoterFlowTests(SiteTestCase):
    async def test_combined_adp_includes_partial_votes_zero_and_excludes_deleted_answers(self):
        players=self.store.players()
        voters=[self.store.create_voter(f'Combined {i}',[p['id'] for p in players],f'net-{i}',lambda uid:f'combined-session-{uid}') for i in range(3)]
        for vi, pi, kind, price in [(0,0,'other',0),(0,1,'other',10),(0,2,'dont_know',None),
                                    (1,0,'other',0),(1,1,'other',30),(1,2,'dont_know',None),(1,3,'other',0),
                                    (2,0,'dont_know',None),(2,1,'other',100),(0,4,'other',50)]:
            self.store.save_vote(voters[vi]['id'],players[pi]['id'],kind,price)
        removed=next(v for v in self.store.all_votes() if v['player_id']==players[4]['id'])
        self.store.delete_vote(removed['id'],'excluded test price')
        await self.login_admin()
        data=(await(await self.client.get('/api/admin/players')).json())['combined_adp']
        self.assertEqual((data['contributors'],data['price_votes'],data['priced_players']),(3,6,3))
        rows={r['id']:r for r in data['players']}
        top=rows[players[1]['id']]
        self.assertEqual((top['median'],top['average'],top['median_rank'],top['average_rank']),(30,46.67,1,1))
        self.assertEqual(rows[players[0]['id']]['median'],0)
        self.assertIsNotNone(rows[players[3]['id']]['median_rank'])
        self.assertIsNone(rows[players[2]['id']]['median_rank'])
        self.assertIsNone(rows[players[4]['id']]['median_rank'])
        tied=sorted([rows[players[i]['id']] for i in (0,3)],key=lambda r:r['name'].casefold())
        self.assertEqual([r['median_rank'] for r in tied],[2,3])
        batch=self.store.delete_voter(voters[1]['id'],'removed voter')
        updated=(await(await self.client.get('/api/admin/players')).json())['combined_adp']
        self.assertEqual((updated['contributors'],updated['price_votes']),(2,3))
        self.assertEqual(next(r for r in updated['players'] if r['id']==players[1]['id'])['median'],55)
        self.store.restore_batch(batch)
        restored=(await(await self.client.get('/api/admin/players')).json())['combined_adp']
        self.assertEqual(restored,data)

    async def test_admin_report_matches_voters_report_without_changing_identity(self):
        await self.start_voter(username='Commissioner voter')
        other=await self.new_client()
        await self.start_voter(other,'Report target')
        voter=next(v for v in self.store.voters() if v['discord_username']=='Report target')
        for i,player in enumerate(self.store.players()[:24]):
            self.store.save_vote(voter['id'],player['id'],'other',100 if i%2 else 0)
        excluded=next(v for v in self.store.all_votes() if v['voter_id']==voter['id'])
        self.store.delete_vote(excluded['id'],'test exclusion')
        path=f"/api/admin/voters/{voter['id']}/report"
        self.assertEqual((await self.client.get(path)).status,401)
        await self.login_admin()
        response=await self.client.get(path)
        self.assertEqual(response.status,200)
        self.assertNotIn('Set-Cookie',response.headers)
        report=await response.json()
        self.assertEqual(report,await(await other.get('/api/my-votes')).json())
        self.assertEqual(len(report['biggest_increases']),10)
        self.assertEqual(len(report['biggest_decreases']),10)
        self.assertEqual(report['excluded'],1)
        self.assertEqual((await(await self.client.get('/api/me')).json())['voter']['username'],'Commissioner voter')
        self.store.set_setting('voting_open','0')
        self.assertEqual((await self.client.get(path)).status,200)
        self.store.delete_voter(voter['id'],'test removal')
        self.assertEqual((await self.client.get(path)).status,404)

    async def test_my_votes_uses_existing_answers_and_updates_after_edit(self):
        await self.start_voter()
        first = await self.next_card()
        path = f"/api/votes/{first['player']['id']}"
        await self.client.put(path,json={'answer_type':'other','price':0})
        second = await self.next_card()
        await self.client.put(f"/api/votes/{second['player']['id']}",json={'answer_type':'other','price':100})
        third = await self.next_card()
        await self.client.put(f"/api/votes/{third['player']['id']}",json={'answer_type':'dont_know'})
        data = await (await self.client.get('/api/my-votes')).json()
        self.assertEqual((data['total'],data['answered'],data['priced'],data['dont_know']),(313,3,2,1))
        self.assertEqual(data['players'][0]['price'],0)
        self.assertEqual(data['players'][0]['position'],1)
        self.assertEqual(data['biggest_decreases'][0]['player_id'],first['player']['id'])
        self.assertEqual(data['biggest_increases'][0]['player_id'],second['player']['id'])
        self.assertIsNone(data['players'][2]['difference'])
        self.assertFalse(data['players'][3]['answered'])
        await self.client.put(path,json={'answer_type':'other','price':100})
        updated = await (await self.client.get('/api/my-votes')).json()
        self.assertEqual(updated['answered'],3)
        self.assertEqual(updated['players'][0]['price'],100)
        self.assertEqual(updated['biggest_decreases'],[])

    async def test_my_votes_is_private_and_available_read_only_after_closure(self):
        self.assertEqual((await self.client.get('/api/my-votes')).status,401)
        await self.start_voter()
        card = await self.vote_next()
        own = self.store.voters()[0]['id']
        other = await self.new_client()
        await self.start_voter(other,'Different voter')
        foreign = await (await other.get(f'/api/my-votes?voter_id={own}')).json()
        self.assertEqual(foreign['answered'],0)
        self.assertEqual(foreign['username'],'Different voter')
        self.store.set_setting('voting_open','0')
        data = await (await self.client.get('/api/my-votes')).json()
        self.assertFalse(data['voting_open'])
        self.assertEqual(data['answered'],1)
        self.assertEqual((await self.client.put(f"/api/votes/{card['player']['id']}",json={'answer_type':'other','price':0})).status,403)
        self.store.delete_voter(own,'test removal')
        self.assertEqual((await self.client.get('/api/my-votes')).status,401)

    async def test_existing_completed_voter_gets_full_summary_including_exclusions(self):
        await self.start_voter()
        voter = self.store.voters()[0]
        for player in self.store.players():
            self.store.save_vote(voter['id'],player['id'],'other',player['current_price'])
        self.store.delete_vote(self.store.all_votes()[0]['id'],'excluded test answer')
        data = await (await self.client.get('/api/my-votes')).json()
        self.assertEqual((data['answered'],data['priced'],data['excluded']),(313,313,1))
        self.assertEqual(len(data['players']),313)
        self.assertEqual(data['biggest_increases'],[])
        self.assertEqual(data['biggest_decreases'],[])
        self.assertTrue(all(row['difference']==0 for row in data['players']))

    async def test_card_has_options_and_the_stored_current_price(self):
        await self.start_voter()
        card = await self.next_card()
        self.assertEqual(card['position'], 1)
        self.assertEqual(card['total'], 313)
        self.assertEqual(len(card['options']), 5)
        player = self.store.player(card['player']['id'])
        self.assertEqual(card['player']['current_price'], player['current_price'])
        self.assertEqual(card['options'], pricing.options_for(player['current_price']))

    async def test_card_includes_the_players_photo_or_none(self):
        await self.start_voter()
        photos = self.app[server.PHOTOS]
        seen_photo = seen_missing = False
        for position in range(1, 314):
            card = await (await self.client.get(f'/api/card?position={position}')).json()
            self.assertEqual(card['player']['photo'], photos.get(card['player']['name']))
            seen_photo = seen_photo or card['player']['photo'] is not None
            seen_missing = seen_missing or card['player']['photo'] is None
        self.assertTrue(seen_photo)
        self.assertTrue(seen_missing)

    async def test_photo_hosts_are_allowed_by_the_page_policy(self):
        policy = (await self.client.get('/')).headers['Content-Security-Policy']
        self.assertIn('https://cdn.nba.com', policy)
        self.assertIn('https://thumb.wikimedia.org', policy)
        self.assertIn('https://upload.wikimedia.org', policy)

    async def test_username_is_cleaned_and_validated(self):
        response = await self.client.post('/api/session', json={'username': '  @tfm_guy '})
        self.assertEqual((await response.json())['voter']['username'], 'tfm_guy')
        for bad in ('a', 'x' * 33, '', 12, None, 'bad\nname'):
            response = await self.client.post('/api/session', json={'username': bad})
            self.assertEqual(response.status, 400, bad)

    async def test_vote_advances_to_the_next_player(self):
        await self.start_voter()
        first = await self.vote_next()
        second = await self.next_card()
        self.assertNotEqual(first['player']['id'], second['player']['id'])
        self.assertEqual(second['position'], 2)
        self.assertEqual(second['answered'], 1)

    async def test_tampered_prices_are_rejected(self):
        await self.start_voter()
        card = await self.next_card()
        path = f"/api/votes/{card['player']['id']}"
        off_list = max(card['options']) + 1
        bad_bodies = [
            {'answer_type': 'option', 'price': off_list},
            {'answer_type': 'option', 'price': float(card['options'][0])},
            {'answer_type': 'option', 'price': str(card['options'][0])},
            {'answer_type': 'other', 'price': -1},
            {'answer_type': 'other', 'price': 101},
            {'answer_type': 'other', 'price': 12.5},
            {'answer_type': 'other', 'price': True},
            {'answer_type': 'admin', 'price': 5},
        ]
        for body in bad_bodies:
            response = await self.client.put(path, json=body)
            self.assertEqual(response.status, 400, body)
        self.assertEqual((await self.next_card())['answered'], 0)

    async def test_other_and_dont_know_are_saved(self):
        await self.start_voter()
        card = await self.next_card()
        await self.client.put(f"/api/votes/{card['player']['id']}", json={'answer_type': 'other', 'price': 77})
        back = await (await self.client.get('/api/card?position=1')).json()
        self.assertEqual(back['answer'], {'answer_type': 'other', 'price': 77})

        card = await self.next_card()
        # Any price sent with Don't know him is ignored.
        await self.client.put(f"/api/votes/{card['player']['id']}", json={'answer_type': 'dont_know', 'price': 9})
        back = await (await self.client.get('/api/card?position=2')).json()
        self.assertEqual(back['answer'], {'answer_type': 'dont_know', 'price': None})

    async def test_zero_price_is_saved_counted_and_exported_as_a_price(self):
        await self.start_voter()
        card = await self.next_card()
        response = await self.client.put(f"/api/votes/{card['player']['id']}", json={'answer_type':'other','price':0})
        self.assertEqual(response.status,200)
        back = await (await self.client.get('/api/card?position=1')).json()
        self.assertEqual(back['answer'],{'answer_type':'other','price':0})
        await self.login_admin()
        row = await self.player_row(card['player']['id'])
        self.assertEqual((row['votes'],row['median'],row['average'],row['low']), (1,0,0,0))
        self.assertEqual(row['dont_know'],0)
        detail = await (await self.client.get(f"/api/admin/players/{card['player']['id']}")).json()
        self.assertIn({'price':0,'count':1},detail['histogram'])
        exported = server.export_vote_rows(self.store)
        self.assertEqual(exported[0]['price'],0)

    async def test_changing_an_answer_keeps_one_row(self):
        await self.start_voter()
        card = await self.vote_next(index=0)
        await self.client.put(
            f"/api/votes/{card['player']['id']}",
            json={'answer_type': 'option', 'price': card['options'][4]},
        )
        votes = self.store.all_votes()
        self.assertEqual(len(votes), 1)
        self.assertEqual(votes[0]['price'], card['options'][4])

    async def test_partial_voters_count_in_results(self):
        await self.start_voter()
        card = await self.vote_next()
        await self.login_admin()
        row = await self.player_row(card['player']['id'])
        self.assertEqual(row['votes'], 1)
        data = await (await self.client.get('/api/admin/players')).json()
        self.assertEqual(data['overview']['finished_voters'], 0)
        self.assertEqual(data['overview']['total_voters'], 1)

    async def test_finishing_every_player_reports_done(self):
        await self.start_voter()
        voter = self.store.voters()[0]
        for player_id in json.loads(voter['player_order']):
            self.store.save_vote(voter['id'], player_id, 'dont_know', None)
        card = await self.next_card()
        self.assertTrue(card['done'])
        self.assertEqual(card['answered'], 313)
        # Back still works after finishing.
        response = await self.client.get('/api/card?position=313')
        self.assertFalse((await response.json())['done'])

    async def test_saved_order_stays_the_same_across_requests(self):
        await self.start_voter()
        first = await (await self.client.get('/api/card?position=7')).json()
        again = await (await self.client.get('/api/card?position=7')).json()
        self.assertEqual(first['player'], again['player'])

    async def test_voting_requires_a_session(self):
        response = await self.client.get('/api/card')
        self.assertEqual(response.status, 401)
        response = await self.client.put('/api/votes/1', json={'answer_type': 'dont_know'})
        self.assertEqual(response.status, 401)

    async def test_closed_voting_blocks_new_voters_and_votes(self):
        await self.start_voter()
        card = await self.next_card()
        self.store.set_setting('voting_open', '0')
        response = await self.client.post('/api/session', json={'username': 'late voter'})
        self.assertEqual(response.status, 403)
        response = await self.client.put(f"/api/votes/{card['player']['id']}", json={'answer_type': 'dont_know'})
        self.assertEqual(response.status, 403)

    async def test_writes_must_be_json(self):
        response = await self.client.post('/api/session', data={'username': 'form post'})
        self.assertEqual(response.status, 415)

    async def test_new_voter_limit_per_ip(self):
        for i in range(10):
            await self.start_voter(username=f'voter {i}')
        response = await self.client.post('/api/session', json={'username': 'voter eleven'})
        self.assertEqual(response.status, 429)

    async def test_vote_rate_limit(self):
        await self.start_voter()
        card = await self.next_card()
        path = f"/api/votes/{card['player']['id']}"
        for _ in range(60):
            response = await self.client.put(path, json={'answer_type': 'dont_know'})
            self.assertEqual(response.status, 200)
        response = await self.client.put(path, json={'answer_type': 'dont_know'})
        self.assertEqual(response.status, 429)

    async def test_session_cookie_flags(self):
        settings = Settings(session_secret=SECRET, ip_hash_salt='s', db_path=':memory:', cookie_secure=True)
        app = server.create_app(settings, store=Store(':memory:'))
        app[server.STORE].set_setting('voting_open', '1')
        async with TestClient(TestServer(app)) as client:
            response = await client.post('/api/session', json={'username': 'flags'})
            cookie = response.cookies[server.SESSION_COOKIE]
            self.assertTrue(cookie['httponly'])
            self.assertTrue(cookie['secure'])
            self.assertEqual(cookie['samesite'], 'Lax')
            self.assertEqual(int(cookie['max-age']), server.VOTER_COOKIE_SECONDS)

    async def test_security_headers_are_set(self):
        for path in ('/', '/api/me', '/admin'):
            response = await self.client.get(path)
            self.assertIn('Content-Security-Policy', response.headers, path)
            self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer', path)


class ResumeLinkTests(SiteTestCase):
    async def resume_url(self, client=None):
        data = await (await (client or self.client).get('/api/resume-link')).json()
        self.assertTrue(data['link'].startswith('https://vote.example/r/'))
        return data['link'].replace('https://vote.example', '')

    async def test_link_is_available_before_any_vote_or_email(self):
        await self.start_voter()
        self.assertTrue(await self.resume_url())
        self.assertEqual(self.email.sent, [])

    async def test_link_resumes_the_same_voter_on_another_device(self):
        await self.start_voter()
        await self.vote_next()
        path = await self.resume_url()

        other = await self.new_client()
        response = await other.get(path, allow_redirects=False)
        self.assertEqual(response.status, 302)
        self.assertEqual(response.headers['Location'], '/')
        card = await self.next_card(other)
        self.assertEqual(card['answered'], 1)
        self.assertEqual(card['position'], 2)
        self.assertEqual(len(self.store.voters()), 1)
        # The first device stays signed in, and the link can be reused.
        self.assertEqual((await self.next_card())['answered'], 1)
        self.assertEqual((await other.get(path, allow_redirects=False)).status, 302)

    async def test_invalid_links_are_refused(self):
        await self.start_voter()
        good = await self.resume_url()
        voter_id = self.store.voters()[0]['id']
        bad_paths = ['/r/garbage', f'/r/{voter_id}.wrong', f'/r/{voter_id + 1}.{good.split(".", 1)[1]}', '/r/999.abc']
        for path in bad_paths:
            client = await self.new_client()
            response = await client.get(path, allow_redirects=False)
            self.assertEqual(response.headers['Location'], '/?link=invalid', path)
            self.assertEqual((await client.get('/api/card')).status, 401, path)

    async def test_odd_links_and_ids_are_refused_without_a_server_error(self):
        for path in ('/r/1.%C3%A9%C3%A9', '/r/%C3%A9', '/r/%ED%A0%80', '/r/' + '9' * 5000):
            response = await self.client.get(path, allow_redirects=False)
            self.assertEqual(response.status, 302, path)
            self.assertEqual(response.headers['Location'], '/?link=invalid', path)

        await self.start_voter()
        for player_id in ('99999999999999999999999999', '-1', 'abc'):
            response = await self.client.put(f'/api/votes/{player_id}', json={'answer_type': 'dont_know'})
            self.assertEqual(response.status, 404, player_id)

        await self.login_admin()
        for path in ('/api/admin/players/99999999999999999999', '/api/admin/voters/99999999999999999999'):
            self.assertEqual((await self.client.get(path)).status, 404, path)

    async def test_odd_admin_cookies_are_refused(self):
        nonce = self.store.admin_nonce()
        for token in ('9' * 5000, '99999999999.é', '.', ''):
            self.assertFalse(security.admin_token_valid(SECRET, PASSWORD, nonce, token), token[:12])

    async def test_resume_token_is_never_stored(self):
        await self.start_voter()
        path = await self.resume_url()
        token = path.rsplit('/', 1)[1]
        voter = self.store.voters()[0]
        self.assertNotIn(token, [str(value) for value in tuple(voter)])

    async def test_closed_voting_stops_votes_through_a_link(self):
        await self.start_voter()
        path = await self.resume_url()
        self.store.set_setting('voting_open', '0')
        other = await self.new_client()
        await other.get(path, allow_redirects=False)
        response = await other.put('/api/votes/1', json={'answer_type': 'dont_know'})
        self.assertEqual(response.status, 403)

    async def test_retyping_an_existing_username_does_not_create_or_expose_a_session(self):
        await self.start_voter(username='same name')
        await self.vote_next()
        other = await self.new_client()
        response = await other.post('/api/session',json={'username':'SAME NAME'})
        self.assertEqual(response.status,409)
        self.assertNotIn('link',await response.json())
        self.assertEqual((await other.get('/api/card')).status,401)
        self.assertEqual(len(self.store.voters()),1)
        self.assertEqual((await self.next_card())['answered'],1)

    async def test_current_session_username_is_idempotent(self):
        await self.start_voter(username='Same name')
        await self.vote_next()
        response=await self.client.post('/api/session',json={'username':'SAME NAME'})
        self.assertEqual(response.status,200)
        self.assertEqual((await response.json())['voter']['answered'],1)
        self.assertEqual(len(self.store.voters()),1)

    async def test_admin_can_recover_an_existing_voter_without_creating_another(self):
        await self.start_voter()
        await self.vote_next()
        voter=self.store.voters()[0]
        path=f"/api/admin/voters/{voter['id']}/resume-link"
        self.assertEqual((await self.client.get(path)).status,401)
        await self.login_admin()
        data=await(await self.client.get(path)).json()
        other=await self.new_client()
        await other.get(data['link'].replace('https://vote.example',''),allow_redirects=False)
        self.assertEqual((await self.next_card(other))['answered'],1)
        self.assertEqual(len(self.store.voters()),1)
        self.store.delete_voter(voter['id'],'test')
        self.assertEqual((await self.client.get(path)).status,404)


class EmailTests(SiteTestCase):
    async def test_email_sends_the_link_and_keeps_no_address(self):
        await self.start_voter()
        await self.vote_next()
        response = await self.client.post('/api/continue-later', json={'email': 'fan@example.com'})
        data = await response.json()
        self.assertTrue(data['sent'])
        self.assertEqual(self.email.sent[0]['recipient'], 'fan@example.com')
        self.assertEqual(self.email.sent[0]['answered'], 1)
        self.assertEqual(self.email.sent[0]['link'], data['link'])
        dump = '\n'.join(self.store.db.iterdump())
        self.assertNotIn('fan@example.com', dump)

    async def test_failed_send_still_returns_the_link(self):
        await self.start_voter()
        self.email.error = OSError('smtp down')
        response = await self.client.post('/api/continue-later', json={'email': 'fan@example.com'})
        data = await response.json()
        self.assertEqual(response.status, 200)
        self.assertFalse(data['sent'])
        self.assertIn('/r/', data['link'])

    async def test_bad_addresses_are_rejected(self):
        await self.start_voter()
        for bad in ('', 'nope', 'a b@c.d', 'x@y', None, 5, 'a@b.c\r\nBcc: z@z.z'):
            response = await self.client.post('/api/continue-later', json={'email': bad})
            self.assertEqual(response.status, 400, bad)
        self.assertEqual(self.email.sent, [])

    async def test_three_emails_per_hour(self):
        await self.start_voter()
        for _ in range(3):
            response = await self.client.post('/api/continue-later', json={'email': 'fan@example.com'})
            self.assertEqual(response.status, 200)
        response = await self.client.post('/api/continue-later', json={'email': 'fan@example.com'})
        self.assertEqual(response.status, 429)
        self.assertEqual(len(self.email.sent), 3)


class AdminAuthTests(SiteTestCase):
    async def test_admin_endpoints_require_login(self):
        routes = [
            ('GET', '/api/admin/players'), ('GET', '/api/admin/players/1'), ('GET', '/api/admin/voters'),
            ('GET', '/api/admin/voters/1'), ('GET', '/api/admin/deletion-batches'), ('GET', '/api/admin/export.csv'),
            ('DELETE', '/api/admin/votes/1'), ('DELETE', '/api/admin/voters/1/votes'),
            ('POST', '/api/admin/deletion-batches/1/restore'), ('PUT', '/api/admin/settings/voting-open'),
            ('POST', '/api/admin/export/sheets'), ('POST', '/api/admin/logout'),
        ]
        for method, path in routes:
            kwargs = {} if method == 'GET' else {'json': {}}
            response = await self.client.request(method, path, **kwargs)
            self.assertEqual(response.status, 401, path)

    async def test_voter_session_is_not_admin(self):
        await self.start_voter()
        self.assertEqual((await self.client.get('/api/admin/players')).status, 401)

    async def test_lockout_after_five_failures(self):
        for _ in range(5):
            response = await self.client.post('/api/admin/login', json={'password': 'wrong'})
            self.assertEqual(response.status, 401)
        response = await self.client.post('/api/admin/login', json={'password': PASSWORD})
        self.assertEqual(response.status, 429)

    async def test_logout_ends_the_session_even_with_a_copied_cookie(self):
        await self.login_admin()
        cookie = next(c for c in self.client.session.cookie_jar if c.key == server.ADMIN_COOKIE).value
        await self.client.post('/api/admin/logout', json={})
        other = await self.new_client()
        response = await other.get('/api/admin/players', cookies={server.ADMIN_COOKIE: cookie})
        self.assertEqual(response.status, 401)

    async def test_forged_and_expired_tokens_fail(self):
        nonce = self.store.admin_nonce()
        self.assertFalse(security.admin_token_valid(SECRET, PASSWORD, nonce, '99999999999.forged'))
        expired = security.admin_token(SECRET, PASSWORD, nonce, 1000)
        self.assertFalse(security.admin_token_valid(SECRET, PASSWORD, nonce, expired, now=2000))
        fresh = security.admin_token(SECRET, PASSWORD, nonce, 3000)
        self.assertTrue(security.admin_token_valid(SECRET, PASSWORD, nonce, fresh, now=2000))

    async def test_no_password_means_no_admin(self):
        settings = Settings(session_secret=SECRET, ip_hash_salt='s', db_path=':memory:', cookie_secure=False)
        app = server.create_app(settings, store=Store(':memory:'))
        async with TestClient(TestServer(app)) as client:
            self.assertEqual((await client.post('/api/admin/login', json={'password': ''})).status, 503)
            self.assertEqual((await client.get('/api/admin/players')).status, 401)


class DeletionTests(SiteTestCase):
    async def remove_session(self, voter_id):
        response = await self.client.delete(f'/api/admin/voters/{voter_id}', json={'reason':'Test session cleanup'})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['batch_id']

    async def test_empty_voter_can_be_removed_restored_and_cannot_vote_while_removed(self):
        voter_id = self.store.voters()[0]['id']
        batch = await self.remove_session(voter_id)
        self.assertEqual(self.store.voters(), [])
        self.assertIsNone(self.store.voter(voter_id))
        self.assertEqual((await self.client.get('/api/card')).status, 401)
        self.assertEqual((await self.client.delete(f'/api/admin/voters/{voter_id}', json={'reason':'again'})).status,409)
        data = await (await self.client.get('/api/admin/players')).json()
        self.assertEqual(data['overview']['total_voters'], 0)
        response = await self.restore(batch)
        self.assertEqual((await response.json())['restored'],0)
        self.assertEqual(len(self.store.voters()),1)
        self.assertEqual((await self.client.get('/api/card')).status,200)

    async def test_session_delete_preserves_earlier_exclusions_and_other_voters(self):
        await self.vote_next()
        first = self.store.all_votes()[0]['id']
        earlier = await self.delete_vote(first)
        await self.vote_next()
        voter_id = self.store.voters()[0]['id']
        other = await self.new_client()
        await self.start_voter(other, 'Another voter')
        await self.vote_next(other)
        batch = await self.remove_session(voter_id)
        self.assertEqual(len(self.store.active_votes()),1)
        self.assertEqual(len(self.store.voters()),1)
        self.assertEqual((await self.restore(earlier)).status,409)
        dashboard = await (await self.client.get('/api/admin/players')).json()
        self.assertEqual(dashboard['overview']['total_votes'],1)
        self.assertAlmostEqual(dashboard['dashboard']['average_completion'],round(100/313,1))
        export = await (await self.client.get('/api/admin/export.csv')).text()
        self.assertNotIn('Hoops Fan',export)
        self.assertIn('Another voter',export)
        await self.restore(batch)
        self.assertEqual(len(self.store.voters()),2)
        self.assertEqual(len(self.store.active_votes()),2)
        self.assertIsNotNone(self.store.db.execute('SELECT deleted_at FROM votes WHERE id=?',(first,)).fetchone()['deleted_at'])

    async def test_session_delete_requires_admin_and_reason(self):
        voter_id = self.store.voters()[0]['id']
        stranger = await self.new_client()
        self.assertEqual((await stranger.delete(f'/api/admin/voters/{voter_id}',json={'reason':'test'})).status,401)
        self.assertEqual((await self.client.delete(f'/api/admin/voters/{voter_id}',json={'reason':''})).status,400)
        self.assertIsNotNone(self.store.voter(voter_id))

    async def setUpAsync(self):
        await super().setUpAsync()
        await self.start_voter()
        await self.login_admin()

    async def vote_ids(self):
        return {row['id']: row for row in self.store.all_votes()}

    async def delete_vote(self, vote_id, reason='troll'):
        response = await self.client.delete(f'/api/admin/votes/{vote_id}', json={'reason': reason})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['batch_id']

    async def delete_voter(self, voter_id, reason='troll account'):
        response = await self.client.delete(f'/api/admin/voters/{voter_id}/votes', json={'reason': reason})
        self.assertEqual(response.status, 200, await response.text())
        return (await response.json())['batch_id']

    async def restore(self, batch_id):
        return await self.client.post(f'/api/admin/deletion-batches/{batch_id}/restore', json={})

    async def test_reason_is_required(self):
        await self.vote_next()
        vote_id = self.store.all_votes()[0]['id']
        for reason in ('', '   ', None, 'x' * 501):
            response = await self.client.delete(f'/api/admin/votes/{vote_id}', json={'reason': reason})
            self.assertEqual(response.status, 400, reason)
        self.assertIsNone(self.store.all_votes()[0]['deleted_at'])

    async def test_deleted_vote_leaves_results_and_restores(self):
        card = await self.vote_next()
        vote_id = self.store.all_votes()[0]['id']
        batch_id = await self.delete_vote(vote_id, 'spam')
        self.assertEqual((await self.player_row(card['player']['id']))['votes'], 0)

        batches = (await (await self.client.get('/api/admin/deletion-batches')).json())['batches']
        self.assertEqual(batches[0]['id'], batch_id)
        self.assertEqual(batches[0]['reason'], 'spam')
        self.assertEqual(batches[0]['scope'], 'single')
        self.assertEqual(batches[0]['vote_count'], 1)

        response = await self.restore(batch_id)
        self.assertEqual((await response.json())['restored'], 1)
        self.assertEqual((await self.player_row(card['player']['id']))['votes'], 1)
        vote = self.store.all_votes()[0]
        self.assertIsNone(vote['deleted_at'])
        self.assertIsNone(vote['deleted_batch_id'])

    async def test_bulk_restore_does_not_revive_an_earlier_single_delete(self):
        first = await self.vote_next()
        second = await self.vote_next()
        third = await self.vote_next()
        votes = {row['player_id']: row['id'] for row in self.store.all_votes()}
        voter_id = self.store.voters()[0]['id']

        single_batch = await self.delete_vote(votes[first['player']['id']], 'earlier individual delete')
        bulk_batch = await self.delete_voter(voter_id)
        self.assertNotEqual(single_batch, bulk_batch)
        self.assertEqual(self.store.active_votes(), [])

        response = await self.restore(bulk_batch)
        self.assertEqual((await response.json())['restored'], 2)
        active = {row['player_id'] for row in self.store.active_votes()}
        self.assertEqual(active, {second['player']['id'], third['player']['id']})
        self.assertEqual((await self.player_row(first['player']['id']))['votes'], 0)

        # The earlier single delete can still be restored by itself.
        await self.restore(single_batch)
        self.assertEqual(len(self.store.active_votes()), 3)

    async def test_editing_an_excluded_answer_keeps_it_out_of_results(self):
        card = await self.vote_next(index=0)
        vote_id = self.store.all_votes()[0]['id']
        batch_id = await self.delete_vote(vote_id)

        response = await self.client.put(
            f"/api/votes/{card['player']['id']}",
            json={'answer_type': 'option', 'price': card['options'][4]},
        )
        self.assertEqual(response.status, 200)
        vote = self.store.all_votes()[0]
        self.assertEqual(vote['price'], card['options'][4])
        self.assertIsNotNone(vote['deleted_at'])
        self.assertEqual(vote['deleted_batch_id'], batch_id)
        self.assertEqual((await self.player_row(card['player']['id']))['votes'], 0)

        # A later restore brings back the edited answer.
        await self.restore(batch_id)
        row = await self.player_row(card['player']['id'])
        self.assertEqual(row['votes'], 1)
        self.assertEqual(row['median'], card['options'][4])

    async def test_a_deleted_vote_still_counts_as_answered(self):
        card = await self.vote_next()
        await self.delete_vote(self.store.all_votes()[0]['id'])
        next_card = await self.next_card()
        self.assertNotEqual(next_card['player']['id'], card['player']['id'])
        self.assertEqual(next_card['answered'], 1)

    async def test_double_delete_and_double_restore_are_refused(self):
        await self.vote_next()
        vote_id = self.store.all_votes()[0]['id']
        batch_id = await self.delete_vote(vote_id)
        response = await self.client.delete(f'/api/admin/votes/{vote_id}', json={'reason': 'again'})
        self.assertEqual(response.status, 409)
        self.assertEqual((await self.restore(batch_id)).status, 200)
        self.assertEqual((await self.restore(batch_id)).status, 409)

    async def test_bulk_delete_with_nothing_left_is_refused(self):
        voter_id = self.store.voters()[0]['id']
        response = await self.client.delete(f'/api/admin/voters/{voter_id}/votes', json={'reason': 'none'})
        self.assertEqual(response.status, 409)

    async def test_deleted_votes_are_left_out_of_exports(self):
        await self.vote_next()
        await self.vote_next()
        await self.delete_vote(self.store.all_votes()[0]['id'])
        response = await self.client.get('/api/admin/export.csv')
        rows = list(csv.reader(io.StringIO(await response.text())))
        self.assertEqual(len(rows), 2)

        response = await self.client.post('/api/admin/export/sheets', json={})
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(len(self.exports[0]['Votes']), 2)


class ExportTests(SiteTestCase):
    async def test_csv_neutralizes_formula_usernames(self):
        await self.start_voter(username='=HYPERLINK("x")')
        await self.vote_next()
        await self.login_admin()
        response = await self.client.get('/api/admin/export.csv')
        rows = list(csv.reader(io.StringIO(await response.text())))
        self.assertEqual(rows[1][0], '\'=HYPERLINK("x")')
        self.assertIn('attachment', response.headers['Content-Disposition'])

    async def test_results_match_a_hand_calculation(self):
        voter_prices = [10, 20, 60]
        player = self.store.players()[0]
        for index, price in enumerate(voter_prices):
            voter = self.store.create_voter(f'voter {index}', [player['id']], f'ip{index}', lambda i: f'hash{i}')
            self.store.save_vote(voter['id'], player['id'], 'other', price)
        voter = self.store.create_voter('unsure', [player['id']], 'ip9', lambda i: f'hash{i}')
        self.store.save_vote(voter['id'], player['id'], 'dont_know', None)

        await self.login_admin()
        row = await self.player_row(player['id'])
        self.assertEqual(row['votes'], 3)
        self.assertEqual(row['dont_know'], 1)
        self.assertEqual(row['median'], 20)
        self.assertEqual(row['average'], 30)
        self.assertEqual(row['low'], 10)
        self.assertEqual(row['high'], 60)
        self.assertEqual(row['gap'], 20 - player['current_price'])

        detail = await (await self.client.get(f"/api/admin/players/{player['id']}")).json()
        counts = {bar['price']: bar['count'] for bar in detail['histogram']}
        self.assertEqual(counts[20], 1)
        self.assertIn(player['current_price'], counts)
        self.assertEqual(len(detail['votes']), 4)


class FlagTests(SiteTestCase):
    def add_voter(self, name, ip='ip'):
        return self.store.create_voter(name, [], ip, lambda i: f'hash{i}')

    def add_vote(self, voter, player, answer_type, price, stamp):
        self.store.db.execute(
            'INSERT INTO votes (voter_id, player_id, answer_type, price, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)',
            (voter['id'], player['id'], answer_type, price, stamp, stamp),
        )
        self.store.db.commit()

    async def flags_for(self, voter_id):
        await self.login_admin()
        data = await (await self.client.get('/api/admin/voters')).json()
        row = next(v for v in data['voters'] if v['id'] == voter_id)
        return {flag['id'] for flag in row['flags']}

    def spaced(self, index, seconds):
        total = int(index * seconds)
        return f'2026-11-05T{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}.000Z'

    async def test_same_answer_needs_twenty_identical_positions(self):
        voter = self.add_voter('same', 'a')
        for index, player in enumerate(self.store.players()[:20]):
            price = pricing.options_for(player['current_price'])[0]
            self.add_vote(voter, player, 'option', price, self.spaced(index, 30))
        self.assertIn('same_answer', await self.flags_for(voter['id']))

    async def test_nineteen_identical_answers_are_not_flagged(self):
        voter = self.add_voter('nineteen', 'b')
        for index, player in enumerate(self.store.players()[:19]):
            price = pricing.options_for(player['current_price'])[0]
            self.add_vote(voter, player, 'option', price, self.spaced(index, 30))
        self.assertNotIn('same_answer', await self.flags_for(voter['id']))

    async def test_varied_answers_are_not_flagged(self):
        voter = self.add_voter('varied', 'c')
        for index, player in enumerate(self.store.players()[:20]):
            price = pricing.options_for(player['current_price'])[index % 5]
            self.add_vote(voter, player, 'option', price, self.spaced(index, 30))
        self.assertEqual(await self.flags_for(voter['id']), set())

    async def test_too_fast_averages_under_one_second(self):
        voter = self.add_voter('fast', 'd')
        for index, player in enumerate(self.store.players()[:20]):
            price = pricing.options_for(player['current_price'])[index % 5]
            self.add_vote(voter, player, 'option', price, self.spaced(index, 0.5))
        self.assertIn('too_fast', await self.flags_for(voter['id']))

    async def test_extreme_prices_over_a_quarter_of_votes(self):
        voter = self.add_voter('extreme', 'e')
        players = self.store.players()[:4]
        self.add_vote(voter, players[0], 'other', 1, self.spaced(0, 30))
        self.add_vote(voter, players[1], 'other', 1, self.spaced(1, 30))
        self.add_vote(voter, players[2], 'option', players[2]['current_price'], self.spaced(2, 30))
        self.add_vote(voter, players[3], 'option', players[3]['current_price'], self.spaced(3, 30))
        self.assertIn('extreme_prices', await self.flags_for(voter['id']))

    async def test_exactly_a_quarter_extreme_is_not_flagged(self):
        voter = self.add_voter('quarter', 'h')
        players = self.store.players()[:4]
        self.add_vote(voter, players[0], 'other', 1, self.spaced(0, 30))
        for index, player in enumerate(players[1:], start=1):
            self.add_vote(voter, player, 'option', player['current_price'], self.spaced(index, 30))
        self.assertNotIn('extreme_prices', await self.flags_for(voter['id']))

    async def test_no_player_option_alone_counts_as_extreme(self):
        for player in self.store.players():
            for price in pricing.options_for(player['current_price']):
                self.assertLess(price, player['current_price'] * 3, player['name'])
                self.assertGreaterEqual(price * 3, player['current_price'], player['name'])

    async def test_repeat_username_ignores_capitals(self):
        first = self.add_voter('SameName', 'f')
        self.add_voter('samename', 'g')
        self.assertIn('repeat_username', await self.flags_for(first['id']))

    async def test_same_device_needs_different_usernames(self):
        first = self.add_voter('one', 'shared')
        self.add_voter('two', 'shared')
        self.assertIn('same_device', await self.flags_for(first['id']))


class AutomaticSheetsTests(SiteTestCase):
    async def test_mode_sheet_buttons_require_admin_and_return_the_mode_link(self):
        from unittest.mock import patch
        self.assertEqual((await self.client.post('/api/admin/reviews/add/sheet-sync',json={})).status,401)
        await self.login_admin()
        self.assertEqual((await self.client.post('/api/admin/reviews/add/sheet-sync',json={})).status,503)
        with patch('server.sheets_export.configured',return_value=True):
            response=await self.client.post('/api/admin/reviews/add/sheet-sync',json={})
            self.assertEqual(response.status,200)
            self.assertEqual((await response.json())['url'],'https://sheets.example/add')
        response=await self.client.put('/api/admin/settings/review-sheets-sync',json={'enabled':False})
        self.assertEqual(response.status,200)
        self.assertFalse(server.review_sync_status(self.app,'add')['enabled'])
        self.assertTrue(server.sheets_sync_status(self.app)['enabled'])

    async def test_review_sync_updates_only_changed_mode_and_acknowledges_edits(self):
        await server.sync_review_sheets(self.app)
        self.assertEqual(len(self.review_exports),1)
        self.assertEqual(set(self.review_exports[0]),{'Players to Add','Players to Remove','Players to confirm Price'})
        await server.sync_review_sheets(self.app)
        self.assertEqual(len(self.review_exports),1)
        await self.login_admin()
        await self.client.put('/api/admin/settings/ballot-mode',json={'mode':'add'})
        await self.start_voter()
        first=(await self.next_card())['players'][0]['id']
        await self.client.put(f'/api/review/votes/{first}',json={'choice':'yes'})
        await server.sync_review_sheets(self.app)
        self.assertEqual(set(self.review_exports[-1]),{'Players to Add'})
        self.assertEqual(self.review_exports[-1]['Players to Add']['values'][5][6:],['Yes'])
        await self.client.put(f'/api/review/votes/{first}',json={'choice':'no'})
        await server.sync_review_sheets(self.app)
        self.assertEqual(self.review_exports[-1]['Players to Add']['values'][5][6:],['No'])
        uid=self.store.mode_voters('add')[0]['id'];self.store.remove_review_voter(uid,'add','removed')
        await server.sync_review_sheets(self.app)
        self.assertEqual(self.review_exports[-1]['Players to Add']['expected_responses'],0)
        self.assertEqual(server.review_sync_status(self.app,'add')['url'],'https://sheets.example/add')
        self.assertEqual(len(self.exports),0)

    async def test_failed_review_export_retries_without_acknowledging_snapshot(self):
        from unittest.mock import Mock
        self.app[server.REVIEW_SHEETS_EXPORTER]=Mock(side_effect=RuntimeError('Unavailable'))
        with self.assertRaises(RuntimeError):await server.sync_review_sheets(self.app)
        self.assertIsNone(self.store.get_setting('review_sheets_add_snapshot'))
        self.assertTrue(server.review_sync_status(self.app,'add')['error'])
        self.app[server.REVIEW_SHEETS_EXPORTER]=self.fake_review_export
        await server.sync_review_sheets(self.app)
        self.assertFalse(server.review_sync_status(self.app,'add')['error'])

    async def test_background_worker_exports_new_input_and_respects_pause(self):
        import asyncio
        from unittest.mock import patch
        await self.start_voter()
        await self.vote_next()
        async def wait_for_exports(count):
            for _ in range(100):
                if len(self.exports) >= count:
                    return
                await asyncio.sleep(.01)
            self.fail('Automatic export did not run')
        with patch('server.sheets_export.configured', return_value=True), patch('server.SHEETS_SYNC_INTERVAL', .01):
            self.app[server.SHEETS_SYNC_EVENT].set()
            await wait_for_exports(1)
            vote = self.store.all_votes()[0]
            response = await self.client.put(f"/api/votes/{vote['player_id']}", json={'answer_type': 'other', 'price': 0})
            self.assertEqual(response.status, 200)
            await wait_for_exports(2)
            self.assertEqual(self.exports[-1]['Votes'][1][3], 0)
            self.store.set_setting('sheets_auto_sync', '0')
            self.store.save_vote(vote['voter_id'], vote['player_id'], 'other', 1)
            self.app[server.SHEETS_SYNC_EVENT].set()
            await asyncio.sleep(.05)
            self.assertEqual(len(self.exports), 2)
            self.store.set_setting('sheets_auto_sync', '1')
            self.app[server.SHEETS_SYNC_EVENT].set()
            await wait_for_exports(3)
            self.assertEqual(self.exports[-1]['Votes'][1][3], 1)

    async def test_acknowledged_snapshot_survives_reopening_database(self):
        import asyncio
        await self.start_voter()
        await self.vote_next()
        await server.sync_sheets(self.app)
        self.assertEqual(server.sheets_sync_status(self.app)['url'], 'https://sheets.example/results')
        reopened = Store(self.settings.db_path)
        try:
            app = {server.STORE: reopened, server.SETTINGS: self.settings,
                   server.SHEETS_EXPORTER: self.fake_export, server.EXPORT_LOCK: asyncio.Lock()}
            await server.sync_sheets(app)
            self.assertEqual(len(self.exports), 1)
            self.assertEqual(server.sheets_sync_status(app)['url'], 'https://sheets.example/results')
        finally:
            reopened.close()

    async def test_new_votes_edits_deletions_and_restores_sync_without_repeating_unchanged_exports(self):
        await self.start_voter()
        card = await self.vote_next()
        await server.sync_sheets(self.app)
        await server.sync_sheets(self.app)
        self.assertEqual(len(self.exports), 1)
        self.assertEqual(len(self.exports[-1]['Votes']), 2)
        vote = self.store.all_votes()[0]
        self.store.save_vote(vote['voter_id'], vote['player_id'], 'other', 0)
        await server.sync_sheets(self.app)
        self.assertEqual(self.exports[-1]['Votes'][1][3], 0)
        batch = self.store.delete_vote(vote['id'], 'test exclusion')
        await server.sync_sheets(self.app)
        self.assertEqual(len(self.exports[-1]['Votes']), 1)
        self.store.restore_batch(batch)
        await server.sync_sheets(self.app)
        self.assertEqual(len(self.exports[-1]['Votes']), 2)
        self.assertTrue(self.store.get_setting('sheets_last_synced_at'))

    async def test_failed_exports_retry_and_do_not_acknowledge_unsynced_votes(self):
        from unittest.mock import Mock
        await self.start_voter()
        await self.vote_next()
        self.app[server.SHEETS_EXPORTER] = Mock(side_effect=RuntimeError('Unavailable'))
        with self.assertRaises(RuntimeError):
            await server.sync_sheets(self.app)
        self.assertIsNone(self.store.get_setting('sheets_synced_snapshot'))
        self.assertTrue(self.store.get_setting('sheets_sync_error'))
        self.app[server.SHEETS_EXPORTER] = self.fake_export
        await server.sync_sheets(self.app)
        self.assertEqual(self.store.get_setting('sheets_sync_error'), '')
        self.assertEqual(len(self.exports), 1)

    async def test_edit_arriving_during_export_is_not_lost(self):
        import asyncio
        import threading
        await self.start_voter()
        await self.vote_next()
        vote = self.store.all_votes()[0]
        started, release = threading.Event(), threading.Event()
        def slow_export(settings, tabs):
            started.set()
            if not release.wait(5):
                raise RuntimeError('Test export timed out')
            return self.fake_export(settings, tabs)
        self.app[server.SHEETS_EXPORTER] = slow_export
        task = asyncio.create_task(server.sync_sheets(self.app))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            self.store.save_vote(vote['voter_id'], vote['player_id'], 'other', 0)
        finally:
            release.set()
        await task
        self.app[server.SHEETS_EXPORTER] = self.fake_export
        await server.sync_sheets(self.app)
        self.assertEqual(len(self.exports), 2)
        self.assertEqual(self.exports[-1]['Votes'][1][3], 0)

    async def test_sync_setting_is_admin_only_and_persistent(self):
        from unittest.mock import patch
        response = await self.client.put('/api/admin/settings/sheets-sync', json={'enabled': False})
        self.assertEqual(response.status, 401)
        await self.login_admin()
        response = await self.client.put('/api/admin/settings/sheets-sync', json={'enabled': False})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.store.get_setting('sheets_auto_sync'), '0')
        with patch('server.sheets_export.configured', return_value=True):
            response = await self.client.put('/api/admin/settings/sheets-sync', json={'enabled': True})
            self.assertEqual(response.status, 200)
            self.assertEqual(self.store.get_setting('sheets_auto_sync'), '1')


class SheetsTabTests(unittest.TestCase):
    def test_combined_sync_clears_only_voting_rows_preserving_appended_players(self):
        import sheets_export
        tabs = {name: [['Header'], ['Voting player']] for name in sheets_export.TAB_NAMES}
        existing = [{'properties': {'sheetId': 42, 'title': 'Combined ADP',
                                     'gridProperties': {'rowCount': 1000, 'columnCount': 13}}}]
        requests = sheets_export.refresh_tabs_requests(existing, tabs)
        clear = next(r['updateCells'] for r in requests if 'updateCells' in r)
        self.assertEqual(clear['range']['sheetId'], 42)
        self.assertEqual(clear['range']['endRowIndex'], 2)
        self.assertEqual(clear['fields'], 'userEnteredValue')

    def test_existing_tab_formatting_is_not_reset_during_sync(self):
        import sheets_export
        tabs = {name: [['Header'], ['Data']] for name in sheets_export.TAB_NAMES}
        ids = {name: i for i, name in enumerate(sheets_export.TAB_NAMES)}
        requests = sheets_export.format_requests(ids, tabs, initialize_names=set())
        self.assertFalse(any('repeatCell' in r or 'autoResizeDimensions' in r or 'updateSheetProperties' in r for r in requests))
        requests = sheets_export.format_requests(ids, tabs, initialize_names={'Combined ADP'})
        font = [r['repeatCell'] for r in requests if 'repeatCell' in r]
        self.assertEqual(len(font), 1)
        self.assertEqual(font[0]['range']['sheetId'], ids['Combined ADP'])

    def test_median_difference_colours_preserve_bold_and_unrelated_rules(self):
        import sheets_export
        sheet = {'properties': {'sheetId': 42}, 'conditionalFormats': [
            {'booleanRule': {'condition': {'values': [{'userEnteredValue': '=A1>0'}]}}}]}
        first = sheets_export.difference_color_requests(sheet, 5)
        self.assertEqual(len(first), 2)
        for request in first:
            rule = request['addConditionalFormatRule']['rule']
            self.assertEqual(set(rule['booleanRule']['format']['textFormat']), {'foregroundColor'})
            self.assertEqual(rule['ranges'][0]['startRowIndex'], 1)
            self.assertNotIn('endRowIndex', rule['ranges'][0])
            self.assertEqual(rule['ranges'][0]['startColumnIndex'], 5)
        self.assertIn('$F2<0', first[0]['addConditionalFormatRule']['rule']['booleanRule']['condition']['values'][0]['userEnteredValue'])
        self.assertIn('$F2>0', first[1]['addConditionalFormatRule']['rule']['booleanRule']['condition']['values'][0]['userEnteredValue'])
        sheet['conditionalFormats'] += [r['addConditionalFormatRule']['rule'] for r in first]
        second = sheets_export.difference_color_requests(sheet, 5)
        self.assertEqual([r['deleteConditionalFormatRule']['index'] for r in second if 'deleteConditionalFormatRule' in r], [2, 1])

    def test_admin_script_controls_exist_and_login_is_visible_before_startup(self):
        import re
        from pathlib import Path
        static = Path(ROOT) / 'static'
        html = (static / 'admin.html').read_text(encoding='utf-8')
        script = (static / 'admin.js').read_text(encoding='utf-8')
        ids = set(re.findall(r'id="([^"]+)"', html))
        references = set(re.findall(r'''\$\(['"]([^'"]+)['"]\)''', script))
        self.assertEqual(references - ids, set())
        login = re.search(r'<section id="login"[^>]*>', html).group()
        self.assertNotIn('hidden', login)

    def test_combined_export_matches_community_ranking_and_keeps_zero_and_unvoted_distinct(self):
        import sheets_export
        defaults = dict(current_price=5, votes=1, dont_know=0, low=0, high=10)
        players = [dict(defaults, id=1, name='Zero', median=0, average=0, gap=-5),
                   dict(defaults, id=2, name='Top', median=10, average=9, gap=5),
                   dict(defaults, id=3, name='No votes', votes=0, median=None, average=None, gap=None)]
        tabs = sheets_export.build_tabs(players, {'overpriced': [], 'underpriced': []}, [], [], 'now')
        combined = tabs['Combined ADP']
        self.assertEqual([r[1] for r in combined[1:]], ['Top', 'Zero', 'No votes'])
        self.assertEqual(combined[1][0], 1)
        self.assertEqual(combined[2][2:4], [0, 0])
        self.assertEqual(combined[3][0], '')
        self.assertEqual(combined[3][2:4], ['', ''])
        self.assertEqual(combined[3][8], 'No price votes')

    def test_refresh_preserves_tab_ids_notes_and_removes_stale_values(self):
        import sheets_export
        tabs = {name: [['Header'], ['New value']] for name in sheets_export.TAB_NAMES}
        existing = [{'properties': {'sheetId': 8, 'title': 'Votes', 'gridProperties': {'rowCount': 100}},
                     'charts': [{'chartId': 55, 'spec': {'title': 'My chart'}}]},
                    {'properties': {'sheetId': 9, 'title': 'My notes'}}]
        requests = sheets_export.refresh_tabs_requests(existing, tabs)
        self.assertFalse(any('deleteSheet' in r for r in requests))
        self.assertEqual(sum('addSheet' in r for r in requests), len(sheets_export.TAB_NAMES) - 1)
        clear = next(r['updateCells'] for r in requests if 'updateCells' in r)
        self.assertEqual(clear['range']['sheetId'], 8)
        self.assertEqual(clear['fields'], 'userEnteredValue')
        self.assertFalse(any('deleteEmbeddedObject' in r for r in requests))
    def test_tabs_and_swap_requests(self):
        import sheets_export
        players = [dict(
            id=1, name="Shaquille O'Neal", current_price=38, votes=6, dont_know=1, median=40,
            average=41.5, low=30, high=50, gap=2,
        )]
        gaps = dict(overpriced=[], underpriced=players)
        votes = [dict(username='=EVIL()', player="Shaquille O'Neal", answer_type='dont_know', price=None, time='t')]
        voters = [dict(
            username='=EVIL()', answered=1, votes_in_results=1, dont_know=1, finished=False,
            flags=[dict(id='too_fast', label='Too fast')],
        )]
        tabs = sheets_export.build_tabs(players, gaps, votes, voters, '2026-11-05T00:00:00.000Z')
        self.assertEqual(list(tabs), sheets_export.TAB_NAMES)
        self.assertEqual(tabs['Votes'][1], ['=EVIL()', "Shaquille O'Neal", 'dont_know', '', 't'])
        self.assertEqual(tabs['Voters'][1][-1], 'Too fast')

        existing = [
            {'properties': {'sheetId': 5, 'title': 'Summary'}},
            {'properties': {'sheetId': 6, 'title': 'My own notes'}},
        ]
        requests = sheets_export.replace_tabs_requests(existing, tabs)
        kinds = [next(iter(r)) for r in requests]
        self.assertEqual(kinds[0], 'updateSheetProperties')
        self.assertEqual(kinds.count('addSheet'), len(sheets_export.TAB_NAMES))
        self.assertEqual(requests[-1], {'deleteSheet': {'sheetId': 5}})
        self.assertNotIn({'deleteSheet': {'sheetId': 6}}, requests)

        sheet_ids = {name: i for i, name in enumerate(sheets_export.TAB_NAMES)}
        formats = sheets_export.format_requests(sheet_ids, tabs)
        self.assertEqual(sum('addChart' in r for r in formats), 2)
        self.assertEqual(sum('setDataValidation' in r for r in formats), 1)

    def test_lookup_formula_handles_apostrophes(self):
        import sheets_export
        formula = sheets_export.lookup_formula()
        self.assertIn('"""&B1&"""', formula)


if __name__ == '__main__':
    unittest.main()
