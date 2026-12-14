import hashlib
import json
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.api import account
from app.core.price_time import db_now
from app.services.result_access import current_result
from app.db.models import SavedBuild


class ReleaseHardeningTests(unittest.TestCase):
    def test_completed_result_checks_current_store_offer(self):
        row = SimpleNamespace(source='regard', origin='catalog_import', price_rub=100,
                              observed_at=db_now(), attributes='{}')
        db = Mock()
        db.get.return_value = row
        snapshot = {'offer_id': 1, 'price': 100}
        with patch('app.services.catalog_access.filter_catalog', return_value=[row]):
            self.assertTrue(current_result(db, snapshot))
            row.price_rub = 101
            self.assertFalse(current_result(db, snapshot))
            row.price_rub = 100
            row.observed_at -= timedelta(days=4)
            self.assertFalse(current_result(db, snapshot))

    def test_new_password_format_preserves_legacy_verification(self):
        legacy_salt = 'ab' * 16
        expected = hashlib.scrypt(b'test-password', salt=bytes.fromhex(legacy_salt),
                                  n=2**14, r=8, p=1).hex()
        self.assertEqual(account.password_hash('test-password', legacy_salt), expected)
        salt, digest = account.new_password_hash('test-password').split(':')
        self.assertTrue(salt.startswith('v2$'))
        self.assertEqual(account.password_hash('test-password', salt), digest)

    def test_selected_alternative_is_saved_without_running_solver(self):
        primary = {'status': 'draft', 'total_price': 200, 'parts': []}
        alternative = {'status': 'draft', 'total_price': 150, 'parts': []}
        job = SimpleNamespace(kind='assemble', owner_key='owner-1', status='completed',
                              updated_at=db_now(), payload='{"scenario":"build"}',
                              result=json.dumps({**primary, 'alternatives': [alternative]}))
        db = Mock()
        db.get.return_value = job
        payload = account.SelectedBuild(job_id='a' * 48, alternative=0)
        with patch('app.api.search_jobs.job_owner', side_effect=lambda request, user_id=None: f'owner-{user_id}'):
            with patch('app.api.account.assemble', side_effect=AssertionError('unexpected recomputation')):
                account.save_selection(payload, db, SimpleNamespace(id=1), Mock())
            with self.assertRaises(account.HTTPException) as error:
                account.save_selection(payload, db, SimpleNamespace(id=2), Mock())
            self.assertEqual(error.exception.status_code, 404)
        snapshot = db.add.call_args.args[0]
        self.assertIsInstance(snapshot, SavedBuild)
        self.assertEqual(json.loads(snapshot.data)['result'], alternative)

    def test_saved_list_shares_one_catalog_scan(self):
        blob = json.dumps({'result': {'parts': [{'name': 'Fixture', 'offer_id': 9, 'price': 100}]}})
        rows = [SimpleNamespace(id=n, created_at=db_now(), data=blob) for n in (1, 2, 3)]
        db = Mock()
        db.scalars.return_value = rows
        with patch('app.services.saved_prices.available_offers', return_value=[]) as inventory:
            offer = SimpleNamespace(id=9, origin='catalog_import', observed_at=db_now(), price_rub=100, attributes='{}')
            with patch('app.services.saved_prices.linked_offer', return_value=offer):
                result = account.builds(db, SimpleNamespace(id=1), Mock(headers={}))
        self.assertEqual(len(result), 3)
        inventory.assert_called_once()

    def test_work_upgrade_saves_only_chosen_component(self):
        options = [{'type': 'CPU', 'name': 'Fixture CPU', 'price': 100},
                   {'type': 'GPU', 'name': 'Fixture GPU', 'price': 200}]
        db = Mock()
        db.get.return_value = SimpleNamespace(kind='calculate_work', owner_key='owner', status='completed',
                                             updated_at=db_now(), payload='{}', result=json.dumps({'options': options}))
        payload = account.SelectedBuild(job_id='b' * 48, alternative=1)
        with patch('app.api.search_jobs.job_owner', return_value='owner'):
            account.save_selection(payload, db, SimpleNamespace(id=1), Mock())
        saved = json.loads(db.add.call_args.args[0].data)
        self.assertEqual(saved['config']['scenario'], 'work_upgrade')
        self.assertEqual(saved['result']['parts'], [options[1]])
        self.assertEqual(saved['result']['total_price'], 200)
