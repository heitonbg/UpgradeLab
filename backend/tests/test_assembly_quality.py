"""Reproduce the reported trade-offs in SQLite using synthetic offer prices."""
import json
import os
import statistics
import time
import unittest
from datetime import datetime, timezone
from itertools import product
from unittest.mock import patch

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import Base
from app.db.models import Hardware, StoreOffer
from app.services.builds import BuildRequest, assemble


SCENARIOS = (
    (35000, 'CS2', '1080p_low', 60, 'office', 'Учёба, офис, браузер'),
    (50000, 'CS2', '1080p_low', 120, 'gaming', ''),
    (80000, 'CS2', '1080p_low', 240, 'gaming', ''),
    (120000, 'Cyberpunk 2077', '1440p_high', 60, 'gaming', ''),
    (150000, "Baldur's Gate 3", '1440p_high', 60, 'gaming', ''),
    (150000, "Baldur's Gate 3", '1440p_high', 60, 'programming', 'Программирование и Docker'),
    (200000, 'CS2', '1080p_low', 60, 'rendering', 'Blender и DaVinci Resolve'),
    (250000, 'CS2', '1080p_low', 60, 'local_ai', 'Локальные LLM и генерация изображений'),
    (None, 'Cyberpunk 2077', '4k_high', 120, 'gaming', ''),
    (10000, 'Cyberpunk 2077', '1080p_low', 60, 'gaming', ''),
)


class BuildRoleTests(unittest.TestCase):
    def test_work_alternative_keeps_substantially_faster_gpu_with_equal_memory(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=100000, fit=1.20, gpu_work_index=16973, vram_gb=16, ram_gb=32, storage_gb=1000)
        faster = dict(base, cost=122000, fit=1.26, gpu_work_index=23200)
        roles = value_choices([base, faster], 60, cost=lambda item: item['cost'], fps=lambda item: None,
                              socket=lambda item: 'AM4', fit=lambda item: item['fit'], objective='balanced',
                              work_only=True, resources=lambda item: item)
        self.assertIs(roles[0][1], base)
        self.assertIn(('work', faster), roles)

    def test_balanced_build_can_buy_a_large_fps_gain_above_target(self):
        from app.services.assembly_value import value_choices

        options = [(73230, 261), (79950, 411)]
        roles = value_choices(options, 240, cost=lambda item: item[0], fps=lambda item: item[1],
                              socket=lambda item: 'AM4', fit=lambda item: None, objective='balanced')
        self.assertEqual(roles[0][1], options[1])

    def test_unlimited_economy_keeps_useful_cpu_step_on_the_same_gpu(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=315190, fps=68.91, cpu_mark=45241, ram_gb=32, gpu_id=1)
        cheap = dict(cost=278900, fps=61.74, cpu_mark=9150, ram_gb=32, gpu_id=1)
        stronger = dict(cost=284140, fps=66.27, cpu_mark=19249, ram_gb=32, gpu_id=1)
        roles = value_choices([base, cheap, stronger], 120, cost=lambda v: v['cost'],
                              fps=lambda v: v['fps'], socket=lambda v: 'AM4', fit=lambda v: None,
                              objective='balanced', unlimited=True, resources=lambda v: v)
        self.assertIn(('economy', stronger), roles)

    def test_platform_label_requires_comparable_upgrade_evidence_or_more_ram(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=100000, fps=60, socket='AM4', cpu_mark=20000, ram_gb=32)
        intel = dict(cost=105000, fps=60, socket='LGA1700', upgrade_cpu_mark=42000,
                     cpu_mark=24000, ram_gb=32)
        roles = value_choices([base, intel], 60, cost=lambda v: v['cost'],
                              fps=lambda v: v['fps'], socket=lambda v: v['socket'], fit=lambda v: None,
                              objective='balanced', resources=lambda v: v)
        self.assertEqual(len(roles), 1)

    def test_forecast_keeps_affordable_cpu_headroom_on_the_same_gpu(self):
        from types import SimpleNamespace
        from app.services.automatic_builds import forecast_candidates

        gpu = SimpleNamespace(id=1)
        rows = [(100000, 55.0, 16000, .50), (100900, 55.1, 18000, .50),
                (102000, 55.7, 22000, .50), (126000, 56.0, 28000, .50),
                (132000, 56.2, 40000, .50)]
        options = [(SimpleNamespace(id=i, raw_score=mark), gpu, cost, fps, 0, 0, 0, mark)
                   for i, (cost, fps, mark, _) in enumerate(rows)]
        resources = {(i, 1): {'gpu_id': 1, 'cpu_mark': mark, 'cpu_reserve': reserve, 'ram_gb': 16}
                     for i, (_, _, mark, reserve) in enumerate(rows)}
        for i in range(5, 121):
            option = (SimpleNamespace(id=i, raw_score=16000), SimpleNamespace(id=i + 1),
                      100000, 55.0, 0, 0, 0, 16000)
            options.append(option)
            resources[i, i + 1] = {'gpu_id': i + 1, 'cpu_mark': 16000, 'cpu_reserve': .50, 'ram_gb': 16}
        selected = forecast_candidates(options, 'Cyberpunk 2077', '1440p_high', 60, resources)
        self.assertIn(options[2], selected)

    def test_forecast_shortlist_keeps_roomy_build_near_game_target(self):
        from types import SimpleNamespace
        from app.services.automatic_builds import forecast_candidates

        gpu = SimpleNamespace(id=1)
        options = [(SimpleNamespace(id=i, raw_score=12000 + i * 1000), gpu, 100000 + i * 1000,
                    60 + i * .1, 0, 0, 0, i) for i in range(8)]
        resources = {(i, 1): {'ram_gb': 32, 'storage_gb': 1000 if i == 4 else 512,
                              'storage_interface': 'NVMe'} for i in range(8)}
        for i in range(2, 116):
            options.append((options[0][0], SimpleNamespace(id=i), *options[0][2:]))
            resources[0, i] = resources[0, 1]
        self.assertIn(options[4], forecast_candidates(options, 'Cyberpunk 2077', '4k_high', 60, resources))

    def test_balanced_keeps_meaningful_cpu_headroom_at_similar_total_cost(self):
        from app.services.assembly_value import value_choices
        weak = dict(cost=100000, fps=59, gpu_id=1, cpu_mark=14000, cpu_reserve=.8)
        stronger = dict(cost=104000, fps=60, gpu_id=1, cpu_mark=22000, cpu_reserve=.85)
        picks = value_choices([weak, stronger], 120, cost=lambda v: v['cost'], fps=lambda v:v['fps'],
                              socket=lambda v:'AM4', fit=lambda v:None, objective='balanced',
                              resources=lambda v:v)
        self.assertIs(picks[0][1], stronger)

    def test_strategy_winner_cannot_bypass_meaningful_alternative_filter(self):
        from app.services.adaptive_builds import label_strategy_choice

        balanced, cheaper, faster = object(), object(), object()
        roles = [('balanced', balanced), ('economy', cheaper), ('performance_alternative', faster)]
        label_strategy_choice(roles, 'performance', cheaper)
        label_strategy_choice(roles, 'performance', object())
        self.assertEqual(roles[1], ('economy', cheaper))
        label_strategy_choice(roles, 'performance', faster)
        self.assertEqual(roles[2], ('performance', faster))

    def test_platform_alternative_depends_on_actual_upgrade_resources_for_any_socket(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=100000, fps=60, socket='AM4', upgrade_cpu_mark=30000, ram_gb=32)
        intel = dict(cost=108000, fps=60, socket='LGA1700', upgrade_cpu_mark=42000, ram_gb=32)
        am5 = dict(cost=110000, fps=60, socket='AM5', upgrade_cpu_mark=32000, ram_gb=32)
        options = [base, am5, intel]
        roles = value_choices(options, 60, cost=lambda v:v['cost'], fps=lambda v:v['fps'],
                              socket=lambda v:v['socket'], fit=lambda v:None,
                              resources=lambda v:v, objective='balanced')
        self.assertEqual(roles, [('minimum', base), ('future', intel)])

    def test_unlimited_budget_omits_low_fps_sidegrade_even_at_a_large_discount(self):
        from app.services.assembly_value import value_choices

        options = [(94000, 26), (284000, 66), (660000, 94)]
        roles = value_choices(options, 120, cost=lambda v:v[0], fps=lambda v:v[1],
                              socket=lambda v:'AM4', fit=lambda v:None, objective='balanced', unlimited=True)
        self.assertEqual(roles[0][1], options[1])
        self.assertNotIn(options[0], [item for _, item in roles])

    def test_work_economy_requires_observed_resources_when_the_score_gap_is_large(self):
        from app.services.assembly_value import value_choices

        options = [dict(cost=95000, fit=1.1, meets_work_profile=False),
                   dict(cost=103000, fit=1.25, meets_work_profile=True),
                   dict(cost=142000, fit=1.57, meets_work_profile=True)]
        roles = value_choices(options, 60, cost=lambda v: v['cost'], fps=lambda v: None,
                              socket=lambda v: 'AM4', fit=lambda v: v['fit'], resources=lambda v: v,
                              objective='balanced', work_only=True)
        self.assertEqual(roles, [('balanced', options[2]), ('economy', options[1])])


def seed_catalog(db):
    hardware = [
        ('CPU', 'AMD Ryzen 3 3200G', 'AM4', 7200, 4, None, 5180),
        ('CPU', 'AMD Ryzen 5 4500', 'AM4', 16100, 6, None, 6200),
        ('CPU', 'AMD Ryzen 5 5600', 'AM4', 21500, 6, None, 9800),
        ('CPU', 'AMD Ryzen 7 5700X', 'AM4', 26600, 8, None, 13410),
        ('CPU', 'AMD Ryzen 9 5950X', 'AM4', 45400, 16, None, 33500),
        ('CPU', 'AMD Ryzen 7 8700F', 'AM5', 30700, 8, None, 17400),
        ('CPU', 'Intel Core i3-14100', 'LGA1700', 14900, 4, None, 14000),
        ('CPU', 'Intel Core i9-13900F', 'LGA1700', 47800, 24, None, 44500),
        ('GPU', 'GeForce GT 710', None, 640, None, 2, 4460),
        ('GPU', 'GeForce GTX 1660 SUPER', None, 12800, None, 6, 15100),
        ('GPU', 'GeForce RTX 3070 Ti', None, 22600, None, 8, 76500),
        ('GPU', 'GeForce RTX 5060', None, 20300, None, 8, 48900),
        ('GPU', 'Radeon RX 9060 XT 16GB', None, 22200, None, 16, 85000),
        ('GPU', 'GeForce RTX 5070', None, 28678, None, 12, 118000),
        ('GPU', 'GeForce RTX 5060 Ti 16GB', None, 23200, None, 16, 106000),
        ('GPU', 'GeForce RTX 5080', None, 36000, None, 16, 228000),
        ('GPU', 'GeForce RTX 4090', None, 38500, None, 24, 785000),
    ]
    now = datetime.now(timezone.utc)

    def offer(category, name, price, hardware_id=None, **attributes):
        db.add(StoreOffer(category=category, name=name, price_rub=price, hardware_id=hardware_id,
                          source='regard', url=f'https://www.regard.ru/product/{len(db.new) + 1000}/fixture',
                          condition='new', attributes=json.dumps(attributes), observed_at=now, origin='feed'))

    for ident, (category, name, socket, mark, cores, vram, price) in enumerate(hardware, 1):
        db.add(Hardware(id=ident, type=category, name=name, socket=socket, raw_score=mark,
                        normalized_score=50, cores=cores, vram=vram))
        offer(category, name, price, ident)
    for name in ('ASRock B450M-HDV R4.0 DDR4', 'Gigabyte B550M DDR4', 'MSI PRO H610M-E DDR4',
                 'MSI PRO B650M-B DDR5'):
        offer('motherboard', name, 6200 if '450' in name else 10000 if '650' not in name else 14000,
              video_outputs=['HDMI'], m2_nvme=True)
    for name, price in (('DDR4 2x8GB 3200', 8900), ('DDR4 2x16GB 3200', 14800), ('DDR5 2x16GB 5200', 18700)):
        offer('memory', name, price)
    for name, price in (('Samsung 870 EVO 500GB', 3300), ('Samsung 870 EVO 1TB', 6200),
                        ('Samsung 870 EVO 2TB', 12500)):
        offer('storage', name, price)
    for name, price in (('DeepCool PK550D 550W', 3800), ('MSI MAG A650BN 650W', 4500),
                        ('MSI MAG A750GL 750W', 6800), ('DeepCool PN850M 850W', 9800)):
        offer('psu', name, price)
    offer('case', 'DeepCool CC560', 3800, max_cooler_height_mm=165)
    offer('cooler', 'DeepCool AG400', 1800)
    offer('cooler', 'Thermalright Peerless Assassin 120 SE', 4800)
    db.commit()


def scenario(db, number, **overrides):
    budget, game, mode, target, purpose, task = SCENARIOS[number - 1]
    request = dict(scenario='build', auto_parts=True, budget=budget, target_fps=target, game=game,
                   mode=mode, socket='AUTO', ram_type='AUTO', ram_capacity_gb=16, price_sources=['regard'],
                   selection_policy='target_fps', catalog_only=True, allow_store_fallback=False,
                   purpose=purpose, task_description=task, include_games=number == 6)
    with patch('app.services.builds.search_offers', side_effect=AssertionError('Network lookup')), \
            patch.object(settings, 'offers_browser_enabled', False):
        return assemble(BuildRequest(**(request | overrides)), db)


class AssemblyQualityTests(unittest.TestCase):
    def test_cpu_render_can_buy_storage_without_a_discrete_card(self):
        result = scenario(self.db, 7, task_description='Blender CPU-рендеринг',
                          selected_cpu_id=7, socket='LGA1700', ram_type='DDR4',
                          allow_platform_change=False)
        self.assertTrue(result.get('integrated_graphics'))
        self.assertGreaterEqual(result['work_assessment']['storage_gb'], 960)

    def test_pragmata_discrete_draft_beats_confirmed_office_fallback(self):
        self.pragmata_catalog()
        for offer in self.db.scalars(select(StoreOffer).where(StoreOffer.category == 'GPU')):
            offer.origin = 'product_page'
        self.db.commit()
        for budget in (80000, 150000, 300000):
            result = scenario(self.db, 2, game='Pragmata', budget=budget, mode='1080p_high')
            self.assertFalse(result.get('gaming_fallback'))
            self.assertTrue(any(part['type'] == 'GPU' for part in result['parts']))
            self.assertEqual(result['status'], 'draft')
            self.assertFalse(result['purchase_ready'])
            self.assertLessEqual(result['total_price'], budget)

    def pragmata_catalog(self):
        from pathlib import Path
        data = json.loads((Path(__file__).parents[1] / 'seed_data.json').read_text(encoding='utf-8'))
        names = {'Intel Core i7-8700 @ 3.20GHz', 'AMD Ryzen 5 5500',
                 'GeForce RTX 2060 SUPER', 'Radeon RX 6600'}
        for kind in ('CPU', 'GPU'):
            for row in data[kind.lower() + 's']:
                if row['name'] in names:
                    self.db.add(Hardware(type=kind, name=row['name'], raw_score=row['score'], normalized_score=50))
        self.db.commit()

    def test_pragmata_repeated_higher_resolution_reconsiders_gpu(self):
        from app.services.steam_storage import local_game
        self.pragmata_catalog()
        def run(mode, budget):
            result = scenario(self.db, 2, game=local_game('PRAGMATA')['id'], mode=mode, budget=budget)
            self.assertEqual(result['mode'], mode)
            self.assertLessEqual(result['total_price'], budget)
            self.assertIsNone(result['fps'])
            return result['recommendation_details']['benchmarks']['GPU']['mark']
        low = run('1080p_high', 150000)
        self.assertGreater(run('4k_high', 300000), low)
        self.assertEqual(run('1080p_high', 150000), low)

    def test_pragmata_recommended_guides_build_without_system_fps(self):
        from app.services.steam_storage import local_game, request_requirements, claim, finish_task, read_status
        self.pragmata_catalog()
        game = local_game('PRAGMATA')
        rec = game['recommended_requirements']
        html = (f"<b>Processor:</b> {rec['cpu']} <b>Memory:</b> 16 GB RAM "
                f"<b>Graphics:</b> {rec['gpu']} <b>Additional Notes:</b> "
                'Estimated performance when set to "Balanced" preset: 1080p/60 fps.')
        with patch.object(settings, 'steam_requirements_enabled', True):
            request_requirements(self.db, game['id'])
            finish_task(self.engine, claim(self.engine, 'test'), 'test',
                        {'name': 'PRAGMATA', 'pc_requirements': {'recommended': html}}, 3357650)
            level = read_status(self.db, game['id'])['requirements']['recommended']
            self.assertTrue(level['fully_resolved'])
            self.assertEqual(level['target_preset'], 'balanced')
            self.assertEqual(level['ram_gb'], 16)
            for budget in (150000, 300000, None):
                result = scenario(self.db, 2, game=game['id'], mode='1080p_high', budget=budget)
                self.assertFalse(result.get('gaming_fallback'))
                parts = {p['type']: p for p in result['parts']}
                for kind in ('CPU', 'GPU'):
                    self.assertGreaterEqual(self.db.get(Hardware, parts[kind]['id']).raw_score,
                                            level[kind.lower()+'_match']['reference_'+kind.lower()+'_mark'])
                self.assertIsNone(result['fps'])
                self.assertIsNone(result['target_reached_by_model'])
                self.assertEqual(result['selection_basis'], 'recommended_requirements')
                self.assertIn('рекомендован', result['recommendation_details']['short_reason'])
                self.assertEqual(result['recommendation_details']['game_requirements'][0]['vram_gb'], 8)

    def test_local_pragmata_can_start_selection_during_refresh(self):
        from sqlalchemy.orm import sessionmaker
        from app.services.steam_storage import wait_for_search_requirements
        self.pragmata_catalog()
        with patch.object(settings, 'steam_requirements_enabled', True), \
                patch.object(settings, 'steam_worker_enabled', True), \
                patch('time.sleep', side_effect=AssertionError('unnecessary wait')):
            state = wait_for_search_requirements(sessionmaker(self.engine), 'Pragmata', self.fail, assembly=True)
            self.assertTrue(state['refresh_pending'])
            result = scenario(self.db, 2, game='Pragmata', mode='1080p_high', budget=150000)
            self.assertEqual(result['selection_basis'], 'recommended_requirements')
            self.assertEqual(result['recommendation_details']['game_requirements'][0]['ram_gb'], 16)
            self.assertIsNone(result['fps'])

    def test_office_prefers_faster_cpu_when_the_whole_build_is_affordable(self):
        cpu = self.db.scalar(select(StoreOffer).where(StoreOffer.name == 'Intel Core i3-14100'))
        cpu.price_rub = 8800
        self.db.commit()
        build = scenario(self.db, 1, budget=50000, include_stretch=False)
        self.assertIn('14100', next(part['name'] for part in build['parts'] if part['type'] == 'CPU'))

    def test_automatic_case_filter_excludes_weak_and_unavailable_cases(self):
        from types import SimpleNamespace
        from app.services.gaming_selection import gaming_cases

        def case(name, price, attrs='{}'):
            return SimpleNamespace(name=name, price_rub=price, condition='new', attributes=attrs)
        good = case('Корпус AeroCool Menace Saturn RGB Black', 3000)
        rows = [good, case('Корпус ExeGate BAA-403', 1000), case('Корпус AeroCool Skribble-G-BK-v1', 3810),
                case('Корпус Zalman P40 Prism White', 4200, '{"catalog_import":{"availability":"out_of_stock"}}')]
        for style in ('budget', 'any', 'gaming', 'minimal'):
            self.assertEqual(gaming_cases(rows, 80000, style), [good])

    def test_office_build_prefers_a_roomy_case_at_a_small_premium(self):
        compact = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        self.db.add(StoreOffer(category='case', name='Корпус Montech AIR 903 BASE Black',
                               price_rub=compact.price_rub + 600, source='regard',
                               url='https://www.regard.ru/product/9030/fixture', condition='new',
                               attributes='{}', observed_at=compact.observed_at, origin='feed'))
        self.db.commit()
        build = scenario(self.db, 1, budget=50000, case_style='any', include_stretch=False)
        self.assertTrue(build['integrated_graphics'])
        self.assertIn('AIR 903 BASE', next(part['name'] for part in build['parts'] if part['type'] == 'case'))

    def test_local_ai_can_choose_a_geforce_over_rtx_2000_ada(self):
        ada_id = self.add_gpu('RTX 2000 Ada Generation', 16973, 16, 58000)
        geforce = self.db.scalar(select(StoreOffer).where(StoreOffer.name == 'GeForce RTX 5060 Ti 16GB'))
        geforce.price_rub = 58000
        self.db.execute(delete(StoreOffer).where(StoreOffer.category == 'GPU',
                                                StoreOffer.hardware_id.not_in((ada_id, geforce.hardware_id))))
        self.db.commit()
        build = scenario(self.db, 8, budget=150000, task_description='Локальные LLM, CUDA, от 16 ГБ VRAM',
                         include_stretch=False)
        self.assertEqual(next(part['name'] for part in build['parts'] if part['type'] == 'GPU'),
                         'GeForce RTX 5060 Ti 16GB')

    def test_existing_nvme_can_gain_capacity_without_changing_other_parts(self):
        from types import SimpleNamespace
        from app.services.automatic_builds import prefer_capacity_drive

        def drive(price, capacity, interface):
            return SimpleNamespace(price_rub=price, capacity_gb=capacity, interface=interface)

        small = drive(3200, 512, 'NVMe')
        upgrade = drive(4900, 1000, 'NVMe')
        sata = drive(4100, 1000, 'SATA')
        spec = lambda item: vars(item)
        self.assertIs(prefer_capacity_drive(small, [sata, upgrade], spec, 1000, 1700), upgrade)
        self.assertIs(prefer_capacity_drive(small, [sata, upgrade], spec, 1000, 1699), small)

    def test_balanced_gaming_prefers_compatible_nvme_with_small_premium(self):
        sata = self.db.scalar(select(StoreOffer).where(StoreOffer.name == 'Samsung 870 EVO 500GB'))
        self.db.add(StoreOffer(category='storage', name='Samsung 980 500GB NVMe',
                               price_rub=sata.price_rub + 350, source='regard',
                               url='https://www.regard.ru/product/9001/fixture', condition='new',
                               attributes='{}', observed_at=sata.observed_at, origin='feed'))
        self.db.commit()
        build = scenario(self.db, 3, include_stretch=False)
        drive = next(part for part in build['parts'] if part['type'] == 'storage')
        self.assertEqual(drive['quality']['interface'], 'NVMe')

    def setUp(self):
        self.engine = create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        seed_catalog(self.db)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def add_gpu(self, name, score, vram, price):
        gpu = Hardware(type='GPU', name=name, raw_score=score, normalized_score=50, vram=vram)
        self.db.add(gpu)
        self.db.flush()
        self.db.add(StoreOffer(hardware_id=gpu.id, category='GPU', name=name, price_rub=price,
                               source='regard', url=f'https://www.regard.ru/product/{2000 + gpu.id}/fixture',
                               condition='new', attributes='{}', observed_at=datetime.now(timezone.utc), origin='feed'))
        self.db.commit()
        return gpu.id

    def test_strategies_share_one_search_per_platform(self):
        from app.services import adaptive_builds, assembly_value

        with patch.object(adaptive_builds, 'assemble_auto', wraps=adaptive_builds.assemble_auto) as solve, \
                patch.object(assembly_value, 'value_choices', wraps=assembly_value.value_choices) as rank:
            result = scenario(self.db, 6)
        profiles = [(call.args[0].socket, call.args[0].ram_type) for call in solve.call_args_list]
        self.assertTrue(profiles)
        self.assertEqual(len(profiles), len(set(profiles)))
        calls = rank.call_args_list[-3:]
        self.assertEqual([call.kwargs['objective'] for call in calls], ['balanced', 'economy', 'performance'])
        self.assertTrue(all(call.args[0] is calls[0].args[0] for call in calls))
        self.assertEqual(result['build_role'], 'balanced')

    def test_build_reuses_physical_fit_across_cpu_pairs(self):
        from app.services import automatic_builds

        with patch.object(automatic_builds, 'physical_fit', wraps=automatic_builds.physical_fit) as check:
            result = scenario(self.db, 4, socket='AM4', ram_type='DDR4',
                              allow_platform_change=False, include_stretch=False)
        self.assertIn(result['status'], ('complete', 'draft'))
        keys = [tuple(part.id if part is not None else None for part in call.args)
                for call in check.call_args_list]
        self.assertTrue(keys)
        from collections import Counter
        # A selected build may run its final evidence check again.
        self.assertLessEqual(max(Counter(keys).values()), 2)

    def test_local_stretch_reuses_one_catalog_read(self):
        from sqlalchemy import event

        reads = []
        def capture(conn, cursor, statement, params, context, many):
            if 'FROM store_offers' in statement and 'ORDER BY store_offers.price_rub' in statement:
                reads.append(statement)

        event.listen(self.engine, 'before_cursor_execute', capture)
        try:
            result = scenario(self.db, 4, include_stretch=True, pricing_mode='offers')
        finally:
            event.remove(self.engine, 'before_cursor_execute', capture)
        self.assertGreater(result['stretch_search_budget_cap'], 120000)
        self.assertEqual(len(reads), 1)

    def test_4k_balance_buys_cpu_reserve_with_a_small_full_build_premium(self):
        request = dict(selected_gpu_id=16, socket='AM4', ram_type='DDR4', allow_platform_change=False)
        minimum = scenario(self.db, 9, objective='economy', **request)
        balanced = scenario(self.db, 9, **request)
        self.assertEqual(next(p['id'] for p in balanced['parts'] if p['type']=='GPU'), 16)
        self.assertGreater(next(p['id'] for p in balanced['parts'] if p['type']=='CPU'),
                           next(p['id'] for p in minimum['parts'] if p['type']=='CPU'))
        self.assertLessEqual(balanced['total_price'], minimum['total_price'] * 1.15)

    def test_bg3_can_buy_more_cpu_reserve_without_requiring_a_new_socket(self):
        gpu = self.add_gpu('GeForce RTX 3070', 21730, 8, 46000)
        request = dict(selected_gpu_id=gpu, socket='AM4', ram_type='DDR4', allow_platform_change=False)
        minimum = scenario(self.db, 5, objective='economy', **request)
        balanced = scenario(self.db, 5, **request)
        self.assertEqual(next(p['id'] for p in minimum['parts'] if p['type']=='CPU'), 2)
        self.assertIn(next(p['id'] for p in balanced['parts'] if p['type']=='CPU'), (3, 4))
        self.assertTrue(balanced['target_reached_by_model'])

    def test_render_and_editing_preserve_a_useful_gpu_upgrade(self):
        self.add_gpu('GeForce RTX 2060 SUPER', 16500, 8, 28000)
        result = scenario(self.db, 7)
        choices = [result, *result['alternatives']]
        self.assertTrue(any(v['work_assessment']['vram_gb'] >= 12 and v['total_price'] <= 200000
                            for v in choices))
        self.assertTrue(all(v['fps'] is None for v in choices))

    def test_sub_50000_gaming_considers_affordable_discrete_gpu(self):
        result = scenario(self.db, 2)
        self.assertFalse(result.get('gaming_fallback'))
        self.assertTrue(any(part['type'] == 'GPU' for part in result['parts']))

    def test_office_understands_tasks_from_the_browser_form(self):
        result = scenario(self.db, 1, purpose='programming')
        self.assertTrue(result['integrated_graphics'])
        self.assertTrue(result['display_output_confirmed'])
        self.assertEqual(len(result['parts']), 7)
        self.assertNotIn('GPU', {part['type'] for part in result['parts']})

    def test_known_missing_video_output_excludes_office_board(self):
        for row in self.db.scalars(select(StoreOffer).where(StoreOffer.category == 'motherboard')):
            row.attributes = '{"video_outputs":[]}'
        self.db.commit()
        result = scenario(self.db, 1)
        self.assertEqual(result['status'], 'partial')
        self.assertNotIn('motherboard', {part['type'] for part in result['parts']})

    def test_partial_office_can_show_priced_integrated_build_above_budget(self):
        result = scenario(self.db, 1, budget=31000)
        self.assertEqual(result['status'], 'partial')
        self.assertNotIn('total_price', result)
        above = result['stretch_alternatives'][0]
        self.assertTrue(above['integrated_graphics'])
        self.assertEqual(above['total_price'] - 31000, result['found_full_build_shortfall_rub'])
        self.assertEqual(above['status'], 'draft')

    def test_unknown_vram_never_confirms_recommended_fit(self):
        from app.services.assembly_value import requirement_fit
        refs = [dict(cpu_mark=100, gpu_mark=100, ram_gb=16, vram_gb=6)]
        self.assertEqual(requirement_fit(refs, 100, 100, 16, None)[1], 'unknown')
        self.assertEqual(requirement_fit(refs, 100, 100, 16, 4)[1], 'below')
        self.assertEqual(requirement_fit(refs, 100, 100, 16, 8)[1], 'meets_reference')

    def test_partial_gaming_build_keeps_the_over_budget_option_separate(self):
        result = scenario(self.db, 2, budget=45000)
        self.assertFalse(result['gaming_fallback'])
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result.get('integrated_graphics'))
        self.assertIsNone(result.get('fps'))
        alternative = result['stretch_alternatives'][0]
        self.assertGreater(alternative['total_price'], 45000)
        self.assertGreaterEqual(alternative['fps'], 120)
        self.assertTrue(alternative['over_budget'])

    def test_local_ai_buys_vram_before_cpu_mark(self):
        result = scenario(self.db, 8)
        gpu = next(part for part in result['parts'] if part['type'] == 'GPU')
        self.assertGreaterEqual(self.db.get(Hardware, gpu['id']).vram, 16)

    def test_cpu_rendering_can_choose_more_cores_over_a_cheap_apu(self):
        tower = self.db.scalar(select(StoreOffer).where(StoreOffer.name.like('Thermalright%')))
        tower.name = 'Thermalright Phantom Spirit 120 SE'
        self.db.commit()
        result = scenario(self.db, 7, task_description='Blender CPU-рендеринг', socket='AM4',
                          ram_type='DDR4', allow_platform_change=False)
        self.assertIsNone(result.get('fps'))
        self.assertGreaterEqual(result['work_assessment']['cpu_cores'], 6)
        self.assertTrue(any('CPU-рендеринга' in note for note in result['work_assessment']['notes']))

    def test_unlimited_budget_rejects_small_gain_at_multiple_of_price(self):
        result = scenario(self.db, 9)
        self.assertLess(result['total_price'], 500000)
        self.assertIsNone(result['remaining_budget'])

    def test_correcting_case_fit_retains_the_4k_memory_and_storage_profile(self):
        case = self.db.scalar(select(StoreOffer).where(StoreOffer.category == 'case'))
        case.attributes = '{"max_gpu_length_mm":250,"max_cooler_height_mm":165}'
        gpu = self.db.scalar(select(StoreOffer).where(StoreOffer.hardware_id == 16))
        gpu.attributes = '{"length_mm":330}'
        self.db.add(StoreOffer(category='case', name='Корпус DeepCool CH510', price_rub=6500,
                               source='regard', url='https://www.regard.ru/product/1100/fixture',
                               condition='new', attributes='{"max_gpu_length_mm":360,"max_cooler_height_mm":165}',
                               observed_at=datetime.now(timezone.utc), origin='feed'))
        self.db.commit()
        result = scenario(self.db, 9, selected_cpu_id=4, selected_gpu_id=16, socket='AM4',
                          ram_type='DDR4', allow_platform_change=False)
        parts = {part['type']: part for part in result['parts']}
        self.assertIn('CH510', parts['case']['name'])
        self.assertEqual(result['memory_configuration']['capacity_gb'], 32)
        self.assertGreaterEqual(parts['storage']['quality']['capacity_gb'], 1000)

    def test_low_budget_has_no_fictional_missing_part_allocations(self):
        result = scenario(self.db, 10)
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(any(gap.get('planning_reserve_rub') for gap in result['missing_parts']))
        self.assertIsNone(result.get('fps'))
        self.assertEqual(result['reason_code'], 'insufficient_budget')

    def test_no_catalog_and_explicit_filters_have_different_reasons(self):
        filtered = scenario(self.db, 3, condition='used')
        self.assertEqual(filtered['reason_code'], 'request_filters')
        self.db.execute(delete(StoreOffer))
        self.db.commit()
        empty = scenario(self.db, 3)
        self.assertEqual(empty['reason_code'], 'insufficient_offers')
        self.assertEqual(empty['parts'], [])

    def test_forecast_shortlist_keeps_an_affordable_cpu_close_to_peak_fps(self):
        from types import SimpleNamespace
        from app.services.automatic_builds import forecast_candidates

        costs = (80000, 85000, 100000, 104000, 125000)
        fps = (44, 47, 57, 58, 58.5)
        cpus = [SimpleNamespace(id=n, raw_score=10000+n*3000) for n in range(5)]
        gpus = [SimpleNamespace(id=n) for n in range(25)]
        options = [(cpu, gpu, costs[cpu.id], fps[cpu.id], 0, 0, 0, cpu.raw_score)
                   for cpu, gpu in product(cpus, gpus)]
        shortlist = forecast_candidates(options, 'Cyberpunk 2077', '1440p_high', 60)
        self.assertEqual({row[1].id for row in shortlist if row[0].id == 2}, {gpu.id for gpu in gpus})

    def test_exact_oracle_enumerates_small_full_builds_for_several_targets(self):
        from app.services.adaptive_fps import predict_adaptive_fps
        from app.services.assembly_policy import cooling_requirement, psu_requirement
        from app.services.automatic_builds import board_matches, cpu_board_matches
        from app.services.component_quality import quality_check
        from app.services.physical_fit import physical_fit
        from app.services.technical_evidence import psu_status

        self.db.execute(delete(StoreOffer).where(
            StoreOffer.hardware_id.is_not(None), StoreOffer.hardware_id.not_in((2, 3, 4, 10, 12))))
        self.db.execute(delete(StoreOffer).where(StoreOffer.category == 'memory', ~StoreOffer.name.like('DDR4 2x8%')))
        self.db.commit()
        pools = []
        for category in ('CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler'):
            pools.append(list(self.db.scalars(select(StoreOffer).where(StoreOffer.category == category))))
        feasible = []
        platform = BuildRequest(scenario='build', game='CS2', mode='1080p_low',
                                socket='AM4', ram_type='DDR4', ram_capacity_gb=16)
        for cpu_offer, gpu_offer, board, ram, ssd, psu, case, cooler in product(*pools):
            cpu, gpu = (self.db.get(Hardware, row.hardware_id) for row in (cpu_offer, gpu_offer))
            cooling = quality_check(cooler, 'AM4')[0]
            if (not board_matches(board, platform)
                    or not cpu_board_matches(cpu, board, for_new_pair=True)
                    or quality_check(psu)[0]['watts'] < psu_requirement(cpu, gpu)
                    or not cooling or cooling['cooling_class'] < cooling_requirement(cpu)
                    or psu_status(psu, cpu, gpu)['status'] == 'incompatible'
                    or physical_fit(board, gpu_offer, case, psu, cooler)['status'] == 'incompatible'):
                continue
            price = sum(row.price_rub for row in (cpu_offer, gpu_offer, board, ram, ssd, psu, case, cooler))
            fps = predict_adaptive_fps(cpu, gpu, 'CS2', {
                'resolution': '1080p', 'preset': 'low', 'ram_type': 'DDR4',
                'ram_channels': 2, 'ram_capacity_gb': 16,
            })['average_fps']
            feasible.append((price, fps))
        for budget, target in ((52000, 240), (91000, 280), (105000, 310)):
            with self.subTest(budget=budget, target=target):
                expected = min(price for price, fps in feasible if price <= budget and fps >= target)
                result = scenario(self.db, 3, budget=budget, target_fps=target, socket='AM4',
                                  ram_type='DDR4', allow_platform_change=False, include_stretch=False,
                                  objective='economy')
                self.assertEqual(result['total_price'], expected)
                self.assertGreaterEqual(result['fps_result']['average_fps'], target)
                balanced = scenario(self.db, 3, budget=budget, target_fps=target, socket='AM4',
                                    ram_type='DDR4', allow_platform_change=False, include_stretch=False)
                self.assertLessEqual(balanced['total_price'], min(budget, expected * 1.12))
                self.assertGreaterEqual(balanced['fps_result']['average_fps'], target)
                if balanced['total_price'] > expected:
                    self.assertGreaterEqual(balanced['fps_result']['average_fps'],
                                            result['fps_result']['average_fps'] * 1.20)

    @unittest.skipUnless(os.environ.get('UPGRADELAB_ASSEMBLY_MATRIX'), 'opt-in timing matrix')
    def test_timing_matrix(self):
        for number in range(1, len(SCENARIOS) + 1):
            elapsed = []
            for _ in range(3):
                start = time.perf_counter()
                result = scenario(self.db, number)
                elapsed.append(time.perf_counter() - start)
            print(json.dumps({
                'scenario': number, 'status': result.get('status'), 'platform': result.get('actual_config'),
                'price': result.get('total_price'), 'fps': result.get('fps'),
                'parts': {part['type']: part['name'] for part in result.get('parts', [])},
                'work': result.get('work_assessment'), 'alternatives': len(result.get('alternatives', [])),
                'stretch': len(result.get('stretch_alternatives', [])),
                'median_seconds': round(statistics.median(elapsed), 4),
            }, ensure_ascii=True), flush=True)
