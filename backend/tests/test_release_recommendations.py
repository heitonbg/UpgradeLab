import json
import unittest

from app.services.recommendation_details import compare_builds, explain
from app.services.store_providers import parse_html


class ReleaseRecommendationTests(unittest.TestCase):
    def test_published_gpu_anchor_is_not_scaled_twice(self):
        from unittest.mock import patch
        from app.schemas.calculate import CalcMode, GameName
        from app.services.performance import estimate_fps

        with patch('app.services.performance.references', return_value=[]), \
             patch('app.services.performance.benchmark_reference', return_value={'fps': 65}), \
             patch('app.services.performance.cpu_capacity', return_value=300):
            fps = estimate_fps(50000, 22000, 'Fixture GPU', GameName('Cyberpunk 2077'),
                               CalcMode('1440p_high'), cpu_name='Fixture CPU')
        self.assertEqual(fps, 65)

    def test_native_4k_legacy_api_mode_uses_4k_profile(self):
        from types import SimpleNamespace
        from app.services.fps_v2 import predict

        cpu = SimpleNamespace(name='AMD Ryzen 5 5600X', raw_score=21819)
        gpu = SimpleNamespace(name='GeForce RTX 5060', raw_score=20607, vram=8)
        result = predict(cpu, gpu, 'Cyberpunk 2077', resolution='4K', preset='high')
        self.assertEqual(result['status'], 'legacy_estimate')
        self.assertGreater(result['average_fps'], 0)

    def test_comparable_prices_and_measured_vs_estimated_fps(self):
        model = {'result_type':'estimated_system_fps','game':'Cyberpunk 2077','settings':{'resolution':'1440p'},
                 'technical_details':{'status':'legacy_profile_estimate','method':'legacy'}}
        first = {'total_price':80000,'fps_result':{**model,'average_fps':60},'actual_config':{'socket':'AM4'}}
        other = {'total_price':88000,'fps_result':{**model,'average_fps':64},'actual_config':{'socket':'AM5'}}
        evidence = compare_builds(other, first)
        self.assertEqual((evidence['extra_price'], evidence['fps_delta'], evidence['socket']), (8000, 4, 'AM5'))
        other['fps_result']['average_fps'] = 62
        self.assertTrue(compare_builds(other, first)['fps_close'])
        other['fps_result']['technical_details'] = {'status':'universal_fallback_estimate','method':'different'}
        self.assertIsNone(compare_builds(other, first)['fps_delta'])
        other['fps_result']['result_type'] = 'measured_system_fps'
        self.assertIsNone(compare_builds(other, first)['fps_delta'])

    def test_upgrade_retains_existing_hardware_and_counts_all_purchases(self):
        parts = [{'type':'CPU','name':'Ryzen 5 7500F','price':18000},
                 {'type':'motherboard','name':'B650','price':12000},
                 {'type':'memory','name':'DDR5 32GB','price':11000}]
        result = explain(parts, {'result_type':'gpu_reference_only'}, total=41000,
                         budget=42000, retained=[{'name':'RTX 3070'},{'name':'DeepCool AG400'}])
        self.assertEqual(result['budget_remaining'], 1000)
        self.assertEqual(result['retain'], ['RTX 3070','DeepCool AG400'])
        self.assertIsNone(result['fps'])

    def test_page_stock_requires_explicit_store_property(self):
        url = 'https://www.regard.ru/product/123/product'
        product = {'@type':'Product','name':'AMD Ryzen 5 5600','offers':
                   {'@type':'Offer','price':10000,'priceCurrency':'RUB','url':url}}
        def parse(value=None, **kwargs):
            if value is not None:
                product['offers']['availability'] = 'https://schema.org/' + value
            html = '<script type="application/ld+json">' + json.dumps(product) + '</script>'
            return parse_html('regard', html, 'CPU', url, require_single_price=True, **kwargs)
        self.assertNotIn('page_stock', parse()[0].attributes)
        self.assertEqual(parse('InStock')[0].attributes['page_stock'], 'in_stock')
        from app.services.source_outcomes import SourceFailure
        with self.assertRaises(SourceFailure):
            parse('OutOfStock')
        self.assertEqual(parse('OutOfStock', include_out_of_stock=True)[0].attributes['page_stock'], 'out_of_stock')

    def test_sold_out_page_is_excluded_from_both_inventory_paths(self):
        from datetime import timedelta
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from app.core.price_time import db_now, iso_utc
        from app.db.base import Base
        from app.db.models import StoreOffer
        from app.services.offers import available_offers

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            for id, name, attrs in [
                (1, 'DeepCool AG300', {'price_verification': {
                    'checked_at': iso_utc(db_now() - timedelta(hours=1)),
                    'status':'unavailable', 'message':'outofstock'}}),
                (2, 'DeepCool AG400', {}),
            ]:
                db.add(StoreOffer(id=id, source='regard', category='cooler', name=name,
                                  origin='feed', attributes=json.dumps(attrs), price_rub=2000,
                                  condition='new', observed_at=db_now(),
                                  url=f'https://www.regard.ru/product/{id}/cooler'))
            db.commit()
            for include_unavailable in (False, True):
                rows = available_offers(db, ['regard'], 'cooler', include_unavailable=include_unavailable)
                self.assertEqual([row.id for row in rows], [2])
