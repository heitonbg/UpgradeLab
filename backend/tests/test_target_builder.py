import json,unittest,random
from types import SimpleNamespace as Obj
from unittest.mock import patch
from sqlalchemy import select,delete
import test_adaptive_builds as fixtures
from app.db.models import StoreOffer,Hardware
from app.services.builds import BuildRequest
from app.services.adaptive_builds import platform_candidates
from app.services.target_selection import target_result_rank, target_variants
class TargetRankingTests(unittest.TestCase):
    def test_physical_fit_reads_explicit_dimensions_without_model_metadata(self):
        from app.services.physical_fit import cooler_case_clearance

        case = Obj(name='Корпус без справочника', attributes=json.dumps({
            'description': 'Высота корпуса: 420 мм. Максимальная высота кулера ЦП: 150 мм.'}))
        cooler = Obj(name='Кулер без справочника', attributes=json.dumps({
            'description': 'Диаметр вентилятора: 120 мм. Высота кулера: 150,5 мм.'}))
        self.assertEqual(cooler_case_clearance(case, cooler), -0.5)
        cooler.attributes = json.dumps({'description': 'Габариты упаковки: 150×120×80 мм'})
        self.assertIsNone(cooler_case_clearance(case, cooler))

    def test_physical_fit_distinguishes_deepcool_revisions(self):
        from app.services.physical_fit import cooler_case_clearance

        case = Obj(name='Корпус без справочника', attributes='{"max_cooler_height_mm": 150}')
        cooler = Obj(name='Кулер DeepCool AG400', attributes='{}')
        self.assertEqual(cooler_case_clearance(case, cooler), 0)
        cooler.name = 'Кулер DeepCool AG400 G2'
        self.assertEqual(cooler_case_clearance(case, cooler), -2)
        cooler.name = 'Кулер DeepCool AG400 Неизвестная ревизия'
        self.assertIsNone(cooler_case_clearance(case, cooler))
        cooler.name = 'Кулер Arctic Freezer 36 CO (ACFRE00122A)'
        self.assertEqual(cooler_case_clearance(case, cooler), -9)

    def test_performance_spends_spare_budget_on_cpu_without_downgrading_gpu_or_fps(self):
        gpu=Obj(id=3)
        weak=(Obj(id=1,raw_score=19000),gpu,80000,150,0,0,0,0,0,.8)
        stronger=(Obj(id=2,raw_score=22000),gpu,85000,150,0,0,0,0,0,.8)
        slower=(Obj(id=4,raw_score=30000),gpu,88000,140,0,0,0,0,0,.8)
        self.assertEqual(target_variants([weak,stronger,slower],144,True)[0][3],stronger)
        self.assertEqual(target_variants([weak,stronger,slower],144)[0][3],weak)
    def test_performance_prefers_balanced_bg3_build_over_cheapest_target(self):
        cpu = lambda id, name, mark: Obj(id=id, name=name, raw_score=mark)
        cheap = (cpu(1, 'Intel Core i3-12100F', 14000), Obj(id=4), 105000, 71)
        older = (cpu(2, 'AMD Ryzen 5 4500', 16000), Obj(id=4), 113000, 71)
        stronger = (cpu(3, 'Intel Core i5-12400F', 19500), Obj(id=5), 119000, 68)
        self.assertEqual(target_variants([cheap, older, stronger], 60, True)[0][3], stronger)

    def test_balanced_uses_spare_budget_for_cpu_when_fps_does_not_drop(self):
        gpu = Obj(id=3)
        weak = (Obj(id=1, name='AMD Ryzen 5 4500', raw_score=16000), gpu, 100050, 58)
        stronger = (Obj(id=2, name='AMD Ryzen 5 5600X', raw_score=22000), gpu, 108000, 58)
        slower = (Obj(id=4, name='AMD Ryzen 7 5700X', raw_score=26000), gpu, 117000, 55)
        self.assertEqual(target_variants([weak, stronger], 120, balanced=True)[0][3], stronger)
        self.assertEqual(target_variants([weak, slower], 120, balanced=True)[0][3], weak)

    def test_balanced_prefers_cheapest_at_goal_among_comparable_options(self):
        gpu = Obj(id=30)
        ryzen_4500 = (Obj(id=31, name='AMD Ryzen 5 4500', raw_score=16000), gpu, 76000, 74)
        ryzen_5600 = (Obj(id=32, name='AMD Ryzen 5 5600', raw_score=21488), gpu, 82000, 72)
        ryzen_5600x = (Obj(id=33, name='AMD Ryzen 5 5600X', raw_score=21819), gpu, 86000, 71)
        self.assertEqual(target_variants([ryzen_4500, ryzen_5600, ryzen_5600x], 60,
                                         balanced=True)[0][3], ryzen_4500)

    def test_balanced_prefers_lower_cost_when_target_is_met_or_difference_is_small(self):
        cpu = Obj(id=1, raw_score=19500)
        gpu = Obj(id=2, raw_score=20000)
        cheap = (cpu, gpu, 90000, 60)
        more_expensive = (cpu, Obj(id=3, raw_score=23000), 110000, 72)
        near_target = (cpu, gpu, 90000, 58)
        two_fps_more = (cpu, Obj(id=4, raw_score=21500), 108000, 60)
        ranked = target_variants([cheap, more_expensive], 60, balanced=True)
        self.assertEqual(ranked[0][3], cheap)
        self.assertEqual(ranked[1][3], more_expensive)
        self.assertEqual(target_variants([near_target, two_fps_more], 100, balanced=True)[0][3], near_target)
        self.assertEqual(target_variants([near_target, two_fps_more], 60, balanced=True)[0][3], two_fps_more)

    def test_balanced_ignores_small_savings_with_large_fps_loss(self):
        cpu = Obj(id=1, raw_score=16000)
        fast = (cpu, Obj(id=2), 78540, 46)
        poor_value = (cpu, Obj(id=3), 78340, 32)
        self.assertEqual(len(target_variants([fast, poor_value], 60, balanced=True)), 1)

    def test_balanced_platform_rank_prioritizes_target_then_actual_cost(self):
        am4 = dict(objective='balanced', fps=60, total_price=92000,
                   hardware_metrics={'cpu_passmark': 22000, 'gpu_g3d_mark': 20000})
        am5 = dict(objective='balanced', fps=70, total_price=103000,
                   hardware_metrics={'cpu_passmark': 25000, 'gpu_g3d_mark': 22000})
        self.assertGreater(target_result_rank(am4, 60), target_result_rank(am5, 60))
        self.assertGreater(target_result_rank(am5, 65), target_result_rank(am4, 65))

    def test_exhaustive_small_oracle_hits_target_at_minimum_total_cost(self):
        rng=random.Random(41)
        for _ in range(50):
            options=[(Obj(id=i),Obj(id=100+i),rng.randrange(40000,120000),rng.randrange(40,160),0,0,0,0,0,.8) for i in range(20)]
            reached=[o for o in options if o[3]>=120]
            expected=min(reached,key=lambda o:(o[2],-o[3])) if reached else max(options,key=lambda o:(o[3],-o[2]))
            self.assertEqual(target_variants(options,120)[0][3],expected)
    def test_balance_breaks_same_cost_and_fps_ties(self):
        weak=(Obj(id=1),Obj(id=3),100,120,0,0,0,0,0,.2)
        balanced=(Obj(id=2),Obj(id=4),100,120,0,0,0,0,0,.8)
        self.assertEqual(target_variants([weak,balanced],120)[0][3],balanced)
    def test_requested_ddr5_is_not_silently_downgraded(self):
        p=BuildRequest(scenario='build',auto_parts=True,budget=120000,game='Cyberpunk 2077',mode='1440p_high',socket='AM5',ram_type='DDR5',ram_capacity_gb=16,selection_policy='target_fps')
        profiles=platform_candidates(p);self.assertTrue(profiles);self.assertEqual({x.ram_type for x in profiles},{'DDR5'});self.assertEqual({x.socket for x in profiles},{'AM5','LGA1700','LGA1851'})
class TargetIntegrationTests(unittest.TestCase):
    setUp=fixtures.AdaptiveBuildTests.setUp
    tearDown=fixtures.AdaptiveBuildTests.tearDown
    add=fixtures.AdaptiveBuildTests.add
    build=fixtures.AdaptiveBuildTests.build
    def test_regard_baa_403_rejects_se_214_xt_basic_without_dimensions_in_feed(self):
        from app.services.physical_fit import cooler_case_clearance

        cooler = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'cooler'))
        cooler.name = 'Кулер ID-COOLING SE-214-XT BASIC'
        case = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        for title in ('Корпус ExeGate BAA-403 Black', 'ExeGate BAA-403 (EX298159)'):
            with self.subTest(title=title):
                case.name = title
                self.assertEqual(cooler_case_clearance(case, cooler), -10)

    def test_legacy_builder_does_not_restore_incompatible_case_when_rendering(self):
        from app.services.automatic_builds import assemble_auto
        from app.services.builds import BuildRequest

        compact = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        compact.name = 'Compact test case'
        compact.attributes = json.dumps({'max_cooler_height_mm': 140})
        compact.price_rub = 1200
        replacement = self.add('case', 'DeepCool CH510', 4000)
        self.db.commit()

        payload = BuildRequest(**{**self.payload, 'budget': 100000, 'case_style': 'any'})
        result = assemble_auto(payload, self.db, preferred_source='avito', flexible=True)

        for build in [result, *result.get('alternatives', [])]:
            parts = {item['type']: item for item in build['parts']}
            self.assertEqual(parts['case']['offer_id'], replacement.id)

    def test_cyberpunk_build_replaces_case_that_cannot_fit_the_cooler(self):
        case = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        case.name = 'Корпус ExeGate BAA-403 Black'
        case.price_rub = 1200
        cooler = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'cooler'))
        cooler.name = 'Кулер ID-COOLING SE-214-XT BASIC'
        for suffix, price in (('A', 1300), ('B', 1400), ('C', 1500)):
            compact = self.add('case', f'Корпус Compact {suffix}', price)
            compact.attributes = json.dumps({'max_cooler_height_mm': 140})
        replacement = self.add('case', 'DeepCool CH510', 4000)
        replacement.attributes = json.dumps({'max_cooler_height_mm': 160})
        self.db.commit()

        result = self.build(budget=100000, game='Cyberpunk 2077', mode='1080p_high',
                            selection_policy='target_fps', case_style='any')

        self.assertEqual(len(result['parts']), 8)
        parts = {part['type']: part for part in result['parts']}
        self.assertEqual(parts['case']['offer_id'], replacement.id)
        self.assertEqual(parts['cooler']['offer_id'], cooler.id)

    def test_partial_plan_does_not_pair_the_same_incompatible_parts(self):
        case = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        case.name = 'Корпус ExeGate mEVO-9302 Black (EX287882RUS)'
        cooler = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'cooler'))
        cooler.name = 'Кулер ID-COOLING SE-214-XT BASIC'
        self.db.commit()

        result = self.build(budget=100000, game='Cyberpunk 2077', mode='1080p_high',
                            selection_policy='target_fps', case_style='any')

        self.assertEqual(result['status'], 'partial')
        categories = {part['type'] for part in result['parts']}
        self.assertFalse({'case', 'cooler'} <= categories)

    def test_automatic_case_skips_known_gpu_length_conflict(self):
        gpu=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='GPU'))
        gpu.attributes=json.dumps({'length_mm':300})
        incompatible=self.db.scalar(select(StoreOffer).where(StoreOffer.category=='case'))
        incompatible.attributes=json.dumps({'max_gpu_length_mm':250})
        compatible=self.add('case','DeepCool CH510',4000)
        compatible.attributes=json.dumps({'max_gpu_length_mm':350})
        self.db.commit()
        result=self.build(budget=60000,selection_policy='target_fps',case_style='any')
        case=next(part for part in result['parts'] if part['type']=='case')
        self.assertEqual(case['offer_id'],compatible.id)
        self.assertNotEqual(result['physical_compatibility']['status'],'incompatible')

    def test_unlimited_catalog_build_keeps_full_system_fps_metadata(self):
        result=self.build(budget=None, selection_policy='target_fps', objective='performance')
        self.assertEqual(len(result['parts']),8)
        self.assertTrue(result['budget_unlimited'])
        self.assertIsNone(result['remaining_budget'])
        self.assertIn('fps_result',result)
        self.assertIn('task_requirements',result)
        self.assertFalse(result['purchase_ready'])

    def test_missing_system_fps_does_not_crash_performance_promotion(self):
        from app.services.automatic_builds import assemble_auto
        def no_system_fps(*args,**kwargs):
            result=assemble_auto(*args,**kwargs)
            for item in [result,*result.get('alternatives',[])]:
                item['fps']=None
            return result
        with patch('app.services.adaptive_builds.assemble_auto',side_effect=no_system_fps):
            result=self.build(selection_policy='target_fps',objective='performance')
        # Financial presentation may restore the independently available adaptive
        # estimate. Missing intermediate FPS must not crash or become fake zero.
        self.assertEqual(result['fps'],round(result['fps_result']['average_fps']))
        self.assertEqual(len(result['parts']),8)
    def test_balanced_keeps_a_modest_cpu_upgrade_but_skips_costly_fps_tie(self):
        from app.services.target_selection import balanced_build_choice

        economy = ('gpu', 108000, 56, 24000)
        modest = ('gpu', 113000, 57, 31000)
        expensive = ('gpu', 141000, 58, 51000)
        result = balanced_build_choice([economy, modest, expensive], 60,
            gpu_id=lambda item: item[0], cost=lambda item: item[1],
            fps=lambda item: item[2], cpu_mark=lambda item: item[3])
        self.assertEqual(result, modest)

    def test_reranking_can_promote_alternative_without_cyclic_response(self):
        import app.services.target_selection as selection
        original = selection.choose_build_roles
        def promote(*args, **kwargs):
            roles = original(*args, **kwargs)
            # Promote the alternative only at the final dictionary pipeline.
            if len(roles) > 1 and isinstance(roles[0][1], dict):
                return [roles[1], roles[0], *roles[2:]]
            return roles
        self.add('GPU', 'GeForce RTX 4060', 15000, 3)
        self.db.commit()
        with patch.object(selection, 'choose_build_roles', side_effect=promote):
            result = self.build(budget=90000, selection_policy='target_fps')
        json.dumps(result, default=str)
        self.assertTrue(all('alternatives' not in item for item in result.get('alternatives', [])))

    def test_cs2_4k_90k_prefers_cheaper_cpu_when_forecast_is_equal(self):
        self.db.add(Hardware(id=30,type='CPU',name='AMD Ryzen 5 5500',socket='AM4',raw_score=19000,normalized_score=45))
        cpu_offer=self.db.scalar(select(StoreOffer).where(StoreOffer.hardware_id==1))
        cpu_offer.price_rub=12290
        gpu_offer=self.db.scalar(select(StoreOffer).where(StoreOffer.hardware_id==2))
        gpu_offer.price_rub=30000
        self.add('CPU','AMD Ryzen 5 5500',9980,30)
        self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps',return_value=150), patch('app.services.fps_v2.estimate_fps',return_value=150):
            result=self.build(budget=90000,game='CS2',mode='4k_high',target_fps=144,selection_policy='target_fps',objective='performance')
        self.assertEqual(next(part for part in result['parts'] if part['type']=='CPU')['id'],30)
        self.assertEqual(next(part for part in result['parts'] if part['type']=='GPU')['id'],2)
        self.assertEqual(result['fps'],150)
        self.assertTrue(result['target_reached_by_model'])
        self.assertLessEqual(result['total_price'],90000)
    def test_cyberpunk_90k_keeps_gpu_and_avoids_paying_for_equal_fps(self):
        self.db.add(Hardware(id=30,type='CPU',name='AMD Ryzen 5 4500',socket='AM4',
                             raw_score=16000,normalized_score=40))
        self.add('CPU','AMD Ryzen 5 4500',8500,30)
        self.db.scalar(select(StoreOffer).where(StoreOffer.hardware_id==1)).price_rub = 13000
        self.db.scalar(select(StoreOffer).where(StoreOffer.hardware_id==2)).price_rub = 36000
        self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps', return_value=46), \
             patch('app.services.fps_v2.estimate_fps', return_value=46):
            result = self.build(budget=90000, game='Cyberpunk 2077', mode='1440p_high',
                                target_fps=60, selection_policy='target_fps', objective='balanced')
        self.assertEqual(next(p['id'] for p in result['parts'] if p['type']=='CPU'), 30)
        self.assertEqual(next(p['id'] for p in result['parts'] if p['type']=='GPU'), 2)
        self.assertEqual(result['fps'], 46)
        self.assertLessEqual(result['total_price'], 90000)
        self.assertFalse(result['target_reached_by_model'])

    def test_downgrade_gpu_for_budget_and_keep_target_pair_above_budget_separate(self):
        self.add('GPU','GeForce RTX 4060',30000,3);self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps',side_effect=lambda cpu,gpu,*args:90 if gpu==15000 else 130), patch('app.services.fps_v2.estimate_fps',side_effect=lambda cpu,gpu,*args:90 if (gpu.raw_score if hasattr(gpu,'raw_score') else gpu)==15000 else 130):
            result=self.build(selection_policy='target_fps',target_fps=120)
        self.assertEqual(len(result['parts']),8);self.assertLessEqual(result['total_price'],50000);self.assertEqual(result['fps'],90)
        stretch=result['stretch_alternatives'][0];self.assertGreater(stretch['total_price'],50000);self.assertEqual(stretch['fps'],130)
        self.assertEqual(stretch['budget_shortfall'],stretch['total_price']-50000);self.assertTrue(stretch['over_budget'])
        self.assertTrue(all(v['total_price']<=50000 for v in result['alternatives']))
        self.assertEqual(result['memory_configuration']['modules'],2)
    def test_complete_target_build_keeps_cheapest_adequate_pair(self):
        self.add('GPU','GeForce RTX 4060',15000,3);self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps',side_effect=lambda cpu,gpu,*args:90 if gpu==15000 else 130), patch('app.services.fps_v2.estimate_fps',side_effect=lambda cpu,gpu,*args:90 if (gpu.raw_score if hasattr(gpu,'raw_score') else gpu)==15000 else 130):
            result=self.build(selection_policy='target_fps',target_fps=80,objective='economy')
            balanced=self.build(selection_policy='target_fps',target_fps=80,objective='balanced')
        self.assertEqual(balanced['fps'],130)
        self.assertEqual(balanced['total_price'],49500)
        self.assertEqual(result['total_price'],48500);self.assertEqual(result['fps'],90);self.assertEqual(result['selection_basis'],'target_fps_value_in_budget')
        self.assertIn('80 FPS',result['recommendation_details']['short_reason'])
        self.assertIsNone(result['target_reached']);self.assertTrue(result['target_reached_by_model'])
    def test_cyberpunk_1440p_ddr5_target_120_with_120k_uses_cheaper_sufficient_cpu(self):
        self.db.add_all([Hardware(id=10,type='CPU',name='AMD Ryzen 5 7500F',socket='AM5',raw_score=27000,normalized_score=70),
            Hardware(id=11,type='CPU',name='AMD Ryzen 7 7800X3D',socket='AM5',raw_score=35000,normalized_score=90)])
        self.db.commit()
        self.add('CPU','AMD Ryzen 5 7500F',13000,10)
        self.add('CPU','AMD Ryzen 7 7800X3D',45000,11)
        self.add('motherboard','MSI PRO B650M-B DDR5',11000)
        self.add('memory','DDR5 2x8GB KIT',8000)
        self.add('GPU','GeForce RTX 4060',35000,3)
        self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps',side_effect=lambda cpu,gpu,*args:75 if gpu==15000 else 125), patch('app.services.fps_v2.estimate_fps',side_effect=lambda cpu,gpu,*args:75 if (gpu.raw_score if hasattr(gpu,'raw_score') else gpu)==15000 else 125):
            result=self.build(selection_policy='target_fps',budget=120000,target_fps=120,game='Cyberpunk 2077',mode='1440p_high',socket='AM5',ram_type='DDR5')
        self.assertEqual(len(result['parts']),8);self.assertLessEqual(result['total_price'],120000)
        self.assertEqual(result['fps'],125);self.assertEqual(result['actual_config']['ram_type'],'DDR5')
        self.assertEqual(next(p for p in result['parts'] if p['type']=='CPU')['id'],10)
        self.assertEqual(result['memory_configuration']['modules'],2)

    def test_second_game_sets_the_shared_target_and_context(self):
        def predict(cpu, gpu, game, settings, **kwargs):
            fps = 80 if game == 'Red Dead Redemption 2' else 40
            return {'average_fps': fps, 'result_type': 'estimated_system_fps', 'game': game,
                    'settings': settings, 'technical_details': {'status': 'legacy_profile_estimate'}}

        with patch('app.services.adaptive_fps.predict_adaptive_fps', side_effect=predict):
            result = self.build(additional_games=['Cyberpunk 2077'], target_fps=60,
                                selection_policy='target_fps')
        self.assertEqual(result['fps'], 40)
        self.assertEqual(result['fps_game'], 'Cyberpunk 2077')
        self.assertFalse(result['target_reached_by_model'])
        self.assertEqual([item['fps'] for item in result['game_forecasts']], [80, 40])

    def test_storage_minimum_changes_the_actual_drive(self):
        self.add('storage', 'Samsung 870 EVO 1TB', 3900)
        self.db.commit()
        result = self.build(selection_policy='target_fps', budget=60000, minimum_storage_gb=960)
        self.assertGreaterEqual(result['hardware_metrics']['storage_capacity_gb'], 960)
        self.assertEqual(result['task_requirements']['minimum_storage_gb'], 960)

    def test_partial_respects_storage_minimum_even_without_a_game_profile(self):
        result = self.build(game='Unprofiled fixture game', selection_policy='target_fps',
                            budget=60000, minimum_storage_gb=1920)
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(any(part['type'] == 'storage' for part in result['parts']))
        self.assertTrue(any(part['type'] == 'storage' for part in result['missing_parts']))

    def test_incomplete_low_budget_game_build_does_not_suggest_entry_display_gpu(self):
        self.db.execute(delete(StoreOffer).where(StoreOffer.category=='motherboard'))
        offer = self.db.scalar(select(StoreOffer).where(StoreOffer.category=='GPU'))
        gpu = self.db.get(Hardware, offer.hardware_id)
        gpu.raw_score = 1020
        offer.price_rub = 2500
        for model in ('GeForce GT 420', 'GeForce GT 740', 'GeForce GTX 750'):
            with self.subTest(model=model):
                gpu.name = offer.name = model
                self.db.commit()

                result = self.build(selection_policy='target_fps', budget=40000, target_fps=60)
                self.assertEqual(result['status'], 'partial')
                self.assertFalse(any(part['type'] == 'GPU' for part in result['parts']))
                self.assertTrue(any(part['type'] == 'GPU' for part in result['missing_parts']))

    def test_partial_plan_uses_socket_and_ram_type_of_found_board(self):
        self.db.execute(delete(StoreOffer).where(StoreOffer.category.in_(('CPU', 'memory'))))
        board = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'motherboard'))
        board.name = 'MSI PRO B760M-A DDR5'
        board.attributes = json.dumps({'socket': 'LGA1700', 'ram_type': 'DDR5'})
        self.db.commit()

        result = self.build(selection_policy='target_fps', budget=90000, socket='LGA1700', ram_type='DDR5')
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(any(part['type'] == 'motherboard' for part in result['parts']))
        missing = {part['type']: part['query'] for part in result['missing_parts']}
        self.assertIn('LGA1700', missing['CPU'])
        self.assertIn('DDR5', missing['memory'])
        self.assertNotIn('DDR4', missing['memory'])

    def test_missing_board_does_not_receive_entire_unused_budget(self):
        self.db.execute(delete(StoreOffer).where(StoreOffer.category=='motherboard'));self.db.commit()
        result=self.build(selection_policy='target_fps',budget=120000,target_fps=120)
        self.assertEqual(result['status'],'partial');self.assertNotIn('fps',result)
        board=next(g for g in result['missing_parts'] if g['type']=='motherboard')
        self.assertIsNone(board['budget_limit'])
        self.assertEqual(board['planning_reserve_rub'], 0)
        self.assertGreater(result['budget_plan']['unallocated_budget'],0)

    def test_auto_platform_search_includes_both_ram_generations_and_intel_sockets(self):
        p=BuildRequest(scenario='build',auto_parts=True,budget=120000,game='Cyberpunk 2077',mode='1440p_high',socket='AUTO',ram_type='AUTO',ram_capacity_gb=16,selection_policy='target_fps')
        profiles=platform_candidates(p)
        self.assertIn(('AM5','DDR5'), {(x.socket,x.ram_type) for x in profiles})
        self.assertIn(('AM4','DDR4'), {(x.socket,x.ram_type) for x in profiles})
        self.assertIn(('LGA1700','DDR4'), {(x.socket,x.ram_type) for x in profiles})
        self.assertIn(('LGA1700','DDR5'), {(x.socket,x.ram_type) for x in profiles})

    def test_intel_alternative_contains_its_own_board_and_two_stick_memory(self):
        self.db.add(Hardware(id=20,type='CPU',name='Intel Core i5-12400F',socket='LGA1700',raw_score=19000,normalized_score=52))
        self.db.commit()
        self.add('CPU','Intel Core i5-12400F',9000,20)
        self.add('motherboard','MSI PRO B760M-P DDR4',8000)
        self.add('memory','Kingston Fury 2x8GB DDR4 KIT',7000)
        self.db.commit()
        with patch('app.services.automatic_builds.estimate_fps',side_effect=lambda cpu,gpu,*args:100 if cpu==21000 else 105), patch('app.services.fps_v2.estimate_fps',side_effect=lambda cpu,gpu,*args:100 if (cpu.raw_score if hasattr(cpu,'raw_score') else cpu)==21000 else 105):
            result=self.build(selection_policy='target_fps',budget=60000,target_fps=100,game='Red Dead Redemption 2',mode='1440p_high',socket='AUTO',ram_type='AUTO')
        choices=[result,*result.get('alternatives',[])]
        intel=next((item for item in choices if item.get('actual_config',{}).get('socket')=='LGA1700'),None)
        self.assertIsNotNone(intel)
        self.assertEqual(len(intel['parts']),8)
        self.assertEqual(next(part for part in intel['parts'] if part['type']=='motherboard')['name'],'MSI PRO B760M-P DDR4')
        self.assertEqual(intel['memory_configuration']['modules'],2)

    def test_automatic_socket_can_be_constrained_to_either_memory_generation(self):
        for ram,expected in [('DDR4', {('AM4','DDR4'),('LGA1700','DDR4'),('LGA1200','DDR4')}),
                             ('DDR5', {('AM5','DDR5'),('LGA1700','DDR5'),('LGA1851','DDR5')})]:
            p=BuildRequest(scenario='build',auto_parts=True,budget=120000,game='Cyberpunk 2077',mode='1440p_high',socket='AUTO',ram_type=ram,ram_capacity_gb=16,selection_policy='target_fps')
            self.assertEqual({(x.socket,x.ram_type) for x in platform_candidates(p)},expected)
