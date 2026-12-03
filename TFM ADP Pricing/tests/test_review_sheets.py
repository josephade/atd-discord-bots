import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
from store import Store
from config import Settings
import review_sheets


class ReviewSheetTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:');self.addCleanup(self.store.close)

    def voter(self,name):
        return self.store.create_voter(name,[],'network',lambda uid:f'token-{uid}')

    def test_separate_mode_matrices_exclude_deleted_answers_and_preserve_zero(self):
        alice=self.voter('Alice');bob=self.voter('Bob');deleted=self.voter('Deleted')
        self.store.replace_review_candidates('add',['Add Player'])
        self.store.replace_review_candidates('remove',['Remove Player'])
        add=self.store.review_candidates('add')[0];remove=self.store.review_candidates('remove')[0]
        self.store.join_mode(alice['id'],'add');self.store.join_mode(bob['id'],'remove')
        self.store.save_review_vote(alice['id'],add['id'],'yes')
        self.store.save_review_vote(deleted['id'],add['id'],'no');self.store.remove_review_voter(deleted['id'],'add','invalid')
        self.store.save_review_vote(bob['id'],remove['id'],'unsure')
        self.store.replace_confirm_candidates([{'name':'Zero Player','prices':[0,2,3]},{'name':'Draft Player','prices':[5,6]}])
        player=self.store.review_candidates('confirm')[0]
        self.store.join_mode(alice['id'],'confirm');self.store.join_mode(bob['id'],'confirm')
        self.store.save_confirm_vote(alice['id'],player['id'],0)
        tabs=review_sheets.build_tabs(self.store)
        self.assertEqual(set(tabs),set(review_sheets.MODE_TABS.values()))
        self.assertNotIn('Player Pricing',tabs)
        add=tabs['Players to Add'];remove=tabs['Players to Remove'];confirm=tabs['Players to confirm Price']
        self.assertEqual(add['values'][4][6:],['Alice'])
        self.assertEqual(add['values'][5][6:],['Yes'])
        self.assertEqual(remove['values'][4][6:],['Bob'])
        self.assertEqual(remove['values'][5][6:],['Not sure'])
        self.assertEqual(confirm['values'][5][11:],[0,''])
        self.assertEqual(confirm['values'][6][9],'Draft')
        self.assertEqual(confirm['expected_responses'],1)
        formula=confirm['formulas'][1]['values'][0][1]
        self.assertIn('COUNTIFS',formula);self.assertIn('"<>"',formula)
        self.assertEqual(add['expected_responses'],1)

    def test_blank_reviews_export_zero_voters_without_a_fake_header(self):
        for tab in review_sheets.build_tabs(self.store).values():
            self.assertEqual(tab['expected_voters'],0)
            self.assertEqual(tab['expected_responses'],0)
            self.assertEqual(len(tab['values']),5)
            self.assertNotIn('No voters yet',tab['values'][4])

    def test_export_preserves_existing_tabs_and_formats_and_clears_old_voter_columns(self):
        voter=self.voter('=UNTRUSTED()')
        self.store.join_mode(voter['id'],'add');self.store.replace_review_candidates('add',['Player'])
        tab=review_sheets.build_tabs(self.store)['Players to Add']
        fake=FakeSpreadsheet()
        settings=Settings(session_secret='s',ip_hash_salt='s',export_spreadsheet_id='destination')
        with patch('review_sheets.client_for',return_value=fake):
            urls=review_sheets.export_to_sheets(settings,{'Players to Add':tab})
        self.assertEqual(urls,{'add':'https://docs.google.com/spreadsheets/d/destination/edit#gid=2'})
        requests=[r for body in fake.batches for r in body['requests']]
        self.assertFalse(any('deleteSheet' in r for r in requests))
        self.assertFalse(any('repeatCell' in r for r in requests))
        clear=next(r['updateCells'] for r in requests if 'updateCells' in r)
        self.assertEqual(clear['fields'],'userEnteredValue')
        self.assertEqual(clear['range']['endColumnIndex'],20)
        self.assertEqual(clear['range']['endRowIndex'],30)
        raw=fake.values[0]
        self.assertEqual(raw['valueInputOption'],'RAW')
        self.assertIn('=UNTRUSTED()',raw['data'][0]['values'][4])
        self.assertEqual(fake.values[1]['valueInputOption'],'USER_ENTERED')
        self.assertTrue(all('=UNTRUSTED()' not in str(entry) for entry in fake.values[1]['data']))
        self.assertEqual(fake.sheets[0]['properties']['title'],'Combined ADP')


class FakeSpreadsheet:
    url='https://docs.google.com/spreadsheets/d/destination/edit'
    def __init__(self):
        self.batches=[];self.values=[]
        self.sheets=[{'properties':{'sheetId':1,'title':'Combined ADP','gridProperties':{'rowCount':1000,'columnCount':26}}},
                     {'properties':{'sheetId':2,'title':'Players to Add','gridProperties':{'rowCount':100,'columnCount':26}},
                      'developerMetadata':[{'metadataId':99,'metadataKey':review_sheets.RANGE_KEY,'metadataValue':json.dumps({'rows':30,'columns':20})}]}]
    def open_by_key(self,key):return self
    def fetch_sheet_metadata(self,params=None):return {'sheets':self.sheets}
    def batch_update(self,body):self.batches.append(body)
    def values_batch_update(self,body):self.values.append(body)
