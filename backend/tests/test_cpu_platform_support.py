import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.automatic_builds import board_matches, cpu_board_matches, gaming_pair_budget_guard
from app.services.adaptive_builds import platform_candidates
from app.services.assembly_policy import search_queries
from app.services.builds import BuildRequest, board_socket
from app.services.catalog_import import model_match
from app.services.component_quality import quality_check
from app.services.cpu_requirements import parse_cpu_requirement
from app.services.offers import model_signatures
from scripts.parser import normalize_cpu


class CpuNormalizationRegressionTests(unittest.TestCase):
    def test_high_power_cpu_is_not_recommended_with_unverified_h610m_k(self):
        from types import SimpleNamespace
        from app.services.automatic_builds import cpu_board_matches

        board = SimpleNamespace(name='Gigabyte H610M K DDR4 rev. 2.0')
        for model in ('Core i5-14600KF', 'Core i9-13900KF'):
            self.assertFalse(cpu_board_matches(SimpleNamespace(name=model), board, for_new_pair=True))
        self.assertTrue(cpu_board_matches(SimpleNamespace(name='Core i5-12400F'), board, for_new_pair=True))

    def test_new_core_tokens_do_not_match_athlon_model_numbers(self):
        title = 'AMD Athlon 64 X2 Dual Core 5600+'
        self.assertNotIn('core5600', model_signatures(title, 'CPU'))
        self.assertEqual(model_signatures('Intel Core 5 120F', 'CPU'), {'core5120f'})
        self.assertEqual(parse_cpu_requirement(title)['models'], [])

    def test_core_cpt_edition_has_a_distinct_signature(self):
        self.assertEqual(model_signatures('Intel Core i5-4670K CPT @ 3.40GHz', 'CPU'),
                         {'i54670kcpt'})

    def test_core_ultra_skus_are_importable_and_stay_distinct(self):
        hardware = [SimpleNamespace(
            id=1, type='CPU', name='Intel Core Ultra 5 245K', socket='LGA1851')]
        self.assertEqual(model_signatures('Intel Core Ultra 5 245K', 'CPU'),
                         {'coreultra5245k'})
        self.assertEqual(model_match(hardware, {
            'category': 'CPU', 'title': 'Intel Core Ultra 5 245K', 'brand': 'Intel'}),
            (1, 'matched'))
        parsed = parse_cpu_requirement('Intel Core Ultra 5 245K')
        self.assertEqual(parsed['parse_type'], 'exact_model_references')
        self.assertEqual(parsed['models'][0]['signature'], 'coreultra5245k')
        self.assertEqual(model_signatures('Intel Core Ultra 5 225F', 'CPU'),
                         {'coreultra5225f'})
        self.assertEqual(model_signatures('Intel Core Ultra 5 250K Plus', 'CPU'),
                         {'coreultra5250kplus'})
        self.assertNotEqual(model_signatures('Intel Core Ultra 5 225F', 'CPU'),
                            model_signatures('Intel Core Ultra 5 245K', 'CPU'))
        self.assertEqual(model_signatures('Intel Core 5 120F', 'CPU'), {'core5120f'})

    def test_cpu_packaging_without_cooler_is_not_an_accessory(self):
        cpu = SimpleNamespace(id=1, type='CPU', name='Intel Core Ultra 7 265K', socket='LGA1851')
        row = {'category': 'CPU', 'title': 'Процессор Intel Core Ultra 7 265K BOX (без кулера)'}
        self.assertEqual(model_match([cpu], row), (1, 'matched'))
        self.assertEqual(model_match([cpu], {**row, 'title': 'Кулер для Intel Core Ultra 7 265K'}),
                         (None, 'unmatched'))

    def test_passmark_cpu_mark_is_not_rewritten_as_an_x3d_gaming_bonus(self):
        row = normalize_cpu({'name': 'AMD Ryzen 7 5800X3D', 'cpumark': 28292,
                             'cat': 'Desktop', 'cores': 8})
        self.assertEqual(row['score'], 28292)

    def test_hybrid_intel_core_count_uses_verified_total_and_keeps_unknown_layout_unknown(self):
        raptor = normalize_cpu({'name': 'Intel Core i5-13600K', 'cpumark': 37432,
                                'cat': 'Desktop', 'cores': 6})
        ultra = normalize_cpu({'name': 'Intel Core Ultra 5 245K', 'cpumark': 42994,
                               'cat': 'Desktop', 'cores': 6})
        unknown = normalize_cpu({'name': 'Intel Core i7-13790F', 'cpumark': 40000,
                                 'cat': 'Desktop', 'cores': 8})
        core5 = normalize_cpu({'name': 'Intel Core 5 120', 'cpumark': 20000,
                               'cat': 'Desktop', 'cores': 6})
        core5f = normalize_cpu({'name': 'Intel Core 5 120F', 'cpumark': 20000,
                                'cat': 'Desktop', 'cores': 6})
        non_hybrid = normalize_cpu({'name': 'Intel Core i5-12400F', 'cpumark': 19680,
                                    'cat': 'Desktop', 'cores': 6})
        alder_t = normalize_cpu({'name': 'Intel Core i7-12700T', 'cpumark': 21143,
                                 'cat': 'Desktop', 'cores': 8})
        self.assertEqual(raptor['cores'], 14)
        self.assertEqual(ultra['cores'], 14)
        self.assertIsNone(unknown['cores'])
        self.assertEqual(core5['cores'], 6)
        self.assertEqual(core5f['cores'], 6)
        self.assertEqual(non_hybrid['cores'], 6)
        self.assertEqual(alder_t['cores'], 12)

    def test_pair_eligibility_does_not_apply_catalog_mark_floors_by_gpu_tier(self):
        hardware = [
            SimpleNamespace(type='CPU', name='Intel Core i5-12400F', raw_score=19680),
            SimpleNamespace(type='CPU', name='AMD Ryzen 5 7500F', raw_score=27000),
            SimpleNamespace(type='GPU', name='GeForce RTX 3070', raw_score=25000),
            SimpleNamespace(type='GPU', name='GeForce RTX 5070', raw_score=55000),
        ]
        accepts_pair = gaming_pair_budget_guard(hardware)
        modest_cpu = SimpleNamespace(type='CPU', name='AMD Ryzen 5 5500', raw_score=19000)
        high_gpu = SimpleNamespace(type='GPU', name='GeForce RTX 5080', raw_score=75000)
        self.assertTrue(accepts_pair(modest_cpu, high_gpu))

    def test_common_cpu_skus_keep_model_suffixes(self):
        pairs = (
            ('AMD Ryzen 5 3400G', 'AMD Ryzen 5 4500'),
            ('AMD Ryzen 5 5500', 'AMD Ryzen 5 5600'),
            ('AMD Ryzen 5 5600G', 'AMD Ryzen 5 5600X'),
            ('Intel Core i5-12400F', 'Intel Core i5-12600KF'),
        )
        for left, right in pairs:
            with self.subTest(left=left, right=right):
                self.assertNotEqual(model_signatures(left, 'CPU'),
                                    model_signatures(right, 'CPU'))


class Lga1851RegressionTests(unittest.TestCase):
    def test_import_uses_same_socket_and_memory_evidence_as_solver(self):
        examples = (
            ('ASUS PRIME B860M-A WIFI', {}, 'structured'),
            ('ASUS PRIME Z890-P', {}, 'structured'),
            ('ASUS PRIME B760M-A D5', {}, 'structured'),
            ('ASUS PRIME B760M-A', {'ram_type': 'DDR5'}, 'structured'),
            ('ASUS PRIME B760M-A', {}, 'unmatched'),
            ('ASUS PRIME B860M-A DDR4', {}, 'unmatched'),
        )
        for title, attributes, expected in examples:
            with self.subTest(title=title, attributes=attributes):
                result = model_match([], {'category': 'motherboard', 'title': title,
                                           'attributes': attributes, 'source': 'regard'})
                self.assertEqual(result, (None, expected))

    def test_lga1851_build_request_and_board_socket_are_supported(self):
        request = BuildRequest.model_validate({
            'scenario': 'build', 'budget': 150000, 'game': 'CS2',
            'mode': '1080p_low', 'socket': 'LGA1851', 'ram_type': 'DDR5',
            'ram_capacity_gb': 32,
        })
        self.assertEqual(request.socket, 'LGA1851')
        self.assertEqual(board_socket('ASUS PRIME B860M-A DDR5'), 'LGA1851')
        self.assertEqual(board_socket('ASUS PRIME Z890-P'), 'LGA1851')
        self.assertEqual(board_socket('ASUS PRO W880-ACE'), 'LGA1851')

    def test_lga1851_board_and_memory_match_only_ddr5_platform(self):
        request = SimpleNamespace(socket='LGA1851', ram_type='DDR5')
        ddr5 = SimpleNamespace(name='ASUS PRIME B860M-A DDR5', attributes='{}')
        ddr4 = SimpleNamespace(name='ASUS PRIME B860M-A DDR4', attributes='{}')
        self.assertTrue(board_matches(ddr5, request))
        self.assertFalse(board_matches(ddr4, request))

    def test_intel_k_cpu_is_not_restricted_to_z_chipsets(self):
        cpu = SimpleNamespace(name='Intel Core Ultra 5 245K', socket='LGA1851')
        board = SimpleNamespace(name='ASUS PRIME B860M-A')
        self.assertTrue(cpu_board_matches(cpu, board, for_new_pair=True))
        cpu = SimpleNamespace(name='Intel Core i5-13600K', socket='LGA1700')
        self.assertTrue(cpu_board_matches(
            cpu, SimpleNamespace(name='MSI B760M'), for_new_pair=True))

    def test_auto_platform_and_queries_include_lga1851(self):
        request = BuildRequest.model_validate({
            'scenario': 'build', 'budget': 150000, 'game': 'CS2',
            'mode': '1080p_low', 'socket': 'AUTO', 'ram_type': 'AUTO',
            'ram_capacity_gb': 32,
        })
        profiles = platform_candidates(request)
        self.assertIn(('LGA1851', 'DDR5'),
                      {(row.socket, row.ram_type) for row in profiles})
        queries = search_queries(150000, 'LGA1851')
        self.assertIn('Core Ultra 5 245K', queries['CPU'])

    def test_ag400_socket_compatibility_uses_manufacturer_support(self):
        cooler = SimpleNamespace(name='DeepCool AG400', category='cooler',
                                 attributes='{}', condition='new', source='regard')
        result, reason = quality_check(cooler, 'LGA1851')
        self.assertIsNone(reason)
        self.assertEqual(result['model'], 'DeepCool AG400')

    def test_core_ultra_family_requirements_resolve_by_series_without_guessing_a_sku(self):
        from app.services.cpu_requirements import CpuRequirementResolver
        catalog = [SimpleNamespace(id=1, name='Intel Core Ultra 5 245K', raw_score=32000),
                   SimpleNamespace(id=2, name='Intel Core Ultra 5 225F', raw_score=28000),
                   SimpleNamespace(id=3, name='Intel Core Ultra 7 265K', raw_score=40000)]
        result = CpuRequirementResolver(catalog).resolve('Core Ultra 5 200 series')
        self.assertEqual(result['status'], 'resolved_family_range')
        self.assertEqual({row['id'] for row in result['resolved_models']}, {1, 2})


if __name__ == '__main__':
    unittest.main()
