import unittest
import json
from types import SimpleNamespace

from fastapi import HTTPException

from app.api.manual_builds import InspectionRequest, inspect_manual_build, save_manual_build
from app.services.physical_fit import documented_case_gpu_limit, manufacturer_fit_spec, physical_fit


def part(name, **kwargs):
    return SimpleNamespace(name=name, attributes='{}', **kwargs)


class DecemberPhysicalFitTests(unittest.TestCase):
    def test_budget_case_titles_use_documented_dimensions(self):
        zalman = part('Корпус Zalman P40 Prism, ATX, Midi-Tower, белый, без БП (P40 Prism White)')
        skribble = part('Корпус AeroCool Skribble-G-BK-v1')
        self.assertEqual(documented_case_gpu_limit(zalman.name), 420)
        self.assertEqual(documented_case_gpu_limit(skribble.name), 362)
        psu = SimpleNamespace(name='PSU', attributes='{"length_mm":160,"form_factor":"ATX"}')
        self.assertEqual(physical_fit(None, None, zalman, psu, None)['reason'], 'case_psu_length')
        compact = part('Корпус Powercase Alisio Micro Z3B ARGB V2 Black')
        self.assertEqual(documented_case_gpu_limit(compact.name), 330)
        self.assertIn('case_board_format', physical_fit(None, None, compact, psu, None)['missing'])
        self.assertEqual(physical_fit(SimpleNamespace(name='Board', attributes='{"form_factor":"ATX"}'),
                                      None, compact, psu, None)['reason'], 'case_board_format')
        menace = part('Корпус AeroCool Menace Saturn RGB Black')
        self.assertEqual(documented_case_gpu_limit(menace.name), 317)
        self.assertNotIn('case_psu_length', physical_fit(None, None, menace, psu, None)['missing'])

    def test_ginzzu_b410_rejects_se214_xt_basic(self):
        result = physical_fit(None, None, part('Корпус Ginzzu B410 Black'),
                              None, part('ID-Cooling SE-214-XT Basic'))
        self.assertEqual(result['reason'], 'case_cooler_height')
        self.assertEqual(result['facts'], {'limit_mm': 145, 'actual_mm': 150})

    def test_exact_offer_preserves_aib_and_vram_variant(self):
        name = 'Видеокарта AMD Radeon RX 9060 XT Sapphire Pulse 8GB (11350-05-20G)'
        metadata = {'catalog_import': {'external_product_id': '769916'},
                    'catalog_product': {'brand': 'Sapphire', 'vendor_code': '11350-05-20G'}}
        gpu = SimpleNamespace(name=name, source='regard', attributes=json.dumps(metadata))
        fact = manufacturer_fit_spec(gpu, 'gpu')
        self.assertEqual((fact['values']['vram_gb'], fact['values']['length_mm']), (8, 200))
        gpu.name = name.replace('8GB', '16GB')
        self.assertIsNone(manufacturer_fit_spec(gpu, 'gpu'))
        gpu.name = name
        gpu.source = 'e2e4'
        self.assertIsNone(manufacturer_fit_spec(gpu, 'gpu'))
        gpu.source = 'regard'
        metadata['catalog_product']['vendor_code'] = 'another-revision'
        gpu.attributes = json.dumps(metadata)
        self.assertIsNone(manufacturer_fit_spec(gpu, 'gpu'))

    def test_screenshot_conflict_overrides_unknowns_in_manual_inspection(self):
        names = {
            'CPU': 'Ryzen 7 5700X', 'GPU': 'Sapphire PULSE RX 9060 XT 8GB',
            'motherboard': 'CBR A520M-D', 'memory': '16 GB DDR4-3200',
            'storage': 'MSI S270 480 GB', 'case': 'Корпус ExeGate BAA-303 Black',
            'psu': 'GamerStorm PN750M 750W', 'cooler': 'ID-Cooling SE-214-XT BASIC',
        }
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from app.db.base import Base

        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as db:
                result = inspect_manual_build(InspectionRequest(parts=[
                    {'category': category, 'name': name} for category, name in names.items()
                ]), db)
            self.assertEqual(result['compatibility'], 'incompatible')
            issue = next(item for item in result['issues'] if item['code'] == 'case_cooler_height')
            self.assertEqual(issue['facts'], {'limit_mm': 140, 'actual_mm': 150})
        finally:
            engine.dispose()

    def test_manual_save_rejects_known_physical_conflict(self):
        from unittest.mock import patch
        request = InspectionRequest(parts=[
            {'category': 'case', 'name': 'ExeGate BAA-303'},
            {'category': 'cooler', 'name': 'ID-Cooling SE-214-XT BASIC'},
        ])
        with patch('app.api.manual_builds.persist_build') as persist:
            with self.assertRaises(HTTPException) as error:
                save_manual_build(request, None, None)
            self.assertEqual(error.exception.status_code, 409)
            persist.assert_not_called()

    def test_exact_case_revisions_and_cooler(self):
        cooler = part('ARCTIC Freezer 36 Black')
        for case in ('ExeGate BAA-308M', 'ExeGate BAA-308MU2'):
            self.assertEqual(physical_fit(None, None, part(case), None, cooler)['reason'],
                             'case_cooler_height')
        adequate = physical_fit(None, None, part('DeepCool CC560 ARGB V3'), None, cooler)
        self.assertNotIn('case_cooler_height', adequate['missing'])
        self.assertEqual(adequate['status'], 'unknown')
        self.assertEqual(documented_case_gpu_limit('ExeGate BAA-403'), 250)
        self.assertEqual(documented_case_gpu_limit('ExeGate BAA-308SU2'), 250)
        self.assertEqual(documented_case_gpu_limit('ExeGate BAA-308M'), 240)

    def test_gpu_length_with_conditional_drive_position(self):
        gpu = part('Palit RTX 5080 GamingPro OC V1')
        result = physical_fit(None, gpu, part('ExeGate BAA-308M'), None, None)
        self.assertEqual(result['reason'], 'case_gpu_length')
        self.assertEqual(result['facts'], {'limit_mm': 240, 'actual_mm': 331.9})
        gpu = part('MSI RTX 5070 12G SHADOW 2X OC')
        case = part('ExeGate BAA-308MU2')
        self.assertIn('case_gpu_opposite_drive', physical_fit(None, gpu, case, None, None)['missing'])
        self.assertEqual(physical_fit(None, gpu, case, None, None, opposite_drive=True)['reason'],
                         'case_gpu_opposite_drive')
        self.assertNotIn('case_gpu_opposite_drive',
                         physical_fit(None, gpu, case, None, None, opposite_drive=False)['missing'])
