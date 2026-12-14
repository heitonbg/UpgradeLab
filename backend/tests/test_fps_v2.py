"""Offline FPS/provenance and builder regression checks."""
import sys, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_adaptive_builds as fixtures
from app.services.performance import estimate_profile_fps

class BuilderCpuRegression(unittest.TestCase):
    def test_automatic_builder_passes_cpu_identity(self):
        fixture=fixtures.AdaptiveBuildTests();fixture.setUp()
        try:
            with patch('app.services.automatic_builds.estimate_fps',wraps=estimate_profile_fps) as spy:
                fixture.build(game='CS2',mode='1080p_low')
            self.assertTrue(spy.call_args_list)
            for call in spy.call_args_list:
                self.assertTrue(call.kwargs.get('cpu_name') or len(call.args)>5 and call.args[5])
        finally:fixture.tearDown()

import json,math
from datetime import datetime,timedelta
from types import SimpleNamespace as Obj
from sqlalchemy import select
from app.db.models import StoreOffer, BenchmarkMeasurement, BenchmarkSource
from app.services.game_catalog import search_games,catalog
from app.services.fps_validation import measured_native,grouped_split,series_key,metrics,validation_report
from app.services.fps_v2 import predict
from app.services.benchmark_model_v2 import predict_pair, model_coverage
from app.services.benchmark_storage import import_curated_benchmarks
from app.services.builds import BuildRequest,assemble
from app.services.saved_prices import snapshot_items,linked_offer
from app.services.planning_prices import scoped_inventory

class CatalogTests(unittest.TestCase):
    def test_large_local_catalog(self):
        self.assertGreater(len(catalog()),16000)
        self.assertEqual(search_games('GTA 5')['items'][0]['id'],'GTA V')
        self.assertEqual(search_games('Counter-Strike 2')['items'][0]['id'],'CS2')
    def test_external_gpu_estimates_are_separate_from_full_system_fps_support(self):
        rows = catalog()
        self.assertTrue(all(row['selectable'] for row in rows))
        self.assertEqual(sum(row.get('external_gpu_estimate_available') for row in rows), 16441)
        self.assertEqual(sum(row['fps_capability'] == 'external_model_estimate' for row in rows), 16427)
        self.assertEqual(sum(row['fps_capability'] == 'insufficient_data' for row in rows), 1)
        self.assertTrue(all('fps_supported' not in row for row in rows))
        self.assertEqual(search_games('zzzzzzzznonexistent')['items'],[])
    def test_cached_search(self):
        self.assertIs(search_games('Hades'),search_games('Hades'))

class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.row=json.loads((Path(__file__).resolve().parents[1]/'app/data/fps_measurements.json').read_text())['records']
        self.native=next(r for r in self.row if measured_native(r))
    def test_rejects_model_rt_upscaling_fg_mobile_os_and_bad_values(self):
        for patch_ in [dict(synthetic=True),dict(upscaling='FSR Quality'),dict(frame_generation=True),dict(graphics_preset='Ray Tracing: Ultra'),dict(form_factor='Laptop'),dict(os='linux'),dict(avg_fps=float('nan')),dict(cpu=''),dict(date='')]:
            self.assertFalse(measured_native({**self.native,**patch_}),patch_)
    def test_groups_never_leak(self):
        other={**self.native,'gpu_id':'other'}
        train,test=grouped_split([self.native,{**self.native,'resolution':'4K'},other])
        self.assertTrue(train and test)
        self.assertFalse({series_key(r) for r in train}&{series_key(r) for r in test})
    def test_single_series_cannot_be_split_into_fake_holdout(self):
        report=validation_report();self.assertEqual(report['eligible_native_windows'],3)
        self.assertEqual(report['held_out_rows'],0);self.assertFalse(report['promoted'])
        self.assertIsNone(report['candidate']['mae'])
    def test_metrics(self):
        m=metrics([(100,110,90,120),(200,180,170,190)],total=4)
        self.assertEqual(m['mae'],15);self.assertEqual(m['mape_percent'],10)
        self.assertEqual(m['interval_coverage'],.5);self.assertEqual(m['prediction_coverage'],.5)
        self.assertIsNone(metrics([])['mae'])

class FpsGateTests(unittest.TestCase):
    def setUp(self):
        self.cpu=Obj(name='AMD Ryzen 5 5600',raw_score=21819)
        self.gpu=Obj(name='GeForce RTX 4060',raw_score=19500,vram=8)
    def test_existing_prediction_remains_labelled_legacy(self):
        p=predict(self.cpu,self.gpu,'CS2',preset='low',ram_type='DDR4',ram_channels=2)
        self.assertEqual(p['average_fps'],estimate_profile_fps(21819,19500,self.gpu.name,__import__('app.schemas.calculate',fromlist=['GameName']).GameName.CS2,__import__('app.schemas.calculate',fromlist=['CalcMode']).CalcMode.MODE_1080P_LOW,self.cpu.name))
        self.assertFalse(p['interval']['calibrated']);self.assertIsNone(p['one_percent_low'])
    def test_unknown_games_settings_and_features_abstain(self):
        for patch_ in [dict(game='Unknown'),dict(resolution='8K'),dict(preset='medium'),dict(rt=True),dict(upscaling='dlss'),dict(frame_generation=True)]:
            p=predict(self.cpu,self.gpu,**{'game':'CS2',**patch_})
            self.assertEqual(p['status'],'insufficient_data');self.assertIsNone(p['average_fps'])
    def test_unknown_x3d_no_universal_cache_bonus(self):
        a=predict(Obj(name='Unknown CPU',raw_score=20000),self.gpu,'CS2',preset='low')
        b=predict(Obj(name='AMD Ryzen 5 5500X3D',raw_score=20000),self.gpu,'CS2',preset='low')
        self.assertEqual(a['average_fps'],b['average_fps']);self.assertTrue(any('кеша' in w for w in b['warnings']))
    def test_cpu_gpu_limits(self):
        weak_cpu=predict(Obj(name='Unknown CPU',raw_score=1000),self.gpu,'CS2',preset='low')
        weak_gpu=predict(self.cpu,Obj(name='Unknown GPU',raw_score=100,vram=None),'CS2',preset='low')
        self.assertEqual(weak_cpu['limiting_component'],'CPU');self.assertEqual(weak_gpu['limiting_component'],'GPU')

    def test_cs2_fallback_cpu_mark_uses_the_measured_reference_cpu(self):
        import json
        from pathlib import Path
        from app.schemas.calculate import CalcMode, GameName
        from app.services.performance import cpu_capacity

        seed_path = Path(__file__).resolve().parents[1] / 'seed_data.json'
        seed = json.loads(seed_path.read_text(encoding='utf-8'))
        reference_mark = next(row['score'] for row in seed['cpus']
                              if row['name'] == 'AMD Ryzen 5 5600')
        measured_reference = cpu_capacity(reference_mark, 'AMD Ryzen 5 5600',
                                          GameName.CS2, CalcMode.MODE_1080P_LOW)
        fallback_at_reference_mark = cpu_capacity(reference_mark, 'Unlisted CPU',
                                                  GameName.CS2, CalcMode.MODE_1080P_LOW)
        self.assertAlmostEqual(fallback_at_reference_mark, measured_reference)

    def test_cs2_real_cpu_marks_use_one_gpu_and_the_same_profile(self):
        import json
        from pathlib import Path
        from app.schemas.calculate import CalcMode, GameName
        from app.services.performance import estimate_profile_fps

        seed_path = Path(__file__).resolve().parents[1] / 'seed_data.json'
        seed = json.loads(seed_path.read_text(encoding='utf-8'))
        cpus = {row['name']: row for row in seed['cpus']}
        gpu = next(row for row in seed['gpus'] if row['name'] == 'GeForce RTX 5060')
        estimates = {
            name: estimate_profile_fps(cpus[name]['score'], gpu['score'], gpu['name'],
                                       GameName.CS2, CalcMode.MODE_1080P_LOW, name)
            for name in ('Intel Core i5-12400F', 'Intel Core i5-13600K')
        }
        self.assertEqual(estimates, {'Intel Core i5-12400F': 368, 'Intel Core i5-13600K': 412})
        self.assertLess(estimates['Intel Core i5-12400F'], estimates['Intel Core i5-13600K'])

    def test_cs2_cpu_references_keep_tested_and_borrowed_models_separate(self):
        from app.services.performance import cs2_cpu_reference

        for name, anchor, fps, kind in (
            ('Intel Core i5-13600K', 'i513600k', 670.9, 'same_cpu'),
            ('Intel Core i5-14400F', 'i514400f', 455.3, 'same_cpu'),
            ('Intel Core i5-12600KF', 'i512600k', 512.4, 'related_cpu'),
            ('AMD Ryzen 9 5900X', 'ryzen95950x', 614.9, 'related_cpu'),
            ('AMD Ryzen 9 5950X', 'ryzen95950x', 614.9, 'same_cpu'),
        ):
            with self.subTest(cpu=name):
                result = cs2_cpu_reference(name)
                self.assertEqual((result['anchor'], result['source_fps'], result['kind']),
                                 (anchor, fps, kind))
        self.assertIsNone(cs2_cpu_reference('Intel Core i5-12400F'))

    def test_fallback_cpu_mark_curve_is_monotone_for_all_game_profiles(self):
        from app.core.constants import GAME_PROFILES
        from app.services.performance import estimate_profile_fps

        scores = (1000, 5000, 10000, 19512, 21488, 37425, 60000, 100000)
        for game, modes in GAME_PROFILES.items():
            for mode in modes:
                with self.subTest(game=game, mode=mode):
                    estimates = [estimate_profile_fps(
                        score, 10_000_000, 'Unknown audit GPU', game, mode, 'Unknown audit CPU')
                        for score in scores]
                    self.assertTrue(all(left <= right for left, right in zip(estimates, estimates[1:])),
                                    (game, mode, estimates))

    def test_no_cpu_or_gpu_score_no_prediction(self):
        self.assertIsNone(predict(Obj(name='Unknown',raw_score=0),self.gpu,'CS2')['average_fps'])

class EmpiricalV2Tests(unittest.TestCase):
    def test_real_pair_measurement_includes_provenance_and_one_percent_low(self):
        result=predict_pair('AMD Ryzen 9 9950X3D','GeForce RTX 5080','Cyberpunk 2077','1440p','high',
                            ram_type='DDR5',ram_channels=2,ram_capacity_gb=64)
        self.assertEqual(result['status'],'measured_reference')
        self.assertEqual(result['measurement_type'],'measured')
        self.assertAlmostEqual(result['average_fps'],179.13,places=2)
        self.assertAlmostEqual(result['one_percent_low'],136.21,places=2)
        self.assertEqual(result['sample_count'],2)
        self.assertEqual(result['independent_series'],1)
        self.assertEqual(result['sources'][0]['license'],'CC-BY-4.0')

    def test_resolution_prediction_refuses_extrapolation(self):
        exact=predict_pair('Ryzen 9 9950X3D','RTX 5080','Cyberpunk 2077','1440p','high',
                           ram_type='DDR5',ram_channels=2,ram_capacity_gb=64)
        self.assertEqual(exact['status'],'measured_reference')
        outside=predict_pair('Ryzen 9 9950X3D','RTX 5080','Cyberpunk 2077','720p','high',
                             ram_type='DDR5',ram_channels=2,ram_capacity_gb=64)
        self.assertEqual(outside['status'],'insufficient_data')
        self.assertIn('экстраполяция запрещена',outside['reason'])

    def test_ram_mismatch_and_unmeasured_pair_abstain(self):
        mismatch=predict_pair('Ryzen 9 9950X3D','RTX 5080','Cyberpunk 2077','1440p','high',
                              ram_type='DDR4',ram_channels=2,ram_capacity_gb=64)
        unknown=predict_pair('Ryzen 5 5600','RTX 4060','Cyberpunk 2077','1440p','high')
        self.assertEqual(mismatch['status'],'insufficient_data')
        self.assertEqual(unknown['status'],'insufficient_data')

    def test_v2_coverage_does_not_claim_cpu_gpu_curves(self):
        report=model_coverage()
        self.assertEqual(report['native_pair_observations'],4)
        self.assertEqual(report['paired_configurations'],1)
        self.assertFalse(report['cpu_gpu_curves_calibrated'])

    def test_curated_dataset_import_is_idempotent_and_preserves_provenance(self):
        from sqlalchemy import create_engine, select, func
        from sqlalchemy.orm import Session
        from app.db.migrations import migrate_benchmarks
        engine=create_engine('sqlite:///:memory:')
        try:
            migrate_benchmarks(engine)
            with Session(engine) as db:
                first=import_curated_benchmarks(db)
                second=import_curated_benchmarks(db)
                self.assertEqual(first['inserted'],87)
                self.assertEqual(first['total_records'],87)
                self.assertEqual(second['inserted'],0)
                self.assertEqual(second['unchanged'],87)
                self.assertEqual(db.scalar(select(func.count()).select_from(BenchmarkSource)),first['total_sources'])
                row=db.scalar(select(BenchmarkMeasurement).where(
                    BenchmarkMeasurement.game=='Cyberpunk 2077',
                    BenchmarkMeasurement.data_type=='measured',
                    BenchmarkMeasurement.cpu.is_not(None),
                    BenchmarkMeasurement.gpu.is_not(None),
                ))
                payload=json.loads(row.payload)
                self.assertTrue(payload['source_url'].startswith('https://'))
                self.assertIn('license',payload)
                self.assertTrue(row.cpu_key and row.gpu_key)
        finally:
            engine.dispose()


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AdaptiveBuildTests();self.fixture.setUp();self.db=self.fixture.db
    def tearDown(self):self.fixture.tearDown()
    def build(self,mode,**extra):
        with patch('app.services.builds.search_offers',side_effect=AssertionError('No network in planning')):
            return assemble(BuildRequest(**{**self.fixture.payload,'budget':80000,'pricing_mode':mode,**extra}),self.db)
    def test_reference_full_80000_no_network_no_live_claim(self):
        before=[(r.id,r.price_rub,r.observed_at,r.attributes) for r in self.db.scalars(select(StoreOffer))]
        result=self.build('reference')
        self.assertEqual(len(result['parts']),8);self.assertEqual(result['total_price'],48500)
        self.assertEqual(result['total_price'],sum(p['price'] for p in result['parts']))
        self.assertTrue(all(p.get('price_basis')=='reference' and p['offer_id'] is None and p['price_verified_at'] is None for p in result['parts']))
        self.assertFalse(result['purchase_ready']);self.assertEqual(result['status'],'draft');self.assertIn('справочные',result['price_note'])
        self.assertEqual(before,[(r.id,r.price_rub,r.observed_at,r.attributes) for r in self.db.scalars(select(StoreOffer))]);self.assertIsNone(scoped_inventory())
    def test_hybrid_uses_reference_only_for_missing_category(self):
        row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='cooler'));row.observed_at=datetime.utcnow()-timedelta(days=2);self.db.commit()
        result=self.build('hybrid')
        self.assertEqual([p['type'] for p in result['parts'] if p.get('price_basis')=='reference'],['cooler'])
        self.assertTrue(all(p.get('offer_id') for p in result['parts'] if p['type']!='cooler'))
    def test_reference_unavailable_store_keeps_history(self):
        row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='cooler'));row.observed_at=datetime.utcnow()-timedelta(days=30);self.db.commit()
        result=self.build('reference')
        cooler=next(p for p in result['parts'] if p['type']=='cooler')
        self.assertTrue(cooler['price_observed_at'].startswith(row.observed_at.date().isoformat()))
    def test_missing_data_does_not_invent_price(self):
        from sqlalchemy import delete
        from fastapi import HTTPException
        self.db.execute(delete(StoreOffer).where(StoreOffer.category=='case'));self.db.commit()
        with self.assertRaises(HTTPException) as e:self.build('reference')
        self.assertIn('case',e.exception.detail);self.assertIsNone(scoped_inventory())
    def test_saved_reference_not_upgraded_by_url_match(self):
        result=self.build('reference');items=snapshot_items(result)
        self.assertTrue(all(i['price_basis']=='reference' for i in items))
        self.assertTrue(all(linked_offer(self.db,i) is None for i in items))
    def test_existing_offers_mode_still_works(self):
        result=self.fixture.build(pricing_mode='offers');self.assertEqual(len(result['parts']),8)
    def test_builder_ram_uses_shared_cs2_rule(self):
        with patch('app.services.automatic_builds.estimate_fps',wraps=estimate_profile_fps) as spy:self.fixture.build(game='CS2',mode='1080p_low')
        self.assertTrue(spy.call_args_list)
        self.assertTrue(all('ram_factor' not in call.kwargs and len(call.args)==6 for call in spy.call_args_list))

    def test_reference_is_not_an_additional_store(self):
        from app.schemas.offers import LABELS
        self.build('reference')
        self.assertNotIn('reference',LABELS)

    def test_closed_catalog_is_not_a_reference_price_bypass(self):
        from fastapi import HTTPException
        row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='case'));row.origin='catalog_import';self.db.commit()
        with self.assertRaises(HTTPException):self.build('reference')
    def test_reference_preserves_source_access_link(self):
        from app.services.result_access import current_result
        result=self.build('reference');self.assertTrue(current_result(self.db,result))
        row=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='case'));row.origin='catalog_import';self.db.commit()
        self.assertFalse(current_result(self.db,result))
