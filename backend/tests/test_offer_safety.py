import sys
import unittest
from datetime import datetime
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db.base import Base
from app.db.models import Hardware, StoreOffer
from app.services.offers import available_offers
from app.services.prices import price_map


class OfferSafetyTests(unittest.TestCase):
    def test_rtx_2000_ada_variants_have_distinct_catalog_identities(self):
        from app.services.offers import signature

        desktop = signature('NVIDIA RTX 2000 Ada 16GB (900-5G192-2240-000)', 'GPU')
        self.assertEqual(desktop, signature('RTX 2000 Ada Generation', 'GPU'))
        self.assertNotEqual(desktop, signature('RTX 2000E Ada Generation', 'GPU'))
        self.assertNotEqual(desktop, signature('RTX 2000 Ada Generation Laptop GPU', 'GPU'))

    def test_existing_rtx_2000_ada_offer_keeps_id_and_moves_to_desktop_model(self):
        from app.db.migrations import migrate_rtx_2000_ada
        from app.services.catalog_import import model_match

        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(Hardware(id=42, type='GPU', name='RTX 2000E Ada Generation',
                            raw_score=15466, normalized_score=50, vram=16))
            db.add(StoreOffer(id=7, source='regard', category='GPU', price_rub=55000,
                              name='Видеокарта NVIDIA RTX 2000 Ada 16GB', hardware_id=42,
                              url='https://www.regard.ru/product/42/rtx-2000-ada', observed_at=datetime(2026, 12, 9),
                              origin='feed', condition='new', attributes='{}'))
            db.commit()
        migrate_rtx_2000_ada(engine)
        migrate_rtx_2000_ada(engine)
        with Session(engine) as db:
            hardware = db.query(Hardware).all()
            offer = db.get(StoreOffer, 7)
            self.assertEqual(len(hardware), 2)
            self.assertEqual(db.get(Hardware, offer.hardware_id).name, 'RTX 2000 Ada Generation')
            self.assertEqual(offer.price_rub, 55000)
            self.assertEqual(model_match(hardware, {'category': 'GPU', 'title': 'NVIDIA RTX 2000 Ada 16GB',
                                                    'vendor_code': '900-5G192-2240-000'}), (offer.hardware_id, 'matched'))
        engine.dispose()

    def test_extreme_high_price_is_excluded_when_same_model_has_references(self):
        from types import SimpleNamespace as O
        from app.services.offer_safety import safe_offers

        gpu = O(name='GeForce RTX 5090', raw_score=40000, vram=32)
        offers = [O(id=i, hardware_id=1, category='GPU', name=gpu.name, price_rub=price,
                    source='regard', condition='new', attributes='{}', url='')
                  for i, price in enumerate((290000, 310000, 940000), 1)]
        self.assertEqual(safe_offers(offers, {1: gpu}), offers[:2])

    def test_refurbished_and_repaired_board_are_excluded(self):
        from types import SimpleNamespace as O
        from app.services.offer_safety import safe_offers
        for title in ['Материнская плата MSI PRO H610M-E (Уценка, из ремонта)',
                      'Материнская плата AM4 после ремонта','Материнская плата AM4 восстановленная']:
            row=O(id=1,hardware_id=None,source='oldi',category='motherboard',name=title,
                price_rub=4780,condition='new',attributes='{}')
            self.assertEqual(safe_offers([row],{}),[])

    def test_related_ssd_is_not_stored_as_cpu_and_old_wrong_category_can_be_repaired(self):
        from app.services.offers import upsert
        from app.schemas.offers import OfferInput
        engine=create_engine('sqlite://');Base.metadata.create_all(engine)
        url='https://www.regard.ru/product/123/ssd'
        with Session(engine) as db:
            row=OfferInput(source='regard',category='CPU',name='Накопитель SSD 500GB Netac NV3000',
                price_rub=10050,url=url,observed_at=datetime.utcnow())
            self.assertEqual(upsert(db,[row],'public_page'),0)
            db.add(StoreOffer(source='regard',category='CPU',name=row.name,price_rub=10050,
                url=url,observed_at=datetime.utcnow(),origin='public_page',attributes='{}',condition='new'))
            db.commit()
            row.category='storage';row.observed_at=datetime.utcnow()
            self.assertEqual(upsert(db,[row],'public_page'),1)
            self.assertEqual(db.query(StoreOffer).one().category,'storage')
        engine.dispose()
    def test_parser_pairs_the_title_with_its_own_link_and_preserves_description(self):
        from app.services.store_providers import parse_html
        html = '''<div data-auto="product-snippet">
          <a href="https://market.yandex.ru/card/gt710/100">Другая ссылка</a>
          <a data-auto="snippet-title" href="https://market.yandex.ru/card/rx6600/200">Radeon RX 6600 8GB</a>
          <span data-auto="snippet-price-current">15000</span>
          <p itemprop="description">Под восстановление, нет изображения</p></div>'''
        row = parse_html('yandex', html, 'GPU')[0]
        self.assertTrue(row.url.endswith('/200'))
        self.assertIn('восстановление', row.attributes['description'])

    def test_mixed_gpu_models_and_restoration_ads_are_rejected_even_from_cache(self):
        from types import SimpleNamespace as O
        from app.services.offer_safety import safe_offers
        from app.services.offers import match_offer
        model = O(id=1, type='GPU', name='Radeon RX 5500', raw_score=12000, vram=8)
        mixed = O(id=1, hardware_id=1, name='Видеокарта Ninja GeForce GT 710 4 ГБ (Radeon RX5500 8GB 128Bit GDDR6), RTL',
                  category='GPU', price_rub=4922, condition='new', source='yandex', attributes='{}', model_name=None)
        self.assertIsNone(match_offer([model], mixed))
        self.assertEqual(safe_offers([mixed], {1: model}), [])
        for title, description in [('B550M PRO-VDH под восстановление', ''),
                                   ('Материнская плата AM4', 'Плата не проверена, на восстановление'),
                                   ('RTX 3060 12GB', 'Нет изображения, донор')]:
            row = O(id=2, hardware_id=None, name=title, category='motherboard', price_rub=10,
                    condition='used', source='avito', attributes=__import__('json').dumps({'description': description}))
            self.assertEqual(safe_offers([row], {}), [])

    def test_existing_cached_ad_is_excluded_from_search_and_build_prices(self):
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add(Hardware(id=1, type='GPU', name='GeForce RTX 3050 8GB', raw_score=12000, normalized_score=50))
            for index, (name, price, source, condition) in enumerate([
                ('GeForce RTX 3050 8GB', 1111, 'avito', 'used'),
                ('GeForce RTX 3050 8GB обмен', 15000, 'avito', 'used'),
                ('Куплю RTX 3050 8GB', 12000, 'avito', 'used'),
                ('RTX 3050 8GB неисправная', 5000, 'avito', 'used'),
                ('RTX 3050 8GB', 3000, 'avito', 'used'),
                ('RTX 3050 8GB', 20000, 'dns', 'new'),
                ('RTX 3050 8GB', 22000, 'regard', 'new'),
                ('RTX 3050 8GB без обмена', 10000, 'avito', 'used'),
            ], 1):
                db.add(StoreOffer(id=index, hardware_id=1, source=source, category='GPU', name=name,
                                  price_rub=price, condition=condition, url=f'https://example.test/{index}',
                                  attributes='{}', observed_at=datetime.utcnow(), origin='feed'))
            db.commit()
            self.assertEqual([r.id for r in available_offers(db, ['avito'], 'GPU')], [8])
            self.assertEqual(price_map(db, ['avito'])[1].price_rub, 10000)
        engine.dispose()

    def test_old_working_cards_are_not_rejected_only_because_they_are_cheap(self):
        from types import SimpleNamespace as O
        from app.services.offer_safety import safe_offers
        card = O(id=1, hardware_id=2, name='GeForce GTX 750 Ti', category='GPU', price_rub=1800, condition='used', source='avito')
        self.assertEqual(safe_offers([card], {2: O(raw_score=3800)}), [card])


if __name__ == '__main__':
    unittest.main()
