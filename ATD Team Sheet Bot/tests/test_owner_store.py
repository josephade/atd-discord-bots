import unittest
from copy import deepcopy
import owner_store


class OwnershipScopeTests(unittest.TestCase):
    def test_legacy_owners_retained_but_never_reused_for_an_unknown_draft(self):
        data = owner_store.normalize({'1': 'Memphis Grizzlies'})
        self.assertEqual(data['legacy_unscoped'], {'1': 'Memphis Grizzlies'})
        self.assertEqual(owner_store.for_draft(data, dict(sheet_id='book', tab='ATD 114')), {})

    def test_reused_channel_can_have_distinct_owners_in_each_draft(self):
        data = owner_store.normalize({})
        old = dict(sheet_id='book', tab='ATD 113')
        new = dict(sheet_id='book', tab='ATD 114')
        owner_store.for_draft(data, old)['1'] = 'Memphis Grizzlies'
        owner_store.for_draft(data, new)['2'] = 'Memphis Grizzlies'
        self.assertEqual(owner_store.for_draft(data, new), {'2': 'Memphis Grizzlies'})
        owner_store.for_draft(data, new).clear()
        self.assertEqual(owner_store.for_draft(data, old), {'1': 'Memphis Grizzlies'})
        self.assertEqual(owner_store.normalize(deepcopy(data)), data)

    def test_identical_tab_names_in_different_books_are_separate(self):
        data = owner_store.normalize({})
        owner_store.for_draft(data, dict(sheet_id='a', tab='ATD 114'))['1'] = 'Memphis Grizzlies'
        self.assertEqual(owner_store.for_draft(data, dict(sheet_id='b', tab='ATD 114')), {})
        self.assertEqual(owner_store.for_draft(data, None), {})
