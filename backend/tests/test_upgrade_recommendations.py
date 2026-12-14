"""Upgrade choices should use game-specific CPU comparisons and honest prices."""
import sys
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.base import Base
from app.db.models import Hardware, HardwarePrice, StoreOffer, Listing, ListingOwner, User
from app.schemas.calculate import CalculateRequest, CalcMode, GameName
from app.api.calculate import post_calculate
from app.services.performance import cpu_capacity, cs2_gpu_reference
from app.services.prices import public_price
from app.services.upgrade_prices import upgrade_price_map, refresh_upgrade_prices, upgrade_search_candidates, upgrade_search_summary
from app.services.builds import desktop_gpu
from app.core.config import settings


class UpgradeRecommendationsTests(unittest.TestCase):
    def test_no_upgrade_uses_the_same_central_forecast_as_the_chart(self):
        prediction = {'average_fps': 55, 'technical_details': {},
                      'limiting_component': 'GPU', 'result_type': 'estimated_system_fps'}
        payload = self.payload.model_copy(update={'target_fps': 60, 'budget': 0})
        with patch('app.services.adaptive_fps.predict_adaptive_fps', return_value=prediction):
            result = post_calculate(payload, self.db)
        self.assertEqual(result.current_fps, result.fps_result['current']['average_fps'])
        self.assertIs(result.target_reached, False)
        self.assertIn('55 FPS', result.recommendation)
        self.assertIn('60 FPS', result.recommendation)

    def test_unlimited_upgrade_prefers_rational_price_gain_and_keeps_goal_option(self):
        from app.services.calculator import rank_unlimited_upgrades

        def option(ident, fps, price):
            return {'id': ident, 'name': f'GeForce RTX {ident}', 'component': 'GPU',
                    'price_quote': {'avg_price': price, 'is_purchase_quote': True},
                    'fps_result': {'after': {'average_fps': fps}}}

        efficient = option(5080, 114, 226090)
        expensive = option(4090, 128, 763940)
        shown, chosen = rank_unlimited_upgrades([expensive, efficient], 47)
        self.assertIs(chosen, efficient)
        self.assertIn(expensive, shown)

    def test_unlimited_upgrade_uses_displayed_fps_and_ignores_weak_or_unpriced_recommendations(self):
        from app.schemas.calculate import CalculateResponse

        def option(ident, name, fps, price=None, **fields):
            return {'id': ident, 'name': name, 'kind': 'single', 'component': 'GPU',
                    'price_quote': {'avg_price': price, 'is_purchase_quote': price is not None},
                    'fps_result': {'current': {'average_fps': 60}, 'after': {'average_fps': fps}},
                    **fields}

        cheap = option(10, 'GeForce RTX 4060', 70, 20000)
        fastest = option(11, 'GeForce RTX 5080', 120, 100000)
        options = [
            cheap,
            option(12, 'GeForce GTX 750', 160, 9000),
            option(13, 'Переход на AM5', 62, 40000, platform_only=True),
            option(14, 'GeForce RTX 5090', 150),
            option(15, 'GeForce RTX 4070', 61, 25000),
            fastest,
        ]
        provisional = CalculateResponse(avg_price=20000, upgrade_id=10, upgrade_name=cheap['name'],
            current_fps=60, upgraded_fps=70, recommendation='Прежний подбор',
            fps_result={'current': {'average_fps': 60}, 'after': {'average_fps': 70}},
            alternatives=options)
        with patch('app.api.calculate._post_calculate', return_value=provisional):
            result = post_calculate(self.payload.model_copy(update={'budget': None}), self.db)
        self.assertEqual(result.upgrade_id, 11)
        self.assertEqual(result.avg_price, 100000)
        self.assertEqual(result.upgraded_fps, 120)
        self.assertEqual([item['id'] for item in result.alternatives], [11, 14])

    def test_profiled_game_preserves_unlimited_budget_after_manual_sale(self):
        for sale in (None, 3000):
            with self.subTest(sale=sale):
                payload = self.payload.model_copy(update={
                    'budget': None, 'expected_sale_price': sale,
                    'sell_mode': 'budget_plus_sell' if sale is not None else 'budget_only',
                })
                result = post_calculate(payload, self.db)
                self.assertIsNone(result.cash_budget)
                self.assertIsNone(result.total_budget)

    def test_video_adapters_are_not_accepted_as_gpu_upgrades(self):
        self.assertFalse(desktop_gpu('Insignia USB3.0 to dual HDMI Adapter'))
        self.assertFalse(desktop_gpu('USB DisplayPort video adapter'))
        self.assertFalse(desktop_gpu('Radeon AI PRO R9700S'))
        self.assertFalse(desktop_gpu('NVIDIA H100 PCIe'))
        self.assertFalse(desktop_gpu('AMD Instinct MI300X'))
        self.assertTrue(desktop_gpu('GeForce RTX 5090 D'))
        # A product title may mention HDMI ports and remain a real graphics card.
        self.assertTrue(desktop_gpu('GeForce RTX 5060 8GB 2x HDMI'))

    def setUp(self):
        self.engine = create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.db.add_all([
            Hardware(id=1, type='CPU', name='AMD Ryzen 5 5600X', raw_score=21819, normalized_score=50, socket='AM4'),
            Hardware(id=2, type='GPU', name='GeForce RTX 5060', raw_score=20607, normalized_score=50, vram=8),
            Hardware(id=3, type='CPU', name='AMD Ryzen 7 5700X3D', raw_score=27000, normalized_score=55, socket='AM4'),
            Hardware(id=4, type='CPU', name='AMD Ryzen 7 5800X', raw_score=28000, normalized_score=55, socket='AM4'),
            Hardware(id=5, type='CPU', name='AMD Ryzen 9 5950X', raw_score=46000, normalized_score=70, socket='AM4'),
            Hardware(id=6, type='CPU', name='AMD Ryzen 7 5800X3D', raw_score=28000, normalized_score=55, socket='AM4'),
        ])
        self.db.commit()
        self.now = datetime.utcnow()
        for item, price in ((3, 12000), (4, 8000), (5, 25000), (6, 20000)):
            self.db.add(HardwarePrice(hardware_id=item, source='avito_snapshot', price_rub=price,
                market='used_ru', source_url='https://www.avito.ru/example', sample_count=5, observed_at=self.now))
        self.db.commit()
        self.payload = CalculateRequest(cpu_id=1, gpu_id=2, game='CS2', mode='1080p_low',
                                        budget=30000, target_fps=600, price_sources=['avito'])

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def offer(self, ident, title, price, hardware_id=3, age=0, condition='used'):
        self.db.add(StoreOffer(id=ident, source='avito', category='CPU', name=title,
            price_rub=price, url=f'https://www.avito.ru/example_{ident}', condition=condition,
            hardware_id=hardware_id, observed_at=self.now-timedelta(hours=age), origin='public_page', attributes='{}'))

    def test_cs2_balanced_pair_prefers_cpu_and_rejects_multicore_score_trap(self):
        result = post_calculate(self.payload, self.db)
        self.assertEqual(result.bottleneck.value, 'CPU')
        self.assertIn('близки', result.limiting_explanation)
        self.assertNotIn('25%', result.limiting_explanation)
        if result.upgrade_component:
            self.assertIn(result.upgrade_name, result.limiting_explanation)
            self.assertIn(f'{result.upgraded_fps - result.current_fps:+} FPS', result.limiting_explanation)
        self.assertTrue(result.alternatives)
        names = [option['name'] for option in result.alternatives]
        self.assertTrue(any('5800X' in name or '5700X3D' in name for name in names))
        self.assertFalse(any('5950X' in name for name in names))
        self.assertGreater(cpu_capacity(27000, 'AMD Ryzen 7 5700X3D', GameName.CS2, CalcMode.MODE_1080P_LOW),
                           cpu_capacity(46000, 'AMD Ryzen 9 5950X', GameName.CS2, CalcMode.MODE_1080P_LOW))
        dual_payload = CalculateRequest(**{**self.payload.model_dump(), 'ram_manual': {'type':'DDR4', 'capacity_gb':16, 'channels':2}})
        dual = post_calculate(dual_payload, self.db)
        self.assertEqual(dual.bottleneck.value, 'CPU')

    def test_selected_card_is_recalculated_and_preserved(self):
        first = post_calculate(self.payload, self.db)
        selected = first.alternatives[-1]
        result = post_calculate(self.payload.model_copy(update={'selected_upgrade_id': selected['id']}), self.db)
        self.assertEqual(result.upgrade_id, selected['id'])
        self.assertEqual(result.upgraded_fps, selected['fps'])
        self.assertIn('Выбранный', result.recommendation)

    def test_average_uses_several_safe_current_used_ads_not_one_or_old_or_broken(self):
        for ident, price in enumerate((10000, 11000, 12000, 1000), start=1):
            self.offer(ident, 'AMD Ryzen 7 5700X3D', price)
        self.offer(5, 'AMD Ryzen 7 5700X3D под восстановление', 5000)
        self.offer(6, 'AMD Ryzen 7 5700X3D', 50000, age=24*8)
        self.offer(7, 'AMD Ryzen 7 5700X3D', 50000, condition='new')
        self.db.add(StoreOffer(id=8,source='avito',category='CPU',name='AMD Ryzen 7 5700X3D',
            price_rub=10000,url='https://www.avito.ru/example_1?context=another-search',condition='used',
            hardware_id=3,observed_at=self.now,origin='public_page',attributes='{}'))
        self.db.commit()
        quote = public_price(upgrade_price_map(self.db, ['avito'])[3])
        self.assertEqual(quote['avg_price'], 11000)
        self.assertEqual(quote['sample_count'], 3)
        self.assertEqual(quote['average_method'], 'mean')
        self.assertIsNone(quote['price_verified_at'])

    def test_single_observation_is_labeled_limited_and_other_sources_stay_separate(self):
        self.offer(1, 'AMD Ryzen 7 5700X3D', 13000)
        self.db.commit()
        avito = public_price(upgrade_price_map(self.db, ['avito'])[3])
        self.assertEqual(avito['average_method'], 'one_offer')
        self.assertEqual(avito['sample_count'], 1)
        self.assertNotIn(3, upgrade_price_map(self.db, ['dns']))

    def test_passmark_price_is_a_dated_reference_fallback_not_a_purchase_quote(self):
        self.db.add(HardwarePrice(hardware_id=3,source='passmark',price_rub=27327,
            market='retail_us_converted',source_url='https://www.cpubenchmark.net/CPU_mega_page.html',
            sample_count=1,observed_at=self.now-timedelta(days=18)))
        self.db.add(HardwarePrice(hardware_id=4,source='passmark',price_rub=18387,
            market='retail_us_converted',source_url='https://www.cpubenchmark.net/CPU_mega_page.html',
            sample_count=1,observed_at=self.now-timedelta(days=100)))
        self.db.commit()
        prices=upgrade_price_map(self.db,['dns'])
        quote=prices[3]
        self.assertNotIn(4,prices)
        self.assertEqual(quote.price_rub,27327)
        self.assertTrue(quote.reference_only)
        public=public_price(quote)
        self.assertEqual(public['price_origin'],'passmark_reference')
        self.assertFalse(public['is_purchase_quote'])
        self.assertIsNone(public['price_verified_at'])

    def test_passmark_reference_is_displayed_but_cannot_confirm_upgrade_budget(self):
        self.db.add(HardwarePrice(hardware_id=3,source='passmark',price_rub=27327,
            market='retail_us_converted',source_url='https://www.cpubenchmark.net/CPU_mega_page.html',
            sample_count=1,observed_at=self.now-timedelta(days=18)))
        self.db.commit()
        result=post_calculate(self.payload.model_copy(update={'price_sources':['dns']}),self.db)
        option=next(row for row in result.alternatives if row['id']==3)
        self.assertEqual(option['price'],27327)
        self.assertTrue(option['price_is_reference'])
        self.assertFalse(option['selection_allowed'])
        self.assertIsNone(option['budget_shortfall'])

    def test_invalid_or_unaffordable_selection_is_rejected(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            post_calculate(self.payload.model_copy(update={'selected_upgrade_id': 999}), self.db)

    def test_missing_prices_do_not_produce_budgeted_recommendations(self):
        self.db.query(HardwarePrice).delete()
        self.db.commit()
        result = post_calculate(self.payload, self.db)
        self.assertEqual(result.alternatives, [])
        self.assertIsNone(result.upgrade_id)
        self.assertFalse(result.within_budget)
        self.assertIn('в пределах бюджета не найден', result.recommendation)

    def test_target_already_met_needs_no_upgrade(self):
        result = post_calculate(self.payload.model_copy(update={'target_fps': 60}), self.db)
        self.assertIsNone(result.upgrade_id)
        self.assertEqual(result.alternatives, [])
        self.assertTrue(result.target_reached)
        self.assertIn('уже достигает цели', result.recommendation)

    def test_upgrade_goal_is_central_fps_not_either_edge_of_the_range(self):
        reached = post_calculate(self.payload.model_copy(update={'target_fps':420}), self.db)
        self.assertGreaterEqual(reached.upgraded_fps, 420)
        self.assertLess(reached.upgraded_fps_outlook['minimum'], 420)
        self.assertTrue(reached.target_reached)
        self.assertTrue(all(card['target_reached'] == (card['fps'] >= 420) for card in reached.alternatives))
        missed = post_calculate(self.payload.model_copy(update={'target_fps':550}), self.db)
        self.assertFalse(missed.target_reached)
        self.assertGreaterEqual(missed.upgraded_fps_outlook['maximum'],550)
        self.assertIn('Цель 550 FPS не достигнута',missed.recommendation)

    def test_cs2_gpu_estimate_does_not_flatten_x3d_and_non_x3d_into_old_420_cap(self):
        result=post_calculate(self.payload,self.db)
        self.assertGreater(result.upgraded_fps,420)
        non_x3d=next(card for card in result.alternatives if card['id']==4)
        x3d=next(card for card in result.alternatives if card['id'] in (3,6))
        self.assertGreater(x3d['fps'],non_x3d['fps'])
        self.assertNotEqual(x3d['cpu_model_fps'],non_x3d['cpu_model_fps'])
        self.assertIn(x3d['fps_limited_by'], ('CPU','GPU'))
        self.assertEqual(result.upgraded_fps_outlook['method'],'benchmark_settings_estimate')
        self.assertIn('Medium',result.upgraded_fps_outlook['sources'][0]['settings'])
        self.assertIsNone(cs2_gpu_reference('GeForce RTX 3050 6GB',10000))

    def test_resale_ignores_old_avito_market_history(self):
        self.offer(1,'AMD Ryzen 5 5600X',7000,hardware_id=1,age=48)
        self.db.add(StoreOffer(id=2, source='dns', category='CPU', name='AMD Ryzen 7 5700X3D',
            price_rub=18000, url='https://www.dns-shop.ru/product/test/', condition='new',
            hardware_id=3, observed_at=self.now, origin='public_page', attributes='{}'))
        self.db.commit()
        result = post_calculate(self.payload.model_copy(update={
            'budget':12000, 'sell_mode':'budget_plus_sell', 'price_sources':['dns']}),self.db)
        self.assertEqual(result.current_component_price,0)
        self.assertEqual(result.total_budget,12000)
        self.assertEqual(result.resale_status,'unavailable')

    def test_resale_uses_median_of_three_recent_exact_local_listings(self):
        for ident, price in enumerate((6000, 7000, 8000), 1):
            self.db.add(User(id=ident,email=f'seller{ident}@example.test',name='Seller',password_hash='fixture'))
            self.db.add(Listing(id=ident,title='AMD Ryzen 5 5600X',condition='Б/У',price=str(price),
                contact='test',listing_type='sale',publication_status='active',hardware_id=1,
                created_at=self.now))
            self.db.add(ListingOwner(listing_id=ident,user_id=ident))
        self.db.commit()
        result = post_calculate(self.payload.model_copy(update={
            'budget':12000,'sell_mode':'budget_plus_sell','price_sources':['dns']}),self.db)
        self.assertEqual(result.resale_status,'estimated')
        self.assertEqual(result.current_component_price,7000)
        self.assertEqual(result.total_budget,19000)
        self.assertEqual(result.resale_price['average_method'],'median')
        self.assertEqual(result.resale_price['sample_count'],3)
        self.assertEqual(result.resale_price['price_window_days'],30)

    def test_resale_estimate_is_shown_after_results_without_increasing_cash_budget(self):
        for ident, price in enumerate((6000, 7000, 8000), 1):
            self.db.add(User(id=ident,email=f'postresult{ident}@example.test',name='Seller',password_hash='fixture'))
            self.db.add(Listing(id=ident,title='AMD Ryzen 5 5600X',condition='Б/У',price=str(price),
                contact='test',listing_type='sale',publication_status='active',hardware_id=1,
                created_at=self.now))
            self.db.add(ListingOwner(listing_id=ident,user_id=ident))
        self.db.commit()
        result=post_calculate(self.payload.model_copy(update={'budget':12000,'price_sources':['dns']}),self.db)
        self.assertEqual(result.mode,'budget_only')
        self.assertEqual(result.current_component_price,0)
        self.assertEqual(result.total_budget,12000)
        self.assertEqual(result.resale_price['price_origin'],'market_median')
        self.assertEqual(result.resale_price['avg_price'],7000)
        self.assertEqual(result.resale_price['min_price_rub'],6000)
        self.assertEqual(result.resale_price['max_price_rub'],8000)
        self.assertEqual(result.resale_price['sample_count'],3)

    def test_saved_used_price_prefills_resale_without_increasing_budget(self):
        self.db.add(HardwarePrice(hardware_id=1, source='avito_snapshot', price_rub=8050,
            market='used_ru', source_url='https://www.avito.ru/example',
            sample_count=3, observed_at=self.now))
        self.db.commit()
        result = post_calculate(self.payload.model_copy(update={'budget': 40000, 'price_sources': ['dns']}), self.db)
        self.assertEqual(result.resale_price['price_origin'], 'resale_snapshot')
        self.assertEqual(result.resale_price['avg_price'], 8050)
        self.assertFalse(result.resale_price['is_purchase_quote'])
        self.assertEqual(result.total_budget, 40000)

    def test_resale_requires_three_sellers_and_ignores_sold_ads(self):
        self.db.add(User(id=1,email='one@example.test',name='Seller',password_hash='fixture'))
        for ident, price in enumerate((6000, 7000, 8000), 1):
            self.db.add(Listing(id=ident,title='AMD Ryzen 5 5600X',condition='Б/У',price=str(price),
                contact='test',listing_type='sale',publication_status='active',hardware_id=1,
                created_at=self.now))
            self.db.add(ListingOwner(listing_id=ident,user_id=1))
        self.db.commit()
        payload = self.payload.model_copy(update={'budget':12000,'sell_mode':'budget_plus_sell'})
        self.assertEqual(post_calculate(payload,self.db).resale_status,'unavailable')
        for ident in (2,3):
            self.db.add(User(id=ident,email=f'other{ident}@example.test',name='Seller',password_hash='fixture'))
            self.db.get(ListingOwner,ident).user_id=ident
        self.db.get(Listing,3).publication_status='sold'
        self.db.commit()
        self.assertEqual(post_calculate(payload,self.db).resale_status,'unavailable')

    def test_manual_resale_value_is_counted_once_and_only_when_enabled(self):
        enabled=self.payload.model_copy(update={'budget':12000,'sell_mode':'budget_plus_sell','expected_sale_price':7000})
        result=post_calculate(enabled,self.db)
        self.assertEqual(result.total_budget,19000)
        self.assertEqual(result.resale_price['price_origin'],'manual')
        disabled=post_calculate(enabled.model_copy(update={'sell_mode':'budget_only'}),self.db)
        self.assertEqual(disabled.total_budget,12000)
        self.assertEqual(disabled.current_component_price,0)
        zero=post_calculate(enabled.model_copy(update={'expected_sale_price':0}),self.db)
        self.assertEqual(zero.total_budget,12000)

    def test_price_above_combined_budget_is_excluded(self):
        result=post_calculate(self.payload.model_copy(update={'budget':10000,'sell_mode':'budget_plus_sell','expected_sale_price':1000}),self.db)
        self.assertTrue(result.alternatives)
        self.assertTrue(all(0 < card['price'] <= 11000 for card in result.alternatives))

    def test_30000_budget_never_recommends_5090_with_missing_or_expensive_quote(self):
        from types import SimpleNamespace

        self.db.add(Hardware(id=20, type='GPU', name='GeForce RTX 5090',
                             raw_score=40000, normalized_score=95, vram=32))
        self.db.commit()
        payload = self.payload.model_copy(update={'game': 'Game outside legacy profiles',
                                                 'budget': 30000, 'target_fps': 120})

        def predict(cpu, gpu, game, settings, **kwargs):
            return {'average_fps': 150 if gpu.id == 20 else 60, 'limiting_component': 'GPU',
                    'technical_details': {}, 'result_type': 'estimated_system_fps'}

        expensive = SimpleNamespace(price_rub=250000, source='regard', market='retail_ru',
                                    source_url='https://www.regard.ru/product/1/fixture',
                                    observed_at=self.now)
        with patch('app.services.adaptive_fps.predict_adaptive_fps', side_effect=predict):
            for prices in ({}, {20: expensive}):
                with self.subTest(prices=bool(prices)), patch(
                        'app.api.calculate.upgrade_price_map', return_value=prices):
                    result = post_calculate(payload, self.db)
                    self.assertIsNone(result.upgrade_id)
                    self.assertIsNone(result.upgraded_fps)
                    self.assertEqual(result.alternatives, [])
                    self.assertIn('в пределах бюджета', result.recommendation)

    def test_upgrade_queries_cover_cpu_gpu_and_replacements_before_browser_fallback(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)))
        calls=[]
        clock=[100.0]
        def search(db, request):
            calls.append((request.method,request.hardware_id,request._deadline))
            clock[0]=min(clock[0]+2,request._deadline)
            return {'offers':[], 'sources':[{'source':source,'status':'unavailable','message':'no cards'}
                                           for source in request.sources]}
        with patch('time.monotonic',side_effect=lambda:clock[0]),patch.object(settings,'offers_browser_enabled',True):
            refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],145,search,
                                   ['avito','regard'],GameName.CS2,CalcMode.MODE_1080P_LOW)
        first_browser=next(index for index,call in enumerate(calls) if call[0]!='http')
        direct_ids={call[1] for call in calls[:first_browser]}
        self.assertTrue({1,2}.issubset(direct_ids))
        self.assertTrue(direct_ids.intersection({3,4,6}))
        self.assertTrue(all(call[0]=='http' for call in calls[:first_browser]))
        self.assertLessEqual(max(call[2] for call in calls),145)

    def test_newer_expensive_quote_does_not_hide_a_cheaper_current_retail_offer(self):
        for ident,source,price,age in [(101,'regard',15000,1),(102,'dns',41000,0)]:
            self.db.add(StoreOffer(id=ident,source=source,category='GPU',name='GeForce RTX 5060',
                price_rub=price,hardware_id=2,url=f'https://www.{"regard.ru/product" if source=="regard" else "dns-shop.ru/product"}/{ident}/gpu',
                condition='new',observed_at=self.now-timedelta(hours=age),origin='public_page',attributes='{}'))
        self.db.commit()
        self.assertEqual(upgrade_price_map(self.db,['regard','dns'])[2].price_rub,15000)

    def test_cs2_search_includes_x3d_instead_of_only_nearby_multicore_scores(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)))
        candidates, limiting=upgrade_search_candidates(hardware,hardware[0],hardware[1],
            GameName.CS2,CalcMode.MODE_1080P_LOW,550,'DDR4',2)
        self.assertEqual(limiting.id,1)
        self.assertTrue({3,6}.issubset({item.id for item in candidates}))
        self.assertNotIn(5,{item.id for item in candidates})

    def test_duplicate_catalog_row_for_current_cpu_is_not_an_upgrade(self):
        from sqlalchemy import select
        self.db.add(Hardware(id=7,type='CPU',name='AMD Ryzen 5 5600X',raw_score=24000,
                             normalized_score=52,socket='AM4'))
        self.db.commit()
        hardware=list(self.db.scalars(select(Hardware)))
        candidates,limiting=upgrade_search_candidates(hardware,hardware[0],hardware[1],
            GameName.CS2,CalcMode.MODE_1080P_LOW,600,'DDR4',2)
        self.assertEqual(limiting.id,1)
        self.assertNotIn(7,{item.id for item in candidates})
        self.assertEqual(sum(item.name=='AMD Ryzen 5 5600X' for item in candidates),1)
        result=post_calculate(self.payload,self.db)
        self.assertFalse(any(option['name']=='AMD Ryzen 5 5600X' for option in result.alternatives))

    def test_ram_context_does_not_change_upgrade_fps_ranking(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)))
        ddr4,_=upgrade_search_candidates(hardware,hardware[0],hardware[1],
            GameName.CS2,CalcMode.MODE_1080P_LOW,550,'DDR4',2)
        ddr5,_=upgrade_search_candidates(hardware,hardware[0],hardware[1],
            GameName.CS2,CalcMode.MODE_1080P_LOW,550,'DDR5',1)
        self.assertEqual([item.id for item in ddr4],[item.id for item in ddr5])

    def test_retail_price_does_not_cancel_avito_replacement_search(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)));calls=[]
        def search(db,request):
            calls.append(request)
            if request.method=='http':
                return {'offers':[{'source':'regard'}], 'sources':[{'source':'regard','status':'public_page','message':'OK'}]}
            return {'offers':[], 'sources':[{'source':'avito','status':'unavailable','message':'HTTP 403'}]}
        import time
        with patch.object(settings,'offers_browser_enabled',True):
            refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],time.monotonic()+30,
                search,['avito','regard'],GameName.CS2,CalcMode.MODE_1080P_LOW,target_fps=550)
        browser=[request for request in calls if request.method=='browser']
        self.assertTrue(browser)
        self.assertIn(browser[0].hardware_id,(3,6))
        self.assertEqual(browser[0].sources,['avito'])

    def test_real_batch_search_attempts_all_selected_stores(self):
        from sqlalchemy import select
        from app.services.offers import search_offers
        hardware=list(self.db.scalars(select(Hardware)))
        seen=[]
        def collect(source,request,*args):
            seen.append((source,request.hardware_id))
            return source, [], 'unavailable', 'HTTP 403', {}
        import time
        with patch.object(settings,'offers_browser_enabled',False),patch(
                'app.services.offers.collect_source',side_effect=collect):
            statuses=refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],time.monotonic()+30,
                search_offers,['avito','regard','kns','dns','ozon'],GameName.CS2,CalcMode.MODE_1080P_LOW,target_fps=550)
        self.assertEqual({source for source,_ in seen},{'avito','regard','kns','dns','ozon'})
        self.assertTrue({('avito',3),('avito',6)}.issubset(set(seen)))
        self.assertTrue(any(row['source']=='avito' and 'X3D' in row['model'] for row in statuses))

    def test_gpu_resale_refresh_searches_gpu_first_when_gpu_is_limiting(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)));calls=[]
        def search(db,request):
            calls.append(request)
            return {'offers':[], 'sources':[{'source':source,'status':'unavailable','message':'No offers'}
                for source in request.sources]}
        import time
        with patch.object(settings,'offers_browser_enabled',True):
            refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],time.monotonic()+30,
                search,['avito'],GameName.RDR2,CalcMode.MODE_1440P_HIGH,resale_fallback=True)
        self.assertEqual(next(request for request in calls if request.method=='browser').hardware_id,2)

    def test_avito_http_denial_uses_search_engines_without_repeating_blocked_search_page(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)));calls=[]
        def search(db,request):
            calls.append(request)
            return {'offers':[], 'sources':[{'source':'avito','status':'unavailable',
                'method':request.method,'message':'HTTP 403'}]}
        import time
        with patch.object(settings,'offers_browser_enabled',True):
            refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],time.monotonic()+30,
                search,['avito'],GameName.CS2,CalcMode.MODE_1080P_LOW,resale_fallback=True)
        fallback=[request for request in calls if request.method!='http']
        self.assertEqual(len(fallback),1)
        self.assertEqual(fallback[0].method,'discovery')

    def test_browser_launch_failure_does_not_repeat_for_every_model_and_store(self):
        from sqlalchemy import select
        hardware=list(self.db.scalars(select(Hardware)));calls=[]
        def search(db,request):
            calls.append(request)
            return {'offers':[], 'sources':[{'source':source,'status':'unavailable',
                'message':'Не удалось запустить Chromium'} for source in request.sources]}
        import time
        with patch.object(settings,'offers_browser_enabled',True):
            refresh_upgrade_prices(self.db,hardware,hardware[0],hardware[1],time.monotonic()+30,
                search,['avito','regard','kns'],GameName.CS2,CalcMode.MODE_1080P_LOW)
        self.assertEqual(len([request for request in calls if request.method!='http']),1)

    def test_unknown_x3d_price_is_excluded_from_budgeted_options(self):
        self.db.query(HardwarePrice).filter(HardwarePrice.hardware_id.in_([3,6])).delete()
        self.db.commit()
        result=post_calculate(self.payload,self.db)
        self.assertEqual(result.upgrade_id,4)
        self.assertFalse(any('X3D' in item['name'] and item['price'] is None for item in result.alternatives))

    def test_search_summary_does_not_claim_cached_avito_price_was_updated(self):
        from types import SimpleNamespace
        quote=SimpleNamespace(source='avito',price_rub=7000,observed_at=self.now-timedelta(days=1))
        summary=upgrade_search_summary([{'source':'avito','status':'unavailable','message':'HTTP 403',
            'model':'AMD Ryzen 5 5600X'}],{}, {1:quote},['avito','dns'],self.now,{1:'AMD Ryzen 5 5600X'})
        self.assertEqual(summary[0]['status'],'cached')
        self.assertEqual(summary[0]['fresh_quotes'],0)
        self.assertEqual(summary[0]['last_error'],'HTTP 403')
        self.assertEqual(summary[1]['status'],'not_attempted')


if __name__ == '__main__':
    unittest.main()
