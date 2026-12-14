import unittest
from types import SimpleNamespace

from app.services.assembly_policy import cooling_requirement, psu_requirement
from app.services.assembly_value import task_profile, work_fit


def cpu(name, score=38000):
    return SimpleNamespace(name=name, raw_score=score, cores=14, socket='LGA1700')


def gpu(name, vram, score=25000):
    return SimpleNamespace(name=name, raw_score=score, vram=vram)


def tasks(text, purpose='local_ai'):
    return task_profile(SimpleNamespace(task_description=text, purpose=purpose, workload='cpu_work'))


class PlatformQualityTests(unittest.TestCase):
    def test_pro_5755g_is_supported_by_prime_b550m_a(self):
        from app.services.automatic_builds import cpu_board_matches
        self.assertTrue(cpu_board_matches(cpu('AMD Ryzen 7 PRO 5755G'),
                        SimpleNamespace(name='ASUS PRIME B550M-A'), for_new_pair=True))

    def test_performance_alternative_keeps_storage_when_close(self):
        from app.services.assembly_value import value_choices
        # Observations from the offline Regard replay.
        options = [dict(price=115680, fps=64.27, storage_gb=1000),
                   dict(price=123480, fps=70.07, storage_gb=960),
                   dict(price=149970, fps=73.39, storage_gb=512)]
        def choices(target):
            return value_choices(options, target, cost=lambda o:o['price'], fps=lambda o:o['fps'],
                                 socket=lambda o:'AM4', fit=lambda o:None,
                                 resources=lambda o:o, objective='balanced')
        self.assertIn(('performance_alternative', options[1]), choices(60))
        self.assertIs(choices(73)[0][1], options[2])

    def test_rx560_retail_offer_must_not_inherit_rx560x_scores(self):
        from app.services.offers import consistent_hardware_title
        from app.services.catalog_import import model_match
        offer = 'Видеокарта AMD Radeon RX 560 AFOX 4GB (AFRX560-4096D5H7-V2)'
        plain = SimpleNamespace(type='GPU', name='Radeon RX 560', vram=None, id=1)
        other = SimpleNamespace(type='GPU', name='Radeon RX 560X', vram=4, id=2)
        self.assertFalse(consistent_hardware_title(offer, other, 'GPU'))
        self.assertEqual(model_match([plain, other], {'category':'GPU', 'title':offer}), (1, 'matched'))

    def test_alternate_budget_board_and_ultra_plus(self):
        from app.services.assembly_policy import cpu_turbo_power
        from app.services.automatic_builds import cpu_board_matches
        from app.services.platform_quality import board_profile
        self.assertEqual(cpu_turbo_power(cpu('Intel Core Ultra 7 270K Plus')), 250)
        self.assertIsNone(cpu_turbo_power(cpu('Intel Core Ultra 7 270K')))
        self.assertFalse(cpu_board_matches(cpu('Intel Core i5-14400'),
                         SimpleNamespace(name='Biostar H610MHP 2.0'), for_new_pair=True))
        self.assertTrue(board_profile('MSI PRO B760M-A WIFI DDR4')['vrm_heatsink'])
        self.assertIsNone(board_profile('MSI PRO B760M-A WIFI DDR4 rev. 9'))

    def test_december_turbo_power_and_vrm_screen(self):
        from app.services.assembly_policy import cpu_turbo_power
        from app.services.automatic_builds import cpu_board_matches
        weak = SimpleNamespace(name='Материнская плата Biostar H610MHC 2.0, Socket1700, Intel H610')
        cooled = SimpleNamespace(name='Материнская плата MSI PRO B760M-A DDR4 II')
        for name, watts in [('i5-13600', 154), ('i5-14400', 148), ('i9-13900KF', 253)]:
            chip = cpu('Intel Core ' + name)
            self.assertEqual(cpu_turbo_power(chip), watts)
            self.assertFalse(cpu_board_matches(chip, weak, for_new_pair=True))
            self.assertTrue(cpu_board_matches(chip, cooled, for_new_pair=True))
            self.assertTrue(cpu_board_matches(chip, weak))
        self.assertEqual(cpu_turbo_power(cpu('Intel Core Ultra 5 230F')), 121)
        self.assertTrue(cpu_board_matches(cpu('Intel Core i5-12400F'), weak, for_new_pair=True))
        self.assertFalse(cpu_board_matches(cpu('AMD Ryzen 9 7950X'),
                         SimpleNamespace(name='MSI B650M GAMING WIFI, AM5'), for_new_pair=True))

    def test_legacy_gt240_cannot_fill_a_new_workstation(self):
        from app.services.automatic_builds import legacy_entry_gpu
        self.assertTrue(legacy_entry_gpu('GeForce GT 240'))
        self.assertFalse(legacy_entry_gpu('GeForce RTX 4070'))

    def test_desktop_case_cannot_take_a_tower_or_atx_components(self):
        from app.services.physical_fit import physical_fit
        case = SimpleNamespace(name='ExeGate MI-302U (EX298790RUS)', attributes='{}')
        board = SimpleNamespace(name='Gigabyte B860 Gaming X WIFI6E', attributes='{"form_factor":"ATX"}')
        cooler = SimpleNamespace(name='Кулер DeepCool AG400', attributes='{}')
        supply = SimpleNamespace(name='ATX', attributes='{"form_factor":"ATX"}')
        self.assertEqual(physical_fit(board, None, case, None, None).get('reason'), 'case_board_format')
        self.assertEqual(physical_fit(None, None, case, supply, None).get('reason'), 'case_psu_format')
        self.assertEqual(physical_fit(None, None, case, None, cooler).get('reason'), 'case_cooler_height')

    def test_balanced_upgrades_when_per_ruble_gain_survives_forecast_error(self):
        from app.services.assembly_value import value_choices
        base = dict(price=57084, fps=209, ram_gb=16, vram_gb=4)
        better = dict(base, price=74354, fps=298, vram_gb=8)
        for objective, expected in [('balanced', better), ('economy', base)]:
            roles = value_choices([base, better], 144, cost=lambda x:x['price'], fps=lambda x:x['fps'],
                                  fit=lambda x:None, socket=lambda x:'AM4', resources=lambda x:x, objective=objective)
            self.assertIs(roles[0][1], expected)

    def test_explicit_work_ram_and_offer_memory(self):
        from app.services.gpu_specs import card_specs
        self.assertEqual(tasks('Docker, 64 ГБ RAM и 16 ГБ VRAM', 'programming')['ram_need'], 64)
        self.assertEqual(tasks('GPU с 16 ГБ VRAM', 'local_ai')['ram_need'], 0)
        self.assertEqual(card_specs('RX 5500 (AFRX5500-8GD6H7)').get('vram_gb'), 8)
        self.assertFalse(card_specs('RX 5500 (AFRX5500-8GD6H7-V2)'))

    def test_biostar_3080_exact_dimensions(self):
        from app.services.gpu_specs import card_specs
        card = card_specs('GeForce RTX 3080 Biostar 10GB (VN3816RMT3)')
        self.assertEqual((card.get('length_mm'), card.get('vram_gb')), (330, 10))
        self.assertFalse(card_specs('GeForce RTX 3080 Biostar (VN3816RMT3-V2)'))

    def test_twin_x2_exact_revision_and_cable_clearance(self):
        from app.services.physical_fit import physical_fit, documented_gpu_length
        gpu = SimpleNamespace(name='INNO3D RTX 5070 (N50702-12D7-195064N)', attributes='{}')
        self.assertEqual(documented_gpu_length(gpu.name), 250)
        case = SimpleNamespace(name='Case', attributes='{}')
        self.assertIn('case_gpu_power_cable_clearance', physical_fit(None, gpu, case, None, None)['missing'])

    def test_price_cutoff_keeps_working_storage_tiers(self):
        from app.services.automatic_builds import storage_shortlist
        drives = [SimpleNamespace(id=i, price_rub=i+1, source=str(i)) for i in range(11)]
        specs = {i:dict(capacity_gb=512, interface='SATA') for i in range(8)}
        specs.update({8:dict(capacity_gb=1000, interface='NVMe'),
                      9:dict(capacity_gb=1920, interface='SATA'),
                      10:dict(capacity_gb=2000, interface='NVMe')})
        keep = storage_shortlist(drives, specs)
        self.assertLessEqual(len(keep), 8)
        self.assertTrue({0, 8, 9, 10}.issubset({o.id for o in keep}))

    def test_accord_1605b_rejects_sapphire_pulse(self):
        from app.services.physical_fit import physical_fit
        from app.services.gaming_selection import gaming_cases
        case = SimpleNamespace(name='Корпус ACCORD ACC-1605B Black', attributes='{}', price_rub=1540, condition='new')
        card = SimpleNamespace(name='Видеокарта AMD Radeon RX 9070 GRE Sapphire Pulse OC 12GB (11354-01-20G)', attributes='{}')
        fit = physical_fit(None, card, case, None, None)
        self.assertEqual(fit['reason'], 'case_gpu_length')
        self.assertEqual(fit['facts'], {'limit_mm': 240, 'actual_mm': 280})
        self.assertEqual(gaming_cases([case], 150000, 'any'), [])
        roomy = SimpleNamespace(name='Корпус DeepCool CC560 ARGB V3 Black', attributes='{}')
        self.assertEqual(physical_fit(None, card, roomy, None, None)['gpu_clearance_mm'], 90)
        roomy.attributes = '{"max_gpu_length_mm":"240 мм"}'
        self.assertEqual(physical_fit(None, card, roomy, None, None)['reason'], 'case_gpu_length')

    def test_case_pool_prefers_known_room_over_unknown_or_compact(self):
        from app.services.gaming_selection import roomy_cases
        unknown = SimpleNamespace(name='Корпус ACCORD ACC-M258-02B Black', attributes='{}')
        compact = SimpleNamespace(name='Корпус ACCORD ACC-1605B Black', attributes='{}')
        known = SimpleNamespace(name='Корпус AeroCool Menace Saturn RGB Black', attributes='{}')
        self.assertEqual(roomy_cases([unknown, compact, known]), [known])

    def test_nitro_adapter_needs_three_pcie_plugs(self):
        from app.services.technical_evidence import psu_status
        supply = SimpleNamespace(category='psu', attributes='{}', name='Блок питания 650 Вт ATX MSI MAG A650BN, 120 мм, 80 Plus Bronze, черный, Retail (306-7ZP2B11-CE0)')
        supply.condition = 'new'
        card = SimpleNamespace(category='gpu', attributes='{}', name='Sapphire RX 9070 (11349-01-20G)')
        self.assertEqual(psu_status(supply, gpu_offer=card)['reason'], 'psu_connectors_insufficient')
        self.assertEqual(psu_status(supply)['status'], 'unknown')

    def test_pn750m_dimensions_in_editing_case(self):
        from app.services.physical_fit import physical_fit
        supply = SimpleNamespace(name='Блок питания 750W GamerStorm (DeepCool) PN750M', attributes='{}')
        case = SimpleNamespace(name='Корпус DeepCool CC560 ARGB V3 Black', attributes='{}')
        missing = physical_fit(None, None, case, supply, None).get('missing', [])
        self.assertNotIn('case_psu_length', missing)
        self.assertNotIn('case_psu_format', missing)

    def test_offer_specific_dimensions_and_memory(self):
        from app.services.physical_fit import documented_gpu_length, physical_fit
        from app.services.gpu_specs import offer_vram
        card = SimpleNamespace(name='AFOX RX 580 4GB (AFRX580-4096D5H6-V2)', attributes='{}')
        generic = gpu('Radeon RX 580', None)
        self.assertEqual(offer_vram(generic, card), 4)
        self.assertIsNone(generic.vram)
        self.assertIsNone(offer_vram(generic, SimpleNamespace(name='AFOX RX 580')))
        self.assertEqual(documented_gpu_length(card.name), 200)
        self.assertIsNone(documented_gpu_length('AFRX580-4096D5H6-V2-NEW'))
        case = SimpleNamespace(name='Корпус Powercase Alisio Micro Z3B ARGB V2 Black', attributes='{}')
        nitro = SimpleNamespace(name='Sapphire RX 9070 (11349-01-20G)', attributes='{}')
        self.assertEqual(physical_fit(None, nitro, case, None, None)['reason'], 'case_gpu_length')
        compact = SimpleNamespace(name='Корпус ExeGate AA-443, ATX (EX298131RUS)', attributes='{}')
        cooler = SimpleNamespace(name='Кулер DeepCool AG400', attributes='{}')
        from app.services.physical_fit import cooler_case_clearance
        self.assertEqual(cooler_case_clearance(compact, cooler), 0)
        cooler = SimpleNamespace(name='Кулер DeepCool AG400 G2', attributes='{}')
        self.assertEqual(physical_fit(None, None, compact, None, cooler)['reason'], 'case_cooler_height')

    def test_virtual_machine_passthrough_is_an_explicit_gpu_requirement(self):
        self.assertTrue(tasks('Docker и виртуальные машины, нужен GPU passthrough', 'programming')['gpu_passthrough'])
        self.assertFalse(tasks('Docker и виртуальные машины, без GPU passthrough', 'programming')['gpu_passthrough'])
        self.assertFalse(tasks('Docker и виртуальные машины', 'programming')['gpu_passthrough'])

    def test_video_editing_with_cuda_is_not_an_ai_training_task(self):
        profile = tasks('Premiere Pro, монтаж 4K H.265, CUDA', 'editing')
        self.assertTrue(profile['editing'])
        self.assertEqual(profile['software'], 'CUDA')
        self.assertFalse(profile['ai'])
        self.assertFalse(profile['training'])
        mixed = tasks('Premiere Pro, CUDA, дообучение нейросети', 'editing')
        self.assertTrue(mixed['ai'])
        self.assertTrue(mixed['training'])

    def test_premiere_can_report_quick_sync_without_assuming_codec_speed(self):
        profile = tasks('Premiere Pro, монтаж 4K', 'editing')
        graphics = gpu('GeForce RTX 5060 Ti', 16)
        enabled = work_fit(profile, cpu('Intel Core i5-14400'), graphics, 32, 1000)
        disabled = work_fit(profile, cpu('Intel Core i5-14400F'), graphics, 32, 1000)
        self.assertTrue(enabled['quick_sync'])
        self.assertFalse(disabled['quick_sync'])
        self.assertEqual(enabled['score'], disabled['score'])

    def test_local_ai_can_compare_useful_software_environments(self):
        from app.services.assembly_value import value_choices

        amd = dict(cost=142250, backend='ROCm', vram_gb=16, vram_requirement_met=True, compare_backends=True)
        nvidia = dict(amd, cost=160960, backend='CUDA')
        too_small = dict(nvidia, cost=145000, vram_gb=12, vram_requirement_met=False)
        roles = value_choices([amd, nvidia, too_small], 60, cost=lambda item: item['cost'],
                              fps=lambda _: None, fit=lambda _: .8, socket=lambda _: 'AM5',
                              resources=lambda item: item, objective='balanced', work_only=True)
        self.assertEqual(roles, [('balanced', amd), ('environment', nvidia)])

    def test_inference_and_video_generation_report_different_memory_constraints(self):
        language = tasks('Ollama, модель требует 14 ГБ VRAM')
        video = tasks('ComfyUI, генерация видео')
        self.assertIn('llm', language['ai_tasks'])
        self.assertNotIn('video', language['ai_tasks'])
        self.assertIn('video', video['ai_tasks'])
        notes = work_fit(video, cpu('AMD Ryzen 7 7700X'), gpu('Radeon RX 9060 XT', 16), 32, 1000)['notes']
        self.assertTrue(any('длины клипа' in note for note in notes))
        self.assertFalse(any('длины контекста' in note for note in notes))

    def test_archive_geometry_rejects_cooler_gpu_and_board_conflicts(self):
        from app.services.physical_fit import physical_fit

        def part(name):
            return SimpleNamespace(name=name, attributes='{}')

        compact = part('Корпус ExeGate BAA-308M Black')
        checks = (
            (None, None, compact, part('Кулер Arctic Freezer 36 Black (ACFRE00123A)'), 'case_cooler_height'),
            (None, part('Palit GamingPro OC V1 (NE75080S19T2-GB2031Y)'), compact, None, 'case_gpu_length'),
            (None, part('Biostar RTX 3060 Ti (VN3606TM82)'), compact, None, 'case_gpu_length'),
            (None, None, part('Корпус ExeGate BAA-403 Black'),
             part('Кулер Thermalright Phantom Spirit 120 SE'), 'case_cooler_height'),
            (part('Материнская плата MSI PRO B650-P WIFI'), None, compact, None, 'case_board_format'),
        )
        for board, gpu, case, cooler, reason in checks:
            with self.subTest(reason=reason, cooler=cooler):
                result = physical_fit(board, gpu, case, None, cooler)
                self.assertEqual(result['status'], 'incompatible')
                self.assertEqual(result['reason'], reason)

    def test_memory_rate_needs_a_speed_marker_or_memory_type(self):
        from app.services.automatic_builds import memory_configuration

        for title, speed in (('DDR4 2x8GB (SKU-9999)', None), ('DDR4 2x8GB 3200', 3200),
                             ('16GB DDR5 5600MHz (TEST-4400)', 5600),
                             ('DDR5 32GB (SKU-48000)', None)):
            self.assertEqual(memory_configuration(SimpleNamespace(name=title, attributes='{}'))['speed_mt_s'], speed)

    def test_fast_gpu_avoids_poor_pair_when_comparable_full_build_fits(self):
        from app.services.assembly_value import value_choices

        basic = dict(cost=100000, fps=60, gpu_id=2, cpu_mark=15926, weak_cpu_pair=True)
        balanced = dict(basic, cost=104000, fps=61, cpu_mark=21488, weak_cpu_pair=False)
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'AM4', resources=lambda item: item, objective='economy')
        self.assertIs(value_choices([basic, balanced], 60, **kwargs)[0][1], balanced)
        self.assertIs(value_choices([basic], 60, **kwargs)[0][1], basic)

    def test_hot_cpu_prefers_verified_vrm_without_losing_the_goal(self):
        from app.services.assembly_value import value_choices

        h610 = dict(cost=150000, fps=81, gpu_id=2, vrm_unverified=True, ram_gb=32)
        b760 = dict(h610, cost=157000, fps=81, vrm_unverified=False)
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'LGA1700', resources=lambda item: item, objective='balanced')
        self.assertIs(value_choices([h610, b760], 80, **kwargs)[0][1], b760)
        slow_alternative = dict(b760, fps=79)
        self.assertIs(value_choices([h610, slow_alternative], 80, **kwargs)[0][1], h610)

    def test_hot_cpu_can_be_replaced_by_a_comparable_complete_build_with_different_gpu(self):
        from app.services.assembly_value import value_choices

        unverified = dict(cost=150000, fps=81, gpu_id=2, vrm_unverified=True, ram_gb=32)
        alternative = dict(unverified, cost=157000, fps=80, gpu_id=3, vrm_unverified=False)
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'AUTO', resources=lambda item: item, objective='economy')
        self.assertIs(value_choices([unverified, alternative], 80, **kwargs)[0][1], alternative)

    def test_uncertain_target_crossing_does_not_cover_unverified_vrm(self):
        from app.services.assembly_value import value_choices

        flagged = dict(cost=150000, fps=81, gpu_id=2, vrm_unverified=True, ram_gb=32,
                       target_uncertain=True)
        alternative = dict(flagged, cost=157000, fps=79, gpu_id=3, vrm_unverified=False)
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'AUTO', resources=lambda item: item, objective='economy')
        self.assertIs(value_choices([flagged, alternative], 80, **kwargs)[0][1], alternative)
        self.assertIs(value_choices([flagged], 80, **kwargs)[0][1], flagged)

    def test_performance_card_cannot_trade_ram_quality_for_an_already_weak_cpu_pair(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=115000, fps=64, gpu_id=2, ram_gb=16, ram_speed_rank=1, storage_gb=1000)
        weak = dict(base, cost=150000, fps=75, gpu_id=3, weak_cpu_pair=True,
                    ram_speed_rank=0, storage_gb=480)
        reasonable = dict(weak, weak_cpu_pair=False)
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'AUTO', resources=lambda item: item, objective='balanced')
        self.assertEqual(value_choices([base, weak], 60, **kwargs), [('minimum', base)])
        self.assertIn(('performance_alternative', reasonable), value_choices([base, reasonable], 60, **kwargs))

    def test_comparable_gaming_build_can_buy_storage_headroom_for_small_premium(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=296350, fps=67.6, ram_gb=32, storage_gb=512, storage_interface='NVMe',
                    cpu_mark=28000, platform_quality=6, gpu_id=1)
        larger = dict(base, cost=298830, fps=67.5, storage_gb=1000, cpu_mark=27000, platform_quality=5)
        smaller_ram = dict(larger, ram_gb=16)
        poorer_memory = dict(larger, ram_speed_rank=.8)
        base['ram_speed_rank'] = larger['ram_speed_rank'] = smaller_ram['ram_speed_rank'] = 1
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: None,
                      socket=lambda _: 'AUTO', resources=lambda item: item)
        self.assertIs(value_choices([base, larger], 60, objective='balanced', **kwargs)[0][1], larger)
        self.assertIs(value_choices([base, larger], 60, objective='economy', **kwargs)[0][1], base)
        self.assertIs(value_choices([base, smaller_ram], 60, objective='balanced', **kwargs)[0][1], base)
        self.assertIs(value_choices([base, poorer_memory], 60, objective='balanced', **kwargs)[0][1], base)

    def test_pareto_check_does_not_discard_cheaper_card_with_more_storage(self):
        from app.services.assembly_value import preserves_build_resources

        roomy = dict(storage_gb=1000, storage_interface='NVMe', ram_gb=32)
        self.assertFalse(preserves_build_resources(dict(roomy, storage_gb=512), roomy))
        self.assertFalse(preserves_build_resources(dict(roomy, storage_gb=None), roomy))
        self.assertFalse(preserves_build_resources(dict(roomy, storage_interface='SATA'), roomy))
        self.assertTrue(preserves_build_resources(dict(roomy, storage_gb=2000), roomy))

    def test_exact_board_models_and_revisions(self):
        from app.services.platform_quality import board_profile, board_priority

        h610 = board_profile('Материнская плата MSI PRO H610M-S DDR4 II')
        b760 = board_profile('Материнская плата MSI PRO B760M-A DDR4 II')
        self.assertEqual((h610['dimm_slots'], b760['dimm_slots']), (2, 4))
        self.assertGreater(board_priority(b760, True), board_priority(h610, True))
        self.assertIsNone(board_profile('MSI PRO B760M-A DDR4 II (rev. 8.0)'))
        self.assertIsNone(board_profile('MSI PRO B760M-E DDR4'))

    def test_intel_k_and_kf_use_identical_known_thermal_load(self):
        rtx = gpu('GeForce RTX 5070', 12)
        k = cpu('Intel Core i5-14600K')
        kf = cpu('Intel Core i5-14600KF')
        self.assertEqual(cooling_requirement(k), cooling_requirement(kf))
        self.assertEqual(psu_requirement(k, rtx), psu_requirement(kf, rtx))

    def test_exact_vram_need_and_quick_sync_are_task_specific(self):
        fast = gpu('GeForce RTX 5070', 12, 29000)
        large = gpu('GeForce RTX 5060 Ti', 16, 21500)
        k = cpu('Intel Core i5-14600K')
        kf = cpu('Intel Core i5-14600KF')
        llm = tasks('Ollama, модель требует 14 ГБ VRAM')
        self.assertTrue(work_fit(llm, k, large, 32, 1000)['vram_requirement_met'])
        self.assertFalse(work_fit(llm, k, fast, 32, 1000)['vram_requirement_met'])
        premiere = tasks('Premiere Pro, HEVC 4:2:2 10 bit', 'editing')
        self.assertGreater(work_fit(premiere, k, fast, 32, 1000)['score'],
                           work_fit(premiere, kf, fast, 32, 1000)['score'])
        resolve = tasks('DaVinci Resolve', 'editing')
        self.assertEqual(work_fit(resolve, k, fast, 32, 1000)['score'],
                         work_fit(resolve, kf, fast, 32, 1000)['score'])
        self.assertIsNone(tasks('Ollama без CUDA')['software'])
        self.assertIsNone(tasks('Не использую Blender, Docker', 'programming')['software'])

    def test_sufficient_vram_precedes_gaming_target_in_a_mixed_build(self):
        from app.services.assembly_value import value_choices

        cards = [
            dict(cost=150000, fps=122, vram_requirement_met=False),
            dict(cost=142000, fps=102, vram_requirement_met=True),
        ]
        roles = value_choices(cards, 120, cost=lambda item: item['cost'], fps=lambda item: item['fps'],
                              fit=lambda _: .8, socket=lambda _: 'AM5', resources=lambda item: item,
                              objective='balanced')
        self.assertEqual([item for _, item in roles], cards[1:])

    def test_premium_requires_evidence_and_preserves_affordability(self):
        from app.services.assembly_value import value_choices

        base = dict(cost=200000, fps=65, platform_quality=0, cpu_mark=38000, ram_gb=32, storage_gb=1000)
        improved = dict(base, cost=209000, platform_quality=5)
        overpriced = dict(base, cost=235000, platform_quality=9)
        weaker = dict(base, cost=202000, platform_quality=8, cpu_mark=20000)
        small_drive = dict(base, cost=203000, platform_quality=8, storage_gb=512)
        options = [base, improved, overpriced, weaker, small_drive]
        kwargs = dict(cost=lambda item: item['cost'], fps=lambda item: item['fps'], fit=lambda _: .8,
                      socket=lambda _: 'AM5', resources=lambda item: item)
        self.assertIs(value_choices(options, 60, objective='balanced', **kwargs)[0][1], improved)
        self.assertIs(value_choices(options, 60, objective='economy', **kwargs)[0][1], base)

    def test_reported_model_weights_are_separate_from_vram_requirement(self):
        profile = tasks('Ollama 14B 4-bit')
        self.assertEqual(profile['weight_gb'], 7)
        self.assertIsNone(profile['vram_need'])

    def test_verified_case_length_applies_without_catalog_dimensions(self):
        from app.services.physical_fit import physical_fit

        case = SimpleNamespace(name='Корпус DeepCool CC 560 V2 Black', attributes='{}')
        card = SimpleNamespace(attributes='{"length_mm": 380}')
        self.assertEqual(physical_fit(None, card, case, None, None)['reason'], 'case_gpu_length')
        palit = SimpleNamespace(name='Palit GamingPro OC V1 (NE75080S19T2-GB2031Y)', attributes='{}')
        for model in ('BAA-403', 'BAA-408', 'BAA-503'):
            compact = SimpleNamespace(name=f'Корпус ExeGate {model} Black', attributes='{}')
            self.assertEqual(physical_fit(None, palit, compact, None, None)['reason'], 'case_gpu_length')

    def test_exact_cooler_variants_do_not_fit_a_compact_case(self):
        from app.services.physical_fit import physical_fit

        case = SimpleNamespace(name='Корпус ExeGate BAA-403 Black', attributes='{}')
        for name in ('Кулер Arctic Freezer 36 Black (ACFRE00123A)', 'Кулер ID-COOLING SE-214-XT RS',
                     'Кулер Thermalright Assassin X 120 Refined SE', 'Кулер ID-COOLING SE-214-XT DF',
                     'Кулер ID-COOLING SE-214-XT V2'):
            cooler = SimpleNamespace(name=name, attributes='{}')
            self.assertEqual(physical_fit(None, None, case, None, cooler)['reason'], 'case_cooler_height')
