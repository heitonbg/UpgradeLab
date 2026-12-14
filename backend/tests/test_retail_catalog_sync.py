import json
import tempfile
import unittest
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch

from fastapi import Response
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.api.catalog_public import categories
from app.core.stores import PARTNER_CATALOG_SOURCES
from app.db.models import Base, CatalogAccess, CatalogImport, CatalogProduct, StoreOffer
from app.schemas.offers import OfferInput, SearchOffers
from app.services.catalog_files import CatalogError
from app.services.offers import search_offers, upsert
from app.services.retail_catalog_sync import import_price_pack, ensure_partner_catalog_packs
from scripts.catalog_fixture import NOW, csv_bytes, rights, rows, schema, seed, xlsx_bytes


PRODUCT_URLS = {
    'e2e4': 'https://e2e4online.ru/catalog/item/palit-rtx-5060-101/',
    'compday': 'https://spb.compday.ru/komplektuyuszie/videokarty/102.htm',
    'xcom': 'https://www.xcom-shop.ru/palit_rtx_5060_103.html',
    'kns': 'https://www.kns.ru/product/palit-rtx-5060/',
}


class RetailCatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.engine = create_engine('sqlite:///' + (self.root / 'offers.db').as_posix())
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            seed(db)
        clock = patch('app.core.price_time.utc_now', return_value=datetime(2026, 11, 9, 12, 5, tzinfo=timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        self.network = patch('app.services.offers.collect_source', side_effect=AssertionError('catalog uses SQLite only')).start()
        self.addCleanup(patch.stopall)

    def test_e2e4_header_timezone_agrees_with_xlsx_creation_time(self):
        from app.services.partner_feeds import _e2e4_stamp

        for created, expected in (
            ('2026-11-26T11:51:50Z', '2026-11-26T11:51:50+00:00'),
            ('2026-11-26T04:51:50Z', '2026-11-26T18:51:50+03:00'),
            ('2026-11-26T11:51:49Z', '2026-11-26T18:51:50+03:00'),
            ('2026-11-26T11:51:50', '2026-11-26T18:51:50+03:00'),
        ):
            with self.subTest(created=created), ZipFile(BytesIO(), 'w') as archive:
                archive.writestr('docProps/core.xml',
                    '<coreProperties xmlns:dcterms="http://purl.org/dc/terms/">'
                    f'<dcterms:created>{created}</dcterms:created></coreProperties>')
                self.assertEqual(_e2e4_stamp('Прайс-лист на 26.11.2026 18:51:50', archive), expected)

    def test_native_e2e4_is_visible_only_inside_closed_analysis(self):
        from app.services.catalog_access import closed_catalog_analysis, visible_catalog_ids
        from app.services.catalog_import import apply_import, prepare_import
        from app.services.retail_catalog_sync import _default_pack

        engine = create_engine('sqlite:///' + (self.root / 'offers.analysis.db').as_posix())
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            seed(db)
        path = self.root / 'e2e4.xlsx'
        path.write_bytes(b'PK test workbook')
        mapping = self.root / 'e2e4.json'
        mapping.write_text(json.dumps(_default_pack('e2e4')), encoding='utf-8')
        product = dict(source_id='e2e4', external_product_id='101', sku='101', title='GeForce RTX 5060 8GB',
                       category='GPU', price='20000', currency='RUB', availability='приход/заказ',
                       product_url=PRODUCT_URLS['e2e4'], source_updated_at=NOW, description='')
        permission = {**rights(), 'source': 'e2e4', 'public_display': False}
        with patch('app.services.partner_feeds.read_e2e4_xlsx', return_value=[(6, product)]):
            preview = prepare_import(engine, path, mapping)
            receipt = apply_import(engine, path, mapping, preview, permission, analysis=True)
        self.assertEqual((receipt['published'], receipt['materialized_offers']), (0, 1))
        with Session(engine) as db:
            self.assertEqual(list(visible_catalog_ids(db).values()), [False])
            with closed_catalog_analysis(engine):
                self.assertEqual(list(visible_catalog_ids(db).values()), [True])

    def test_extensionless_e2e4_file_is_imported_and_restored_to_normal_name(self):
        self.write_pack('e2e4', 20000)
        folder = self.root / 'e2e4'
        canonical = folder / 'price.csv'
        legacy = folder / 'price'
        canonical.rename(legacy)
        self.assertEqual(import_price_pack(self.engine, self.root, 'e2e4')['published'], 1)
        self.assertEqual(canonical.read_bytes(), legacy.read_bytes())
        self.assertTrue(import_price_pack(self.engine, self.root, 'e2e4')['idempotent'])

    def test_e2e4_reuse_preserves_current_price_and_source_date(self):
        self.write_pack('e2e4', 20000)
        first = import_price_pack(self.engine, self.root, 'e2e4')
        with Session(self.engine) as db:
            receipt = db.get(CatalogImport, first['import_key'])
            receipt.report = json.dumps({**json.loads(receipt.report), 'history_complete': True, 'history_rows': 1})
            db.commit()
        with patch('app.services.retail_catalog_sync.prepare_import', side_effect=AssertionError('unchanged file')):
            repeat = import_price_pack(self.engine, self.root, 'e2e4')
        self.assertEqual(repeat['import_key'], first['import_key'])
        self.assertTrue(repeat['idempotent'])
        self.assertNotIn('history_rows', repeat)
        self.assertNotIn('history_complete', repeat)
        with Session(self.engine) as db:
            offer = db.scalar(select(StoreOffer).where(StoreOffer.source == 'e2e4'))
            self.assertEqual(offer.price_rub, 20000)
            self.assertEqual(offer.observed_at, datetime.fromisoformat(NOW).astimezone(timezone.utc).replace(tzinfo=None))
            self.assertEqual(db.scalar(select(func.count()).select_from(CatalogImport)), 1)

    def test_startup_creates_manual_feed_schemas_and_rights_once(self):
        from app.schemas.catalog import CatalogSchema, CatalogRights

        root = self.root / 'catalog-import'
        ensure_partner_catalog_packs(root)
        for source, fmt, adapter in (
            ('e2e4', 'xlsx', 'e2e4-native-v1'),
            ('kns', 'xls', 'kns-native-v1'),
        ):
            with self.subTest(source=source):
                folder = root / source
                self.assertTrue(folder.is_dir())
                schema_path, rights_path = folder / 'schema.json', folder / 'rights.json'
                parsed_schema = CatalogSchema.model_validate_json(schema_path.read_text(encoding='utf-8'))
                parsed_rights = CatalogRights.model_validate_json(rights_path.read_text(encoding='utf-8'))
                self.assertEqual((parsed_schema.source, parsed_schema.format, parsed_schema.input_adapter),
                                 (source, fmt, adapter))
                self.assertTrue(parsed_rights.development)
                self.assertTrue(parsed_rights.public_display)
                self.assertFalse(parsed_rights.commercial)
                self.assertFalse(parsed_rights.automatic_download)
                before = schema_path.read_bytes(), rights_path.read_bytes()
                schema_path.write_text('operator schema', encoding='utf-8')
                ensure_partner_catalog_packs(root)
                self.assertEqual(schema_path.read_text(encoding='utf-8'), 'operator schema')
                self.assertEqual(rights_path.read_bytes(), before[1])

    def test_native_feed_adapters_are_dispatched_before_generic_xlsx_limits(self):
        from app.schemas.catalog import CatalogSchema
        from app.services.catalog_files import read_table

        e2e4_schema = CatalogSchema.model_validate({
            **schema('xlsx'), 'source': 'e2e4', 'input_adapter': 'e2e4-native-v1', 'fixture': False,
            'columns': {'title': 'title', 'price': 'price'}, 'categories': {},
        })
        kns_schema = CatalogSchema.model_validate({
            **schema('xls'), 'source': 'kns', 'input_adapter': 'kns-native-v1', 'fixture': False,
            'columns': {'title': 'title', 'price': 'price'}, 'categories': {},
        })
        expected = [(1, {'title': 'sample'})]
        with patch('app.services.partner_feeds.read_e2e4_xlsx', return_value=expected) as e2e4_reader:
            self.assertEqual(read_table(b'PK' + b'x' * 10, e2e4_schema), expected)
            e2e4_reader.assert_called_once()
        with patch('app.services.partner_feeds.read_kns_xls', return_value=expected) as kns_reader:
            self.assertEqual(read_table(bytes.fromhex('D0CF11E0A1B11AE1'), kns_schema), expected)
            kns_reader.assert_called_once()

    def write_pack(self, source, price, *, fmt='csv', allowed=True, availability='yes'):
        folder = self.root / source
        folder.mkdir(exist_ok=True)
        (folder / 'schema.json').write_text(json.dumps({
            **schema(fmt), 'source': source, 'fixture': False, 'version': 'retail-integration-test',
        }), encoding='utf-8')
        (folder / 'rights.json').write_text(json.dumps({
            **rights(), 'source': source, 'public_display': allowed,
        }), encoding='utf-8')
        output = xlsx_bytes if fmt == 'xlsx' else csv_bytes
        (folder / f'price.{fmt}').write_bytes(output([
            ['R-100', 'Palit GeForce RTX 5060 8GB', 'GPU', str(price), 'RUB', availability, NOW, PRODUCT_URLS[source]],
        ]))

    def test_import_four_shops_and_find_cheapest_across_pages(self):
        for price, source in enumerate(PARTNER_CATALOG_SOURCES, 20000):
            with self.subTest(source=source):
                self.write_pack(source, price, fmt='xlsx' if source == 'xcom' else 'csv')
                self.assertEqual(import_price_pack(self.engine, self.root, source)['published'], 1)
                self.assertTrue(import_price_pack(self.engine, self.root, source)['idempotent'])

        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(CatalogProduct)), 4)
            base = {'query': 'RTX 5060', 'sources': list(PARTNER_CATALOG_SOURCES), 'catalog_only': True, 'limit': 2}
            first = search_offers(db, SearchOffers(**base))
            second = search_offers(db, SearchOffers(**base, offset=2))
            self.assertEqual(first['diagnostics']['matched'], 4)
            self.assertEqual([row['source'] for row in first['offers'] + second['offers']], list(PARTNER_CATALOG_SOURCES))
            self.assertEqual(first['offers'][0]['price_rub'], 20000)
            self.assertEqual(first['offers'][0]['url'], PRODUCT_URLS['e2e4'])
            self.assertIsNone(first['offers'][0]['price_verified_at'])
            response = Response()
            summary = categories(db, response)['categories']
            self.assertEqual(summary['GPU']['count'], 4)
            self.assertEqual(summary['GPU']['min_price_rub'], 20000)
            self.assertEqual(summary['GPU']['quick_filter'], {'key': 'vram_gb', 'values': ['8']})
            found = search_offers(db, SearchOffers(**base, facets={'vram_gb': ['8'], 'manufacturer': ['PALIT']},
                                                  sort='expensive', min_price=20001))
            self.assertEqual(found['diagnostics']['matched'], 3)
            self.assertEqual([item['price_rub'] for item in found['offers']], [20003, 20002])
            self.assertEqual(found['facets']['vram_gb'], {'8': 3})
            self.assertEqual(found['offers'][0]['catalog_specs']['vram_gb'], ('8',))
            missing = search_offers(db, SearchOffers(**base, facets={'vram_gb': ['16']}))
            self.assertEqual(missing['offers'], [])
            self.assertEqual(missing['facets']['vram_gb'], {'8': 4})
            self.assertEqual(missing['diagnostics']['reason'], 'filtered')
        self.network.assert_not_called()

    def test_builder_selects_compatible_platform_and_cheaper_partner_gpu_offline(self):
        from app.services.builds import BuildRequest, assemble

        self.write_pack('e2e4', 20000)
        pack_rows = rows()
        for index, row in enumerate(pack_rows, 1):
            row[-1] = f'https://e2e4online.ru/catalog/item/fixture-{index}/'
        (self.root / 'e2e4/price.csv').write_bytes(csv_bytes(pack_rows))
        self.assertEqual(import_price_pack(self.engine, self.root, 'e2e4')['published'], 8)
        self.write_pack('kns', 17500)
        import_price_pack(self.engine, self.root, 'kns')
        payload = BuildRequest(scenario='build', game='CS2', mode='1080p_high', budget=80000,
                               auto_parts=True, selection_policy='target_fps', socket='AUTO',
                               ram_type='AUTO', ram_capacity_gb=16, catalog_only=True,
                               price_sources=['e2e4', 'kns'])
        with Session(self.engine) as db:
            result = assemble(payload, db)
            self.assertEqual(result['status'], 'draft', result.get('reason'))
            self.assertEqual(len(result['parts']), 8)
            gpu = next(part for part in result['parts'] if part['type'] == 'GPU')
            self.assertEqual(gpu['price'], 17500)
            self.assertEqual(gpu['price_url'], PRODUCT_URLS['kns'])
            self.assertFalse(result['purchase_ready'])
        self.network.assert_not_called()

    def test_private_denied_and_unimported_prices_stay_out_of_the_catalog(self):
        self.write_pack('compday', 20500, allowed=False)
        with self.assertRaisesRegex(CatalogError, 'public_permission_required'):
            import_price_pack(self.engine, self.root, 'compday')
        self.write_pack('e2e4', 20000)
        import_price_pack(self.engine, self.root, 'e2e4')
        with Session(self.engine) as db:
            db.get(CatalogAccess, 'e2e4').public_enabled = False
            db.commit()
            upsert(db, [OfferInput(source='kns', category='GPU', name='Palit GeForce RTX 5060 8GB',
                                   url=PRODUCT_URLS['kns'], observed_at=NOW, price_rub=19000)],
                   'public_page')
            self.assertEqual(db.scalar(select(func.count()).select_from(StoreOffer)), 2)
            result = search_offers(db, SearchOffers(category='GPU', catalog_only=True, sources=list(PARTNER_CATALOG_SOURCES)))
            self.assertEqual(result['offers'], [])
            self.assertEqual(categories(db, Response())['categories']['GPU']['count'], 0)
        self.network.assert_not_called()

    def test_admin_file_replacement_updates_catalog_immediately_and_is_idempotent(self):
        import shutil
        from app.api.catalog_uploads import _replace_and_import

        self.write_pack('e2e4', 20000)
        upload_dir = self.root / 'catalog-import' / 'e2e4'
        upload_dir.mkdir(parents=True)
        for name in ('schema.json', 'rights.json'):
            shutil.copyfile(self.root / 'e2e4' / name, upload_dir / name)
        canonical = upload_dir / 'price.csv'
        canonical.write_bytes((self.root / 'e2e4' / 'price.csv').read_bytes())
        staged = upload_dir / '.upload-next.csv'
        staged.write_bytes(csv_bytes([
            ['R-100', 'Palit GeForce RTX 5060 8GB', 'GPU', '24000', 'RUB', 'yes', NOW, PRODUCT_URLS['e2e4']],
        ]))
        with patch('app.api.catalog_uploads.engine', self.engine):
            imported = _replace_and_import('e2e4', staged, upload_dir / 'schema.json',
                                           upload_dir / 'rights.json', canonical)
        self.assertEqual(imported['status'], 'imported')
        self.assertEqual(canonical.read_bytes(), csv_bytes([
            ['R-100', 'Palit GeForce RTX 5060 8GB', 'GPU', '24000', 'RUB', 'yes', NOW, PRODUCT_URLS['e2e4']],
        ]))
        with Session(self.engine) as db:
            offer = db.scalar(select(StoreOffer).where(StoreOffer.source == 'e2e4'))
            self.assertEqual(offer.price_rub, 24000)
        repeat = upload_dir / '.upload-repeat.csv'
        repeat.write_bytes(canonical.read_bytes())
        with patch('app.api.catalog_uploads.engine', self.engine):
            unchanged = _replace_and_import('e2e4', repeat, upload_dir / 'schema.json',
                                            upload_dir / 'rights.json', canonical)
        self.assertEqual(unchanged['status'], 'unchanged')
        with Session(self.engine) as db:
            offer = db.scalar(select(StoreOffer).where(StoreOffer.source == 'e2e4'))
            self.assertEqual(offer.price_rub, 24000)
        self.network.assert_not_called()


    def test_interrupted_upload_is_recovered_without_reexecuting_it(self):
        from app.api import catalog_uploads as uploads
        from app.db.models import CatalogUploadJob
        from fastapi import HTTPException

        job_id = 'a' * 32
        completed_id = 'b' * 32
        folder = self.root / 'catalog-import' / 'e2e4'
        folder.mkdir(parents=True)
        staged = folder / f'.upload-{job_id}.xlsx'
        incoming = folder / f'.incoming-{job_id}.zip'
        canonical = folder / 'price.xlsx'
        for file in (staged, incoming, canonical):
            file.write_bytes(b'fixture')
        with patch.object(uploads, 'engine', self.engine), patch.object(uploads, '_import_staged') as importer:
            importer.return_value = {'status': 'imported', 'published': 1}
            uploads._register_job(completed_id, 42, 'e2e4')
            uploads._run_import_job(completed_id, ('e2e4',))
            uploads._register_job(job_id, 42, 'e2e4')
            with self.assertRaises(HTTPException) as conflict:
                uploads._register_job('c' * 32, 99, 'e2e4')
            self.assertEqual(conflict.exception.status_code, 409)
            with Session(self.engine) as db:
                db.get(CatalogUploadJob, job_id).status = 'running'
                db.commit()

            uploads.recover_catalog_uploads()
            uploads._run_import_job(job_id, ('e2e4',))
            uploads._run_import_job(completed_id, ('e2e4',))
            importer.assert_called_once()
            self.assertFalse(staged.exists())
            self.assertFalse(incoming.exists())
            self.assertEqual(canonical.read_bytes(), b'fixture')
            with Session(self.engine) as db:
                self.assertEqual(db.get(CatalogUploadJob, job_id).status, 'failed')
                self.assertEqual(db.get(CatalogUploadJob, completed_id).status, 'imported')

    def test_job_status_requires_admin_and_job_owner(self):
        from types import SimpleNamespace
        from app.api import catalog_uploads as uploads
        from app.core.config import settings
        from fastapi import HTTPException

        job_id = 'd' * 32
        with patch.object(uploads, 'engine', self.engine):
            uploads._register_job(job_id, 42, 'e2e4')
        with Session(self.engine) as db, patch.object(settings, 'catalog_admin_user_ids', '42,43'):
            self.assertEqual(uploads.import_job_status(job_id, SimpleNamespace(id=42), db)['status'], 'processing')
            for user_id, expected in ((43, 404), (44, 403)):
                with self.assertRaises(HTTPException) as error:
                    uploads.import_job_status(job_id, SimpleNamespace(id=user_id), db)
                self.assertEqual(error.exception.status_code, expected)
