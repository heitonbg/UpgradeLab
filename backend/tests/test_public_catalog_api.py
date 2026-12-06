import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

from app.api.catalog_public import router
from app.api.offers import router as offers_router
from app.api.deps import get_db
from app.db.models import Base, CatalogAccess, CatalogProduct, Hardware, Listing, ListingOwner, StoreOffer, User
from app.services.search_projection import rebuild


class PublicCatalogApiTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch('app.core.price_time.utc_now', return_value=datetime(2026, 11, 10, 12, tzinfo=timezone.utc))
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.engine = create_engine('sqlite:///' + str(Path(self.temp.name) / 'catalog.db'))
        Base.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        app = FastAPI()
        app.include_router(router)
        app.include_router(offers_router)

        def database():
            with Session(self.engine) as db:
                yield db

        app.dependency_overrides[get_db] = database
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        rights = {'source': 'regard', 'development': True, 'public_display': True,
                  'commercial': False, 'automatic_download': False,
                  'basis': 'Owner-authorized public display for the demo',
                  'owner_confirmed_by': 'Project owner', 'confirmed_at': '2026-01-01T00:00:00Z'}
        with Session(self.engine) as db:
            db.add(CatalogAccess(source='regard', rights=json.dumps(rights), public_enabled=1, fixture=0))
            for index, (name, category, availability) in enumerate([
                    ('Ryzen 5 5600', 'CPU', 'unknown'), ('RTX 5060', 'GPU', 'out_of_stock'),
                    ('Old product', 'GPU', 'unknown')]):
                payload = {'title': name, 'category': category, 'brand': 'Vendor', 'price': '12000',
                           'source_updated_at': '2026-11-10T00:00:00Z' if index == 0 else '2026-11-08T00:00:00Z', 'availability': availability,
                           'product_url': f'https://www.regard.ru/product/{1000+index}',
                           'missing_from_feed': index == 2, 'preliminary_eligible': index == 0}
                offer = StoreOffer(source='regard', url=payload['product_url'], name=name,
                                   category=category, price_rub=12000, condition='new',
                                   observed_at=datetime(2026, 11, 10 if index == 0 else 8, tzinfo=timezone.utc).replace(tzinfo=None),
                                   origin='catalog_import', attributes='{}') if index < 2 else None
                if offer:
                    db.add(offer)
                    db.flush()
                db.add(CatalogProduct(key=f'product-{index}', source='regard', external_key=str(index),
                                      payload=json.dumps(payload), offer_id=offer.id if offer else None))
            db.commit()

    def test_offers_http_hardware_id_search_respects_public_rights(self):
        with Session(self.engine) as db:
            hw = Hardware(type='CPU', name='AMD Ryzen 5 5600', raw_score=21500, normalized_score=50)
            db.add(hw)
            db.flush()
            gpu_or_cpu = db.get(CatalogProduct, 'product-0')
            db.get(StoreOffer, gpu_or_cpu.offer_id).hardware_id = hw.id
            request = {'query': 'Ryzen 5 5600', 'category': 'CPU', 'hardware_id': hw.id,
                       'catalog_only': True, 'sources': ['regard'], 'limit': 1}
            db.commit()

        response = self.client.post('/api/offers/search', json=request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['diagnostics']['matched'], 1)
        self.assertEqual(len(response.json()['offers']), 1)
        with Session(self.engine) as db:
            db.get(CatalogAccess, 'regard').public_enabled = 0
            db.commit()
        self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'], [])

    def test_projection_http_equivalence_and_invalidation(self):
        from app.services.cities import BY_ID

        city = next(iter(BY_ID))
        with Session(self.engine) as db:
            access = db.get(CatalogAccess, 'regard')
            rights = json.loads(access.rights)
            db.add(CatalogAccess(source='e2e4', rights=json.dumps({**rights, 'source': 'e2e4'}),
                                 public_enabled=True, fixture=False))
            seller = User(email='projection@example.invalid', name='Fixture seller', password_hash='unused')
            listing = Listing(title='GeForce RTX 4060 8GB', price='16000', category='GPU',
                              condition='Б/У', listing_type='sale', publication_status='active',
                              created_at=datetime(2026,11,10,10), updated_at=datetime(2026,11,10,10),
                              description='', contact='fixture')
            db.add_all([seller, listing])
            db.flush()
            listing_id = listing.id
            db.add(ListingOwner(listing_id=listing_id, user_id=seller.id))
            for index, name in enumerate(('RTX-5060 8GB', 'RTX 5060 Ti 16GB', 'RTX 4060 8GB')):
                evidence = {'geography': {'city_id': city, 'location_kind': 'store_stock',
                            'availability': 'in_stock', 'basis': 'Synthetic reviewed stock',
                            'checked_at': '2026-11-10T10:00:00Z'}} if index == 0 else {}
                row = StoreOffer(source='e2e4', name=name, category='GPU', url=f'https://moscow.e2e4online.ru/catalog/item/{index+1}/',
                                 price_rub=30000+index, observed_at=datetime(2026,11,10,10),
                                 origin='catalog_import', condition='new', attributes=json.dumps(evidence))
                db.add(row)
                db.flush()
                db.add(CatalogProduct(key=f'e2e4-{index}', source='e2e4', external_key=str(index),
                                      payload=json.dumps({'eligible': True}), offer_id=row.id))
            db.commit()
        base = {'sources': ['regard', 'e2e4', 'upgradelab'], 'catalog_only': True, 'limit': 1}
        requests = [{**base, 'query': query, 'offset': offset, 'sort': sort, **extra}
                    for query in ('RTX','rtx5060','RTX 5060 Ti','RTX 5060 16GB','Ryzen 5 5600','unused')
                    for offset, sort, extra in ((0,'price',{}),(1,'expensive',{}),(15,'name',{}),
                                                (0,'newest',{'max_price':10000,'facets':{'vram_gb':['8']}}))]
        requests.extend({**base, 'query':'RTX', 'geo_mode':geo, 'city_id':city}
                        for geo in ('local', 'delivery'))
        def responses():
            result = [self.client.post('/api/offers/search', json=request) for request in requests]
            self.assertTrue(all(response.status_code == 200 for response in result))
            return [response.json() for response in result]
        previous = responses()
        self.assertEqual(previous[0]['offers'][0]['source'], 'upgradelab')
        with self.engine.begin() as conn:
            self.assertEqual(rebuild(conn), 6)
        with patch('app.services.offers.legacy_search_page', side_effect=AssertionError('Projection must handle this fixture')):
            self.assertEqual(responses(), previous)
            with Session(self.engine) as db:
                item = db.get(CatalogProduct, 'e2e4-0')
                row = db.get(StoreOffer, item.offer_id)
                row.price_rub = 25000
                db.commit()
                request = {**base, 'query':'rtx5060'}
                self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'][0]['price_rub'], 25000)
                db.execute(update(StoreOffer).where(StoreOffer.id == row.id).values(price_rub=24000))
                db.commit()
                self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'][0]['price_rub'], 24000)
                with self.engine.begin() as conn:
                    self.assertEqual(rebuild(conn), 1)
                item.payload = '{"eligible": true, "missing_from_feed": "true"}'
                db.commit()
                self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'], [])
                item.payload = '{"eligible": true}'
                db.commit()
                self.assertEqual(len(self.client.post('/api/offers/search', json=request).json()['offers']), 1)
                db.delete(row)
                db.commit()
                self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'], [])
                new_row = StoreOffer(source='e2e4', name='RTX-5060 8GB', category='GPU',
                                     url='https://moscow.e2e4online.ru/catalog/item/800/',
                                     price_rub=26000, observed_at=datetime(2026,11,10,10),
                                     origin='catalog_import', condition='new', attributes='{}')
                db.add(new_row)
                db.flush()
                item.offer_id = new_row.id
                db.commit()
                self.assertEqual(self.client.post('/api/offers/search', json=request).json()['offers'][0]['price_rub'], 26000)
                listing = db.get(Listing, listing_id)
                listing.publication_status = 'sold'
                db.commit()
                self.assertFalse(any(offer['source']=='upgradelab' for offer in
                                     self.client.post('/api/offers/search', json={**base,'query':'RTX 4060'}).json()['offers']))
                listing.publication_status = 'active'
                db.commit()
                self.assertEqual(self.client.post('/api/offers/search', json={**base,'query':'RTX 4060'}).json()['offers'][0]['source'],
                                 'upgradelab')

    def test_linked_projection_keeps_peer_medians_and_variants(self):
        with Session(self.engine) as db:
            model = Hardware(type='GPU', name='GeForce RTX 5060', vram=8, raw_score=23000, normalized_score=50)
            db.add(model)
            db.flush()
            model_id = model.id
            rows = []
            for revision, condition, price, source in [
                ('', 'new', 6000, 'regard'), ('', 'new', 40000, 'e2e4'), ('', 'new', 42000, 'kns'),
                ('rev. 2', 'new', 6000, 'regard'), ('rev. 3', 'used', 7000, 'regard'),
                ('rev. 3', 'used', 28000, 'e2e4'), ('rev. 3', 'used', 30000, 'regard'),
                ('rev. 3', 'used', 32000, 'kns'),
            ]:
                suffix = len(rows)
                offer = StoreOffer(source=source, category='GPU', name=f'GeForce RTX 5060 8GB {revision}'.strip(),
                    url=f'https://www.regard.ru/product/{9000+suffix}/test', hardware_id=model.id,
                    price_rub=price, condition=condition, observed_at=datetime(2026,11,10,10),
                    origin='catalog_import', attributes='{}')
                db.add(offer)
                db.flush()
                rows.append(offer.id)
                if source == 'regard':
                    db.add(CatalogProduct(key=f'linked-{suffix}', source=source, external_key=str(suffix),
                                          offer_id=offer.id, payload='{"eligible":true}'))
            db.commit()
        query = {'query':'RTX 5060','category':'GPU','catalog_only':True,'sources':['regard']}
        baseline = self.client.post('/api/offers/search', json=query).json()
        exact_id = {**query, 'query':'Unrelated display label', 'hardware_id':model_id}
        baseline_id = self.client.post('/api/offers/search', json=exact_id).json()
        self.assertEqual([item['id'] for item in baseline['offers']], [rows[3], rows[6]])
        with self.engine.begin() as conn:
            rebuild(conn)
        with patch('app.services.offers.legacy_search_page', side_effect=AssertionError('Expected SQL projection')):
            self.assertEqual(self.client.post('/api/offers/search', json=query).json(), baseline)
            self.assertEqual(self.client.post('/api/offers/search', json=exact_id).json(), baseline_id)
            with Session(self.engine) as db:
                db.get(StoreOffer, rows[1]).price_rub = 10000
                db.commit()
            updated = self.client.post('/api/offers/search', json=query).json()
            self.assertEqual([item['id'] for item in updated['offers']], [rows[0], rows[3], rows[6]])

    def test_public_endpoint_paginates_and_keeps_unknown_availability_explicit(self):
        response = self.client.get('/api/catalog/products?page=1&page_size=1')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['total'], 2)
        self.assertEqual(len(body['items']), 1)
        self.assertEqual(body['items'][0]['availability'], 'unknown')
        self.assertEqual(body['items'][0]['product_url'], 'https://www.regard.ru/product/1000')
        self.assertTrue(body['items'][0]['preliminary_candidate'])
        unavailable = self.client.get('/api/catalog/products?page=2&page_size=1').json()['items'][0]
        self.assertEqual(unavailable['availability'], 'out_of_stock')
        self.assertFalse(unavailable['preliminary_candidate'])
        self.assertFalse(unavailable['price_fresh'])

    def test_search_and_category_filters_apply_before_pagination(self):
        body = self.client.get('/api/catalog/products?q=ryzen&category=CPU').json()
        self.assertEqual(body['total'], 1)
        self.assertEqual(body['items'][0]['name'], 'Ryzen 5 5600')

    def test_public_display_permission_gate_is_default_deny(self):
        with Session(self.engine) as db:
            access = db.get(CatalogAccess, 'regard')
            access.public_enabled = 0
            db.commit()
        body = self.client.get('/api/catalog/products').json()
        self.assertEqual(body['total'], 0)
        self.assertEqual(body['items'], [])


    def test_readiness_requires_a_real_usable_offer(self):
        body = self.client.get('/api/catalog/readiness').json()
        self.assertTrue(body['ready'])
        self.assertEqual(body['usable_offers'], 1)
        self.assertEqual(body['latest_source_price_at'], '2026-11-10T00:00:00Z')
        self.assertEqual(set(body['automatic_download']), {
            'status', 'bootstrap_enabled', 'network_enabled', 'permission_granted', 'network_permission_granted', 'daily_scheduler_enabled'})
        self.assertFalse(body['automatic_download']['permission_granted'])
        from sqlalchemy import delete
        with Session(self.engine) as db:
            db.execute(delete(StoreOffer).where(StoreOffer.url == 'https://www.regard.ru/product/1000'))
            db.commit()
        body = self.client.get('/api/catalog/readiness').json()
        self.assertFalse(body['ready'])
        self.assertEqual(body['products'], 2)
        self.assertEqual(body['usable_offers'], 0)

    def test_manual_catalog_is_ready_with_automatic_updates_disabled(self):
        from unittest.mock import patch
        from app.core.config import settings

        with patch.dict('os.environ', {'REGARD_BOOTSTRAP_ON_START': 'false'}), \
                patch.object(settings, 'regard_download_enabled', False), \
                patch.object(settings, 'regard_daily_sync_enabled', False):
            body = self.client.get('/api/catalog/readiness').json()
        self.assertTrue(body['ready'])
        self.assertEqual(body['usable_offers'], 1)
        self.assertEqual(body['automatic_download']['status'], 'bootstrap_disabled')
        self.assertFalse(body['automatic_download']['daily_scheduler_enabled'])

    def test_readiness_identifies_missing_import(self):
        with Session(self.engine) as db:
            db.delete(db.get(CatalogAccess, 'regard'))
            db.commit()
        body = self.client.get('/api/catalog/readiness').json()
        self.assertFalse(body['ready'])
        self.assertEqual(body['status'], 'not_imported')

    def test_readiness_reports_missing_source_network_grant(self):
        from app.core.config import settings
        with Session(self.engine) as db:
            access=db.get(CatalogAccess,'regard')
            rights=json.loads(access.rights);rights['automatic_download']=True
            access.rights=json.dumps(rights);db.commit()
        with patch.dict('os.environ',{'REGARD_BOOTSTRAP_ON_START':'true'}), patch.object(settings,'regard_download_enabled',True), patch.object(settings,'source_permissions','{}'):
            body=self.client.get('/api/catalog/readiness').json()
        self.assertEqual(body['automatic_download']['status'],'network_permission_missing')
        self.assertTrue(body['automatic_download']['permission_granted'])
        self.assertFalse(body['automatic_download']['network_permission_granted'])

if __name__ == '__main__':
    unittest.main()
