"""A complete PC takes priority over an initially planned GPU or platform."""
import sys,json,unittest
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace as Obj
from unittest.mock import patch
from sqlalchemy import create_engine,select,delete
from sqlalchemy.orm import Session
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.db.base import Base
from app.db.models import Hardware,StoreOffer
from app.core.config import settings
from app.services.builds import assemble,BuildRequest
from app.services.automatic_builds import memory_configuration,memory_matches,memory_shortlist,memory_candidates,cpu_board_matches


class AdaptiveBuildTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://');Base.metadata.create_all(self.engine);self.db=Session(self.engine)
        self.db.add_all([
            Hardware(id=1,type='CPU',name='AMD Ryzen 5 5600',socket='AM4',raw_score=21000,normalized_score=50),
            Hardware(id=2,type='GPU',name='Radeon RX 6600',raw_score=15000,normalized_score=50,vram=8),
            Hardware(id=3,type='GPU',name='GeForce RTX 4060',raw_score=19500,normalized_score=60,vram=8)])
        self.db.commit()
        for category,name,price,hw in [
            ('CPU','AMD Ryzen 5 5600',5000,1),('GPU','Radeon RX 6600',14000,2),
            ('motherboard','ASRock B450M-HDV R4.0 DDR4',10000,None),
            ('memory','DDR4 2x8GB',9000,None),('storage','Samsung 870 EVO 500GB',3000,None),
            ('psu','MSI MAG A650BN 650W',3500,None),('case','DeepCool CC560',3000,None),
            ('cooler','DeepCool AG400',1000,None)]:
            self.add(category,name,price,hw)
        self.db.commit()
        self.payload=dict(scenario='build',auto_parts=True,budget=50000,target_fps=60,
            game='Red Dead Redemption 2',mode='1440p_high',socket='AM4',ram_type='DDR4',ram_capacity_gb=16,
            price_sources=['avito'],allow_store_fallback=True)

    def add(self,category,name,price,hw=None,source='avito'):
        index=len(list(self.db.scalars(select(StoreOffer))))+len(self.db.new)+1000
        url=(f'https://www.avito.ru/moskva/tovary_dlya_kompyutera/fixture_{index}' if source=='avito'
             else f'https://www.regard.ru/product/{index}/fixture')
        row=StoreOffer(category=category,name=name,price_rub=price,hardware_id=hw,source=source,url=url,
            condition='new',attributes='{}',observed_at=datetime.utcnow(),origin='feed')
        self.db.add(row)
        return row

    def tearDown(self):self.db.close();self.engine.dispose()

    def build(self,**changes):
        with patch('app.services.builds.search_offers',return_value={}),patch.object(settings,'offers_browser_enabled',False):
            return assemble(BuildRequest(**{**self.payload,**changes}),self.db)

    def test_office_apu_includes_8600g_and_pro_but_excludes_mobile_and_f(self):
        from app.services.automatic_builds import office_apu

        for name in ('AMD Ryzen 5 8600G', 'AMD Ryzen 5 PRO 8600GE', 'AMD Ryzen 5 PRO-8600G'):
            with self.subTest(name=name):
                self.assertTrue(office_apu(Obj(name=name, socket='AM5')))
        self.assertFalse(office_apu(Obj(name='AMD Ryzen 5 8400F', socket='AM5')))
        self.assertFalse(office_apu(Obj(name='AMD Ryzen 5 8600G', socket='FP7')))

    def test_gaming_request_at_50000_keeps_an_affordable_gpu(self):
        self.db.add(Hardware(id=4, type='CPU', name='AMD Ryzen 5 5600G',
                             socket='AM4', raw_score=19000, normalized_score=48))
        self.add('CPU', 'AMD Ryzen 5 5600G', 6500, 4)
        self.db.commit()

        budget_build = self.build(budget=50000)
        self.assertFalse(budget_build.get('integrated_graphics'))
        self.assertEqual(budget_build['workload'], 'gaming')
        self.assertTrue(any(part['type'] == 'GPU' for part in budget_build['parts']))

        above_threshold = self.build(budget=50001)
        self.assertFalse(above_threshold.get('integrated_graphics'))
        self.assertTrue(any(part['type'] == 'GPU' for part in above_threshold['parts']))

    def test_gaming_without_a_gpu_remains_partial(self):
        self.db.execute(delete(StoreOffer).where(StoreOffer.category == 'GPU'))
        self.db.add(Hardware(id=4, type='CPU', name='AMD Ryzen 5 5600G', socket='AM4',
                             raw_score=19000, normalized_score=48))
        offer = self.add('CPU', 'AMD Ryzen 5 5600G', 6500, 4)
        offer.url = 'https://www.avito.ru/moskva/tovary_dlya_kompyutera/apu_fixture'
        self.db.commit()

        result = self.build(budget=40000)

        self.assertFalse(result['integrated_graphics'])
        self.assertFalse(result['gaming_fallback'])
        self.assertEqual(result['status'], 'partial')
        self.assertIn('GPU', [part['type'] for part in result['missing_parts']])
        self.assertIsNone(result.get('fps'))
        self.assertLessEqual(sum(p['price'] for p in result['parts']), 40000)
        graphics = self.build(budget=40000, workload='cpu_work', task_description='DaVinci Resolve')
        self.assertFalse(graphics.get('integrated_graphics'))

    def test_unprofiled_game_build_keeps_gpu_reference_separate_from_system_fps(self):
        result = self.build(game='Catalog game without a workload profile')
        self.assertEqual(result['scenario'], 'build')
        self.assertIsNone(result['fps'])
        self.assertIsNone(result['fps_outlook'])
        self.assertEqual(result['selection_policy'], 'hardware_proxy')
        self.assertEqual(result['fps_result']['technical_details']['status'], 'insufficient_data')
        self.assertIsNone(result['fps_result']['average_fps'])
        self.assertIsNone(result['fps_result']['gpu_oriented_fps'])
        self.assertEqual(len(result['parts']), 8)

    def test_profile_build_exposes_only_its_own_model_range(self):
        result = self.build(budget=65000, selection_policy='target_fps', include_stretch=False)
        self.assertEqual(result['fps_result']['technical_details']['status'], 'legacy_profile_estimate')
        self.assertLess(result['fps_outlook']['minimum'], result['fps_result']['average_fps'])
        self.assertGreater(result['fps_outlook']['maximum'], result['fps_result']['average_fps'])
        self.assertIsNone(result['target_reached'])

    def test_cheaper_gpu_frees_budget_for_complete_cpu_board_and_memory(self):
        self.add('GPU','GeForce RTX 4060',30000,3);self.db.commit()
        result=self.build()
        self.assertEqual(result['status'],'draft')
        self.assertTrue(result['prices_confirmed'])
        self.assertEqual(result['total_price'],48500)
        self.assertEqual(len(result['parts']),8)
        self.assertEqual(next(part for part in result['parts'] if part['type']=='GPU')['name'],'Radeon RX 6600')
        self.assertEqual(result['preferred_parts_count'],8)
        self.assertEqual(result['fps_result']['result_type'], 'estimated_system_fps')
        self.assertEqual(result['fps'], round(result['fps_result']['average_fps']))

    def test_retail_gpu_does_not_replace_a_complete_avito_pc(self):
        self.add('GPU','GeForce RTX 4060',15000,3,source='regard');self.db.commit()
        result=self.build(price_sources=['avito','regard'])
        self.assertEqual(result['preferred_parts_count'],8)
        self.assertTrue(all(part['price_source']=='Avito' for part in result['parts']))

    def test_avito_is_searched_before_returning_a_cached_retail_configuration(self):
        self.db.execute(delete(StoreOffer).where(StoreOffer.category=='GPU'))
        self.add('GPU','GeForce RTX 4060',15000,3,source='regard');self.db.commit()
        def search(db,request):
            if request.sources==['avito'] and request.category=='GPU':
                self.add('GPU','Radeon RX 6600',14000,2);db.commit()
            return {}
        with patch('app.services.builds.search_offers',side_effect=search) as lookup,patch.object(settings,'offers_browser_enabled',False):
            result=assemble(BuildRequest(**{**self.payload,'price_sources':['avito','regard']}),self.db)
        self.assertTrue(lookup.called)
        self.assertEqual(result['preferred_parts_count'],8)
        self.assertTrue(all(call.args[1].sources==['avito'] for call in lookup.call_args_list))

    def test_hybrid_keeps_more_avito_parts_when_retail_duplicates_are_cheaper(self):
        cpu=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='CPU'))
        cpu.source='regard';cpu.url='https://www.regard.ru/product/9900/cpu'
        self.add('GPU','Radeon RX 6600',13000,2,source='regard')
        self.add('motherboard','ASRock B450M-HDV R4.0 DDR4',5000,source='regard')
        self.db.commit()
        result=self.build(price_sources=['avito','regard'])
        self.assertEqual(result['status'],'draft')
        self.assertTrue(result['prices_confirmed'])
        self.assertEqual(result['preferred_parts_count'],7)
        parts={part['type']:part for part in result['parts']}
        self.assertEqual(parts['GPU']['price_source'],'Avito')
        self.assertEqual(parts['motherboard']['price_source'],'Avito')
        self.assertLessEqual(result['total_price'],50000)

    def test_platform_is_replaced_as_a_compatible_set_and_reported_for_saving(self):
        result=self.build(socket='AM5',ram_type='DDR5')
        self.assertEqual(result['status'],'draft')
        self.assertTrue(result['prices_confirmed'])
        self.assertEqual(result['actual_config']['socket'],'AM4')
        self.assertEqual(result['actual_config']['ram_type'],'DDR4')
        self.assertTrue(any('AM5/DDR5' in item for item in result['selection_changes']))
        locked=self.build(socket='AM5',ram_type='DDR5',allow_platform_change=False,allow_store_fallback=False)
        self.assertEqual(locked['status'],'partial')

    def test_memory_kit_capacity_is_the_sum_of_its_modules(self):
        for title in ['DDR4 2x8GB','DDR4 2х8 ГБ','DDR4 2 по 8 ГБ']:
            memory=Obj(name=title,attributes='{}')
            self.assertEqual(memory_configuration(memory)['capacity_gb'],16)
            self.assertTrue(memory_matches(memory,BuildRequest(**self.payload)))
        self.assertEqual(memory_configuration(Obj(name='DDR4 16GB',attributes='{}'))['modules'],1)
        self.assertEqual(memory_configuration(Obj(name='DDR4 16GB',attributes='{}'))['specification_confidence'],'parsed_from_title')
        self.assertFalse(memory_matches(Obj(name='DDR4 16GB',attributes='{}'),BuildRequest(**self.payload)))
        self.assertFalse(memory_matches(Obj(name='DDR4 8GB',attributes='{}'),BuildRequest(**self.payload)))

    def test_ram_shortlist_keeps_capacity_module_speed_and_price_tradeoffs(self):
        offers=[]
        for title,price in [('DDR4 16GB 2400MHz',4000),('DDR4 2x8GB 2666MHz KIT',8000),
                            ('DDR4 2x16GB 3200MHz KIT',16000)]:
            offers.append(self.add('memory',title,price))
        self.db.commit()
        result=memory_shortlist(offers,limit=32)
        configs=[memory_configuration(item) for item in result]
        self.assertEqual({(item['capacity_gb'],item['modules']) for item in configs}, {(16,1),(16,2),(32,2)})
        self.assertTrue(any(item['speed_mt_s']==3200 for item in configs))

    def test_separate_single_modules_are_not_fabricated_into_a_factory_kit(self):
        offers=[self.add('memory','DDR4 8GB 3200MHz',3000),self.add('memory','DDR4 8GB 3200MHz',3000)]
        self.db.commit()
        result=memory_shortlist(offers)
        self.assertTrue(all(memory_configuration(item)['modules']==1 for item in result))

    def test_equal_memory_offers_do_not_require_quadratic_price_comparisons(self):
        class Offer:
            reads = 0
            name = 'DDR4 2x8GB 3200MHz KIT'
            attributes = '{}'

            def __init__(self, number):
                self.id = number

            @property
            def price_rub(self):
                Offer.reads += 1
                return 6000

        offers = [Offer(index) for index in range(512)]
        self.assertEqual(memory_shortlist(offers, limit=32), offers[:32])
        self.assertLess(Offer.reads, len(offers) * 12)

    def test_two_sticks_are_offered_only_when_catalog_confirms_quantity(self):
        from types import SimpleNamespace
        confirmed=SimpleNamespace(id=77,source='regard',url='https://www.regard.ru/product/77/x',
            name='DDR4 8GB 3200MHz',category='memory',price_rub=2500,condition='new',hardware_id=None,
            observed_at=datetime.utcnow(),origin='catalog_import',
            attributes=json.dumps({'catalog_import':{'availability':'in_stock','quantity':2}}))
        unknown=SimpleNamespace(**{**confirmed.__dict__,'id':78,
            'attributes':json.dumps({'catalog_import':{'availability':'unknown','quantity':None}})})
        result=memory_candidates([confirmed,unknown])
        pairs=[item for item in result if getattr(item,'bundle_quantity',None)==2]
        self.assertEqual(len(pairs),1)
        self.assertEqual(memory_configuration(pairs[0])['capacity_gb'],16)
        self.assertEqual(pairs[0].price_rub,5000)
        self.assertTrue(memory_matches(pairs[0],BuildRequest(**self.payload)))

    def test_performance_and_economy_objectives_both_keep_dual_channel_ram(self):
        self.add('memory','DDR4 16GB 2400MHz',4000)
        self.db.scalar(select(StoreOffer).where(StoreOffer.category=='memory')).price_rub=9000
        self.db.commit()
        performance=self.build(objective='performance')
        economy=self.build(objective='economy')
        self.assertEqual(performance['memory_configuration']['modules'],2)
        self.assertEqual(economy['memory_configuration']['modules'],2)
        self.assertEqual(performance['parts'][3]['name'],economy['parts'][3]['name'])
        self.assertIsNotNone(performance['hardware_quality_score'])
        self.assertIn('cpu_mark',performance['hardware_quality_basis'])
        self.assertEqual(performance['hardware_metrics']['ram_modules'],2)
        self.assertIsNone(performance['target_reached'])
        self.assertIsNone(economy['target_reached'])

    def test_single_module_cannot_be_selected_as_a_complete_build_memory_kit(self):
        dual=self.build()
        row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='memory'))
        row.name='DDR4 16GB';self.db.commit()
        single=self.build()
        self.assertNotEqual(single['status'],'complete')
        self.assertFalse(any(part['type']=='memory' for part in single['parts']))
        self.assertEqual(dual['memory_configuration']['modules'],2)

    def test_cpu_work_build_does_not_publish_a_game_fps_prediction(self):
        result=self.build(workload='cpu_work')
        self.assertEqual(result['selection_score'],21000)
        self.assertIsNone(result['fps'])
        self.assertIsNone(result['fps_outlook'])
        self.assertIsNone(result['target_reached'])
        self.assertTrue(any('скорость приложений не оценивались' in note for note in result['compatibility_notes']))

    def test_same_socket_does_not_make_intel_chipsets_interchangeable(self):
        cpu=Obj(name='Intel Core i5-8400')
        self.assertFalse(cpu_board_matches(cpu,Obj(name='ASUS H110')))
        self.assertFalse(cpu_board_matches(cpu,Obj(name='ASUS H110M-K')))
        self.assertTrue(cpu_board_matches(cpu,Obj(name='ASUS B360')))

    def test_a_small_ssd_share_overrun_does_not_block_an_affordable_complete_pc(self):
        self.db.scalar(select(StoreOffer).where(StoreOffer.category=='motherboard')).price_rub=5000
        self.db.scalar(select(StoreOffer).where(StoreOffer.category=='memory')).price_rub=3000
        self.db.scalar(select(StoreOffer).where(StoreOffer.category=='storage')).price_rub=10008
        self.db.commit()
        result=self.build()
        self.assertEqual(result['status'],'draft')
        self.assertTrue(result['prices_confirmed'])
        self.assertLessEqual(result['total_price'],50000)
        self.assertTrue(result['budget_reallocated'])


if __name__=='__main__':unittest.main()


class UnlockedIntelBoardTests(unittest.TestCase):
    def test_unlocked_intel_cpu_is_not_restricted_to_z_chipsets(self):
        from types import SimpleNamespace
        cpu = SimpleNamespace(name='Intel Core i5-12600KF', socket='LGA1700')
        for name in ('MSI PRO H610M-E DDR4', 'MSI B760M', 'LGA1700 DDR4',
                     'MSI Z690-A DDR4', 'ASUS Z790-I'):
            board = SimpleNamespace(name=name)
            self.assertTrue(cpu_board_matches(cpu, board))
            self.assertTrue(cpu_board_matches(cpu, board, for_new_pair=True))
        cpu.name = 'Intel Core i5-12400F'
        self.assertTrue(cpu_board_matches(cpu, SimpleNamespace(name='MSI H610M'), for_new_pair=True))
