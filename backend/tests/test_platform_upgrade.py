import sys
import unittest
import json
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.base import Base
from app.db.models import Hardware, HardwarePrice, StoreOffer
from app.api.calculate import post_calculate
from app.schemas.calculate import CalculateRequest
from app.services.calculator import meaningful_upgrade
from app.services.performance import cpu_capacity


class PlatformUpgradeTests(unittest.TestCase):
    def test_graphics_upgrade_can_replace_only_gpu_and_power_supply(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.services.upgrade_platforms import platform_choices

        old_cpu, old_gpu = (self.db.get(Hardware, item) for item in (1, 3))
        new_gpu = Hardware(id=5, type='GPU', name='GeForce RTX 4060', raw_score=19500, normalized_score=50, vram=8)
        self.db.add(new_gpu)
        installed = self.db.get(StoreOffer, 12)
        installed.category = 'psu'
        self.db.commit()
        supply = SimpleNamespace(id=30, category='psu', name='Test PSU', price_rub=5000,
                                 condition='new', source='regard', url='https://www.regard.ru/psu-test',
                                 observed_at=datetime.utcnow(), origin='feed', attributes='{}', hardware_id=None)
        quote = SimpleNamespace(price_rub=20000, market='retail_ru', source='regard',
                                observed_at=datetime.utcnow(), source_url='https://www.regard.ru/gpu-test',
                                offer_id=99, sample_count=1)
        request = CalculateRequest(**{**self.payload, 'budget': 25000, 'current_psu_offer_id': 12})
        with patch('app.services.technical_evidence.psu_status',
                   side_effect=lambda row, *_: {'status': 'compatible' if row.id == supply.id else 'incompatible'}):
            options = platform_choices(request, self.db, [], {new_gpu.id: quote}, old_cpu, old_gpu, 45, 25000,
                                       lambda _: {'average_fps': 70}, replacement_gpu=new_gpu, market_rows=[supply])
        self.assertEqual(options[0]['platform_selection']['cpu_id'], old_cpu.id)
        self.assertEqual(options[0]['price'], 25000)
        self.assertEqual([item['type'] for item in options[0]['parts']], ['GPU', 'psu'])

    def setUp(self):
        self.engine=create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.db=Session(self.engine)
        for ident,kind,name,score,socket in (
            (1,'CPU','AMD FX-6100 Six-Core',3709,'AM3+'),
            (2,'CPU','AMD FX-6120 Six-Core',3849,'AM3+'),
            (3,'GPU','GeForce GTX 1050 Ti',6368,None),
            (4,'CPU','AMD Ryzen 5 3600',17800,'AM4')):
            self.db.add(Hardware(id=ident,type=kind,name=name,raw_score=score,normalized_score=30,socket=socket))
        self.db.add(HardwarePrice(hardware_id=4,source='avito_snapshot',price_rub=4500,market='used_ru',
            source_url='https://www.avito.ru/cpu',observed_at=datetime.utcnow(),sample_count=3))
        for ident,category,name,price,condition in (
            (10,'motherboard','MSI A520M-A PRO DDR4 AM4',3000,'used'),
            (11,'memory','DDR4 16GB 2x8GB',1500,'used'),
            (12,'cooler','DeepCool AG300',1000,'new')):
            self.db.add(StoreOffer(id=ident,source='avito',category=category,name=name,price_rub=price,
                url=f'https://www.avito.ru/item_{ident}',condition=condition,observed_at=datetime.utcnow(),origin='feed',attributes='{}'))
        self.db.commit()
        self.payload={'cpu_id':1,'gpu_id':3,'game':'CS2','mode':'1080p_low','budget':10000,
                      'target_fps':180,'price_sources':['avito'],
                      'ram_manual':{'type':'DDR3','capacity_gb':8}}

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_incompatible_known_psu_blocks_standalone_replacement(self):
        from fastapi import HTTPException
        from unittest.mock import patch

        self.db.get(StoreOffer, 12).category = 'psu'
        self.db.commit()
        request = CalculateRequest(**{**self.payload, 'current_psu_offer_id': 12,
                                      'selected_upgrade_id': 4})
        with patch('app.services.technical_evidence.psu_status', return_value={'status': 'incompatible'}):
            with self.assertRaises(HTTPException) as caught:
                post_calculate(request, self.db)
        self.assertIn('блок питания', caught.exception.detail)

    def test_case_blocks_an_oversized_board_even_without_gpu_or_psu_dimensions(self):
        self.db.add(StoreOffer(id=30, source='avito', category='case', name='Fixture case',
            price_rub=3000, url='https://www.avito.ru/item_30', condition='used',
            observed_at=datetime.utcnow(), origin='feed',
            attributes=json.dumps({'board_formats': ['Mini-ITX']})))
        board = self.db.get(StoreOffer, 10)
        board.attributes = json.dumps({'form_factor': 'mATX'})
        self.db.commit()
        payload = {**self.payload, 'budget': None, 'current_memory_offer_id': 11,
                   'current_cooler_offer_id': 12}
        baseline = post_calculate(CalculateRequest(**payload), self.db)
        self.assertTrue(any(item.get('kind') == 'platform' for item in baseline.alternatives))
        request = CalculateRequest(**payload, current_case_offer_id=30)
        result = post_calculate(request, self.db)
        self.assertFalse(any(item.get('kind') == 'platform' for item in result.alternatives))

    def test_selected_gpu_must_fit_the_existing_case(self):
        from fastapi import HTTPException
        from types import SimpleNamespace
        from unittest.mock import patch

        self.db.add(Hardware(id=5, type='GPU', name='GeForce RTX 4070', raw_score=27000, normalized_score=80))
        for ident, category, name, specs in (
                (30, 'case', 'Корпус Fixture', {'max_gpu_length_mm': 240}),
                (31, 'GPU', 'GeForce RTX 4070', {'length_mm': 300})):
            self.db.add(StoreOffer(id=ident, source='avito', category=category, name=name,
                price_rub=35000, url=f'https://www.avito.ru/item_{ident}', condition='used',
                observed_at=datetime.utcnow(), origin='feed', attributes=json.dumps(specs)))
        self.db.commit()
        request = CalculateRequest(**{**self.payload, 'current_case_offer_id': 30, 'selected_upgrade_id': 5})
        with patch('app.api.calculate.upgrade_price_map', return_value={5: SimpleNamespace(offer_id=31)}):
            with self.assertRaises(HTTPException) as caught:
                post_calculate(request, self.db)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn('не помещается', caught.exception.detail)

    def test_compatible_installed_memory_and_cooler_are_not_bought_twice(self):
        request=CalculateRequest(**{**self.payload,'budget':None,
            'current_memory_offer_id':11,'current_cooler_offer_id':12})
        result=post_calculate(request,self.db)
        choice=next(item for item in result.alternatives if item.get('kind')=='platform')
        self.assertEqual({part['type'] for part in choice['parts']},{'CPU','motherboard'})
        self.assertEqual(choice['price'],7500)
        replay=post_calculate(CalculateRequest(**{**self.payload,'budget':None,
            'current_memory_offer_id':11,'current_cooler_offer_id':12,
            'selected_platform':choice['platform_selection']}),self.db)
        self.assertEqual(replay.avg_price,7500)
        self.assertEqual({part['type'] for part in replay.upgrade_parts},{'CPU','motherboard'})

    def test_cpu_only_package_keeps_documented_board_memory_and_cooler(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from app.services.upgrade_platforms import platform_choices
        old_cpu=self.db.get(Hardware,1)
        old_cpu.socket='AM4'
        old_cpu.name='AMD Ryzen 5 2600'
        self.db.commit()
        request=CalculateRequest(**{**self.payload,'budget':None,
            'current_motherboard_offer_id':10,'current_memory_offer_id':11,
            'current_cooler_offer_id':12})
        prices={4:SimpleNamespace(price_rub=4500,observed_at=datetime.utcnow(),market='used_ru')}
        with patch('app.services.upgrade_platforms.public_price',return_value={'is_purchase_quote':True}):
            options=platform_choices(request,self.db,[self.db.get(Hardware,4)],prices,
                old_cpu,self.db.get(Hardware,3),45,0,predictor=lambda _: {'average_fps':90})
        self.assertEqual([part['type'] for part in options[0]['parts']],['CPU'])
        self.assertEqual(options[0]['price'],4500)
        self.assertTrue({'motherboard','memory','cooler','GPU'}.issubset(
            {part['type'] for part in options[0]['retained_parts']}))

    def test_cpu_gpu_package_retains_compatible_existing_platform(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from app.services.upgrade_platforms import platform_choices
        old_cpu=self.db.get(Hardware,1)
        old_cpu.socket='AM4'
        old_cpu.name='AMD Ryzen 5 2600'
        self.db.commit()
        request=CalculateRequest(**{**self.payload,'budget':None,
            'current_motherboard_offer_id':10,'current_memory_offer_id':11,
            'current_cooler_offer_id':12})
        prices={4:SimpleNamespace(price_rub=4500,observed_at=datetime.utcnow(),market='used_ru'),
                44:SimpleNamespace(price_rub=20000)}
        new_gpu=SimpleNamespace(id=44,name='GeForce RTX 4060')
        with patch('app.services.upgrade_platforms.public_price',return_value={'is_purchase_quote':True}):
            options=platform_choices(request,self.db,[self.db.get(Hardware,4)],prices,
                old_cpu,self.db.get(Hardware,3),45,0,
                predictor=lambda _: {'average_fps':100},replacement_gpu=new_gpu)
        self.assertEqual({part['type'] for part in options[0]['parts']},{'CPU','GPU'})
        self.assertEqual(options[0]['price'],24500)
        self.assertIsNone(options[0]['platform_selection']['motherboard_offer_id'])
        self.assertTrue({'motherboard','memory','cooler'}.issubset(
            {part['type'] for part in options[0]['retained_parts']}))

    def test_selected_retained_memory_is_rechecked_after_model_change(self):
        from fastapi import HTTPException
        payload={**self.payload,'budget':None,'current_memory_offer_id':11}
        result=post_calculate(CalculateRequest(**payload),self.db)
        choice=next(item for item in result.alternatives if item.get('kind')=='platform')
        self.db.get(StoreOffer,11).name='DDR5 32GB 2x16GB'
        self.db.commit()
        with self.assertRaises(HTTPException) as error:
            post_calculate(CalculateRequest(**{**payload,'selected_platform':choice['platform_selection']}),self.db)
        self.assertEqual(error.exception.status_code,400)

    def test_documented_compatible_current_cooler_is_retained(self):
        request=CalculateRequest(**{**self.payload,'current_cooler_offer_id':12,'budget':None})
        result=post_calculate(request,self.db)
        platforms=[item for item in result.alternatives if item.get('kind')=='platform']
        self.assertTrue(platforms)
        choice=platforms[0]
        self.assertNotIn('cooler',[item['type'] for item in choice['parts']])
        self.assertIn('cooler',[item['type'] for item in choice['retained_parts']])
        self.assertIsNone(choice['platform_selection']['cooler_offer_id'])
        self.assertEqual(choice['price'],9000)
        replay=post_calculate(CalculateRequest(**{**self.payload,'budget':None,
            'current_cooler_offer_id':12,'selected_platform':choice['platform_selection']}),self.db)
        self.assertNotIn('cooler',[item['type'] for item in replay.upgrade_parts])
        self.assertEqual(replay.avg_price,9000)

    def test_insufficient_psu_requires_priced_compatible_replacement(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.services.upgrade_platforms import platform_choices
        old_cpu, old_gpu, new_cpu = (self.db.get(Hardware, ident) for ident in (1, 3, 4))
        for ident in (30, 31):
            self.db.add(StoreOffer(id=ident, source='avito', category='psu', name=f'Fixture PSU {ident}',
                price_rub=2000, url=f'https://www.avito.ru/psu_{ident}', condition='new',
                observed_at=datetime.utcnow(), origin='feed', attributes='{}'))
        self.db.commit()
        rows=list(self.db.query(StoreOffer))
        request=CalculateRequest(**{**self.payload, 'budget':None, 'current_psu_offer_id':30})
        prices={4:SimpleNamespace(price_rub=4500,observed_at=datetime.utcnow(),market='used_ru')}
        def power(row, *args):
            return {'status':'incompatible' if row.id==30 else 'compatible'}
        with patch('app.services.upgrade_platforms.upgrade_market_rows',return_value=rows), patch(
                'app.services.technical_evidence.psu_status',side_effect=power), patch(
                'app.services.upgrade_platforms.public_price',return_value={'is_purchase_quote':True}):
            options=platform_choices(request,self.db,[new_cpu],prices,old_cpu,old_gpu,45,0,
                                     predictor=lambda _: {'average_fps':90})
        self.assertEqual(options[0]['platform_selection']['psu_offer_id'],31)
        self.assertEqual(options[0]['price'],12000)
        self.assertEqual(options[0]['parts'][-1]['type'],'psu')
        self.assertEqual(options[0]['compatibility_checks']['power']['status'],'compatible')
        self.assertEqual(options[0]['compatibility_status'],'unknown')
        self.assertNotIn('psu',[part['type'] for part in options[0]['retained_parts']])
        self.assertIn('GPU',[part['type'] for part in options[0]['retained_parts']])

    def test_combined_package_revalidates_gpu_and_full_budget(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.services.upgrade_platforms import platform_choices

        old_cpu, old_gpu, new_cpu = (self.db.get(Hardware, ident) for ident in (1, 3, 4))
        new_gpu = SimpleNamespace(id=44, name='GeForce RTX 4060')
        prices = {
            4: SimpleNamespace(price_rub=4500, observed_at=datetime.utcnow(), market='used_ru'),
            44: SimpleNamespace(price_rub=20000),
        }
        request = CalculateRequest(**{**self.payload, 'budget': 25000})
        with patch('app.services.upgrade_platforms.public_price', return_value={'is_purchase_quote': True}):
            options = platform_choices(request, self.db, [new_cpu], prices, old_cpu, old_gpu,
                                       45, 25000, predictor=lambda _: {'average_fps': 90},
                                       replacement_gpu=new_gpu)
            self.assertEqual(len(options), 1)
            choice = options[0]
            self.assertEqual(choice['price'], 30000)
            self.assertEqual(choice['budget_shortfall'], 5000)
            self.assertEqual(choice['platform_selection']['gpu_id'], 44)
            self.assertEqual(choice['parts'][-1]['type'], 'GPU')
            selected = CalculateRequest(**{**self.payload, 'budget': None,
                                           'selected_platform': choice['platform_selection']})
            self.assertEqual(platform_choices(selected, self.db, [new_cpu], prices, old_cpu, old_gpu,
                                              45, 0, predictor=lambda _: {'average_fps': 90}), [])
            replay = platform_choices(selected, self.db, [new_cpu], prices, old_cpu, old_gpu,
                                      45, 0, predictor=lambda _: {'average_fps': 90},
                                      replacement_gpu=new_gpu)
            self.assertTrue(replay[0]['selection_allowed'])

    def test_repeated_platform_reference_with_unknown_resale_does_not_crash(self):
        from unittest.mock import patch
        from app.services.upgrade_platforms import platform_choices
        def repeated(*args,**kwargs):
            choices=platform_choices(*args,**kwargs)
            return choices+choices
        with patch('app.api.calculate.platform_choices',side_effect=repeated):
            result=post_calculate(CalculateRequest(**{**self.payload,'budget':8000,'sell_mode':'budget_plus_sell'}),self.db)
        self.assertEqual(result.resale_status,'unavailable')
        keys=[item['key'] for item in result.alternatives]
        self.assertEqual(len(keys),len(set(keys)))

    def test_40k_cyberpunk_platform_ranks_all_cpus_with_displayed_model_before_truncation(self):
        from unittest.mock import patch
        self.db.get(Hardware,1).name='Intel Pentium G620'
        self.db.get(Hardware,1).socket='LGA1155'
        self.db.get(Hardware,3).name='GeForce RTX 3070 Ti'
        self.db.get(Hardware,3).raw_score=23000
        self.db.get(Hardware,4).name='AMD Ryzen 5 4500'
        for ident,name,score,price in [(5,'AMD Ryzen 3 3200G',7000,4000),
                                       (6,'AMD Ryzen 5 3400G',9000,5000),
                                       (7,'AMD Ryzen 5 5600',21500,10000)]:
            self.db.add(Hardware(id=ident,type='CPU',name=name,raw_score=score,normalized_score=50,socket='AM4'))
            self.db.add(HardwarePrice(hardware_id=ident,source='avito_snapshot',price_rub=price,
                market='used_ru',source_url=f'https://www.avito.ru/cpu_{ident}',observed_at=datetime.utcnow(),sample_count=3))
        self.db.commit()
        def predict(cpu,gpu,game,settings,**kwargs):
            return {'average_fps':{1:10,4:57,5:54,6:57,7:85}[cpu.id],
                    'technical_details':{},'result_type':'estimated_system_fps','limiting_component':'CPU'}
        with patch('app.services.adaptive_fps.predict_adaptive_fps',side_effect=predict):
            result=post_calculate(CalculateRequest(**{**self.payload,'game':'Cyberpunk 2077','mode':'1440p_high','budget':40000,'target_fps':60}),self.db)
        self.assertEqual(result.upgrade_name,'AMD Ryzen 5 5600')
        self.assertLessEqual(result.avg_price,40000)
        self.assertEqual(result.alternatives[0]['id'],7)
        self.assertEqual(result.alternatives[0]['fps'],85)

    def test_platform_sale_pays_for_package_without_increasing_single_component_budget(self):
        payload={**self.payload,'budget':5000,'expected_platform_sale_price':5000}
        result=post_calculate(CalculateRequest(**payload),self.db)
        self.assertTrue(any(item.get('kind')=='platform' and item['selection_allowed'] for item in result.alternatives))
        self.assertEqual(result.upgrade_kind,'platform')
        self.assertEqual(result.total_budget,10000)
        self.assertEqual(result.current_component_price,5000)

    def test_over_budget_platform_becomes_selectable_after_its_sale_is_entered(self):
        payload = {**self.payload, 'budget': 9000, 'sell_mode': 'budget_plus_sell'}
        before = post_calculate(CalculateRequest(**payload), self.db)
        self.assertFalse(any(item['kind'] == 'platform' for item in before.alternatives))

        payload['expected_platform_sale_price'] = 1000
        after = post_calculate(CalculateRequest(**payload), self.db)
        card = next(item for item in after.alternatives if item['kind'] == 'platform')
        self.assertTrue(card['selection_allowed'])
        self.assertEqual(card['resale_status'], 'manual')
        self.assertEqual(card['net_cost'], 9000)
        self.assertIsNone(after.resale_notice)
        chosen = post_calculate(CalculateRequest(**payload, selected_platform=card['platform_selection']), self.db)
        self.assertTrue(chosen.within_budget)
        self.assertEqual(chosen.upgrade_kind, 'platform')
        self.assertEqual(chosen.total_budget, 10000)

    def test_platform_sale_preserves_unlimited_budget(self):
        result=post_calculate(CalculateRequest(**{**self.payload,'budget':None,'sell_mode':'budget_plus_sell','expected_platform_sale_price':1000}),self.db)
        self.assertTrue(any(item.get('kind')=='platform' and item['selection_allowed'] for item in result.alternatives))

    def test_universal_game_can_select_complete_platform_with_package_sale(self):
        from unittest.mock import patch
        def predict(cpu, gpu, game, settings, **kwargs):
            return {'average_fps':40 if cpu.id==1 else 100,'limiting_component':'CPU',
                    'technical_details':{},'result_type':'estimated_system_fps','model_version':'test'}
        payload={**self.payload,'game':'Platform fixture game','budget':5000,'expected_platform_sale_price':5000}
        with patch('app.services.adaptive_fps.predict_adaptive_fps',side_effect=predict):
            result=post_calculate(CalculateRequest(**payload),self.db)
            package=next(item for item in result.alternatives if item.get('kind')=='platform')
            selected=post_calculate(CalculateRequest(**payload,selected_platform=package['platform_selection']),self.db)
        self.assertEqual(selected.upgrade_kind,'platform')
        self.assertEqual(selected.avg_price,10000)
        self.assertEqual(selected.total_budget,10000)
        self.assertEqual(len(selected.upgrade_parts),4)
        self.assertEqual(selected.fps_result['after']['average_fps'],100)

    def test_tiny_fx_sidegrade_is_rejected_and_old_cpu_is_not_boosted_by_curve(self):
        self.db.query(StoreOffer).delete()
        self.db.query(HardwarePrice).delete()
        self.db.commit()
        request=CalculateRequest(**self.payload)
        result=post_calculate(request,self.db)
        self.assertIsNone(result.upgrade_id)
        self.assertFalse(any(card.get('id')==2 for card in result.alternatives))
        self.assertFalse(meaningful_upgrade(139,141))
        self.assertLess(cpu_capacity(3709,'AMD FX-6100 Six-Core',request.game,request.mode),80)

    def test_platform_includes_all_four_prices_retains_gpu_and_does_not_promise_target(self):
        result=post_calculate(CalculateRequest(**self.payload),self.db)
        self.assertEqual(result.upgrade_kind,'platform')
        self.assertEqual(result.upgrade_id,4)
        self.assertEqual(result.avg_price,10000)
        self.assertEqual({part['type'] for part in result.upgrade_parts},{'CPU','motherboard','memory','cooler'})
        self.assertEqual(result.avg_price,sum(part['price'] for part in result.upgrade_parts))
        self.assertGreater(result.upgraded_fps,result.current_fps)
        self.assertFalse(result.target_reached)
        self.assertTrue(result.within_budget)
        self.assertIn('GeForce GTX 1050 Ti',' '.join(result.compatibility_notes))
        self.assertIn('плата',result.recommendation)

    def test_selected_platform_is_recalculated_and_missing_or_wrong_offer_is_rejected(self):
        first=post_calculate(CalculateRequest(**self.payload),self.db)
        choice=next(card for card in first.alternatives if card['kind']=='platform')
        request=CalculateRequest(**{**self.payload,'selected_platform':choice['platform_selection']})
        again=post_calculate(request,self.db)
        self.assertEqual(again.upgrade_parts,first.upgrade_parts)
        self.db.get(StoreOffer,10).price_rub=9000
        self.db.commit()
        from fastapi import HTTPException
        with self.assertRaises(HTTPException): post_calculate(request,self.db)

    def test_missing_cooler_prevents_a_fake_complete_package(self):
        self.db.delete(self.db.get(StoreOffer,12))
        self.db.commit()
        result=post_calculate(CalculateRequest(**self.payload),self.db)
        self.assertNotEqual(result.upgrade_kind,'platform')
        self.assertFalse(any(card.get('kind')=='platform' for card in result.alternatives))

    def test_no_affordable_platform_is_excluded(self):
        result=post_calculate(CalculateRequest(**{**self.payload,'budget':8000}),self.db)
        self.assertIsNone(result.upgrade_id)
        self.assertFalse(any(card['kind'] == 'platform' for card in result.alternatives))

    def test_no_distant_budget_fallback(self):
        self.db.get(StoreOffer, 11).price_rub = 100000
        self.db.commit()
        result = post_calculate(CalculateRequest(**{**self.payload, 'budget': 30000}), self.db)
        self.assertIsNone(result.upgrade_id)
        self.assertFalse(any(card.get('kind') == 'platform' for card in result.alternatives))

    def test_am5_with_existing_gpu_is_an_optional_budgeted_platform_switch(self):
        from types import SimpleNamespace
        from app.services.upgrade_platforms import platform_choices, rational_platform_options

        cpu = Hardware(id=31, type='CPU', name='AMD Ryzen 5 7500F', raw_score=26000,
                       normalized_score=65, socket='AM5')
        self.db.add(cpu)
        board = self.db.get(StoreOffer, 10)
        board.name = 'MSI PRO B650M-B DDR5'
        ram = self.db.get(StoreOffer, 11)
        ram.name = 'DDR5 32GB 2x16GB'
        self.db.commit()
        request = CalculateRequest(**{**self.payload, 'budget': 30000, 'ram_manual': None})
        prices = {31: SimpleNamespace(price_rub=13000, observed_at=datetime.utcnow(), market='used_ru',
                                      source='avito_snapshot', source_url='https://www.avito.ru/example')}
        choices = platform_choices(request, self.db, [cpu], prices, self.db.get(Hardware, 1),
                                   self.db.get(Hardware, 3), 60, 30000,
                                   predictor=lambda _: {'average_fps': 60})
        choice, = choices
        self.assertTrue(choice['platform_only'])
        self.assertTrue(choice['selection_allowed'])
        self.assertLessEqual(choice['price'], 30000)
        self.assertNotIn('GPU', {part['type'] for part in choice['parts']})
        self.assertEqual(rational_platform_options(choices, 180), [])
        self.assertEqual(platform_choices(request, self.db, [cpu], prices, self.db.get(Hardware, 1),
                         self.db.get(Hardware, 3), 60, 14000,
                         predictor=lambda _: {'average_fps': 60}), [])

    def test_platform_selection_and_all_prices_survive_server_save(self):
        from app.api.account import save_build
        from app.db.models import User, SavedBuild
        result=post_calculate(CalculateRequest(**self.payload),self.db)
        choice=next(card for card in result.alternatives if card['kind']=='platform')
        request=CalculateRequest(**{**self.payload,'selected_platform':choice['platform_selection']})
        user=User(id=1,email='platform@example.test',name='Test',password_hash='fixture')
        self.db.add(user)
        self.db.commit()
        saved=save_build(request,self.db,user)
        data=json.loads(self.db.get(SavedBuild,saved['id']).data)
        self.assertEqual(data['config']['selected_platform'],choice['platform_selection'])
        self.assertEqual(data['result']['upgrade_kind'],'platform')
        self.assertEqual(len(data['result']['upgrade_parts']),4)
        self.assertEqual(data['result']['avg_price'],10000)

    def test_observed_cooler_price_is_preferred_over_unverified_search_mismatch(self):
        self.db.get(StoreOffer,12).origin='product_page'
        self.db.add(StoreOffer(id=13,source='avito',category='cooler',name='DeepCool AG300',
            price_rub=400,url='https://www.avito.ru/item_13',condition='new',observed_at=datetime.utcnow(),
            origin='public_page',attributes='{}'))
        self.db.commit()
        result=post_calculate(CalculateRequest(**self.payload),self.db)
        cooler=next(part for part in result.upgrade_parts if part['type']=='cooler')
        self.assertEqual(cooler['price'],1000)

    def test_avito_ads_do_not_inflate_fx_resale_budget(self):
        for ident,price,name in ((20,500,'Процессор AMD FX-6100 AM3+'),
                                 (21,600,'AMD FX 6100'),(22,700,'AMD FX6100 Six-Core')):
            self.db.add(StoreOffer(id=ident,source='avito',category='CPU',name=name,price_rub=price,
                url=f'https://www.avito.ru/item_{ident}',condition='used',observed_at=datetime.utcnow(),
                origin='public_page',attributes='{}',hardware_id=None))
        self.db.add(StoreOffer(id=23,source='avito',category='CPU',name='AMD FX-6100 донор',price_rub=400,
            url='https://www.avito.ru/item_23',condition='used',observed_at=datetime.utcnow(),origin='public_page',attributes='{}'))
        self.db.commit()
        result=post_calculate(CalculateRequest(**{**self.payload,'budget':9500,'sell_mode':'budget_plus_sell'}),self.db)
        self.assertEqual(result.resale_status,'unavailable')
        self.assertEqual(result.current_component_price,0)
        self.assertEqual(result.total_budget,9500)
        self.assertFalse(result.within_budget)

    def test_missing_automatic_resale_is_unknown_not_zero_or_over_budget_verdict(self):
        result=post_calculate(CalculateRequest(**{**self.payload,'budget':8000,'sell_mode':'budget_plus_sell'}),self.db)
        self.assertEqual(result.resale_status,'unavailable')
        self.assertIn('пока неизвестна',result.resale_notice)
        self.assertEqual(result.alternatives, [])
        self.assertIsNone(result.upgrade_id)

    def test_fx_refresh_uses_short_exact_model_name(self):
        from unittest.mock import patch
        from app.services.upgrade_prices import refresh_avito
        from app.core.config import settings
        import time
        queries=[]
        def search(db,payload):
            queries.append(payload.query)
            return {'sources':[{'source':'avito','status':'unavailable'}]}
        with patch('app.services.store_providers.source_blocked',return_value=False),patch.object(settings,'offers_browser_enabled',False):
            refresh_avito(self.db,[],self.db.get(Hardware,1),self.db.get(Hardware,3),time.monotonic()+1,search)
        self.assertEqual(queries,['AMD FX-6100'])

    def test_real_low_prices_for_legacy_cpu_are_not_lost_to_generic_300_ruble_floor(self):
        for ident,price in ((20,100),(21,200),(22,300)):
            self.db.add(StoreOffer(id=ident,source='avito',category='CPU',name='Процессор AMD FX-6100',price_rub=price,
                url=f'https://www.avito.ru/item_{ident}',condition='used',observed_at=datetime.utcnow(),
                origin='public_page',attributes='{}',hardware_id=None))
        self.db.commit()
        result=post_calculate(CalculateRequest(**{**self.payload,'sell_mode':'budget_plus_sell'}),self.db)
        self.assertEqual(result.resale_status,'unavailable')
        self.assertEqual(result.current_component_price,0)

    def test_one_fx_listing_is_enough_for_automatic_resale_and_is_not_an_average(self):
        self.db.add(StoreOffer(id=20,source='avito',category='CPU',name='Процессор AMD FX6100',price_rub=600,
            url='https://www.avito.ru/item_12345678',condition='used',observed_at=datetime.utcnow(),
            origin='public_page',attributes='{}',hardware_id=None))
        self.db.commit()
        result=post_calculate(CalculateRequest(**{**self.payload,'budget':9500,'sell_mode':'budget_plus_sell'}),self.db)
        self.assertEqual(result.current_component_price,0)
        self.assertEqual(result.total_budget,9500)
        self.assertEqual(result.resale_status,'unavailable')

    def test_failed_avito_search_tries_compact_model_discovery_and_reads_a_real_offer(self):
        import time
        from unittest.mock import patch
        from app.services.upgrade_prices import refresh_avito, avito_price_estimates
        from app.services.offers import upsert
        from app.schemas.offers import OfferInput
        from app.core.config import settings
        attempts=[]
        def search(db,payload):
            attempts.append((payload.query,payload.method))
            if payload.method=='http':
                return {'sources':[{'source':'avito','status':'unavailable'}], 'offers':[]}
            row=OfferInput(source='avito',category='CPU',name='AMD FX-6100 AM3+',price_rub=600,
                url='https://www.avito.ru/moskva/tovary_dlya_kompyutera/fx_6100_12345678',condition='used',
                observed_at=datetime.utcnow())
            upsert(db,[row],'browser_page')
            return {'sources':[{'source':'avito','status':'browser_page'}], 'offers':[{'price_rub':600}]}
        with patch('app.services.store_providers.source_blocked',return_value=False),patch.object(settings,'offers_browser_enabled',True):
            refresh_avito(self.db,[],self.db.get(Hardware,1),self.db.get(Hardware,3),time.monotonic()+2,search,single_offer_fallback=True)
        self.assertEqual(attempts,[('AMD FX-6100','http'),('fx6100','discovery')])
        self.assertEqual(avito_price_estimates(self.db)[1].price_rub,600)


if __name__=='__main__': unittest.main()
