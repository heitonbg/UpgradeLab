import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.api.manual_builds import router
from app.db.base import Base
from app.db.models import Hardware


class ManualBuildTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        app = FastAPI()
        app.include_router(router)

        def db():
            with Session(self.engine) as session:
                yield session

        app.dependency_overrides[get_db] = db
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def inspect(self, parts, **scenario):
        response = self.client.post('/api/assemble/inspect', json={'parts': parts, **scenario})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_reviewed_board_resolves_ram_limits_without_claiming_bios(self):
        result = self.inspect([
            {'category': 'motherboard', 'name': 'MSI PRO B760M-A WIFI DDR4'},
            {'category': 'memory', 'name': 'DDR4 32GB 3200MHz', 'quantity': 5},
        ])
        issues = {x['code']: x['status'] for x in result['issues']}
        self.assertEqual(issues.get('ram_slots'), 'incompatible')
        self.assertEqual(issues.get('max_ram_gb'), 'incompatible')
        self.assertNotIn('memory_type', issues)

    def test_case_height_conflict_and_manual_price(self):
        result = self.inspect([
            {'category': 'case', 'name': 'ExeGate BAA-403 Black', 'price': 1200},
            {'category': 'cooler', 'name': 'ID-COOLING SE-214-XT BASIC', 'price': 1600},
            {'category': 'memory', 'name': 'DDR4 8GB', 'quantity': 2, 'price': 1000},
        ])
        self.assertEqual(result['compatibility'], 'incompatible')
        issue = next(item for item in result['issues'] if item['code'] == 'case_cooler_height')
        self.assertEqual(issue['status'], 'incompatible')
        self.assertEqual(issue['facts'], {'limit_mm': 140, 'actual_mm': 150})
        self.assertEqual(result['known_total'], 4800)
        self.assertFalse(result['purchase_ready'])

    def test_missing_offer_id_does_not_confirm_client_price(self):
        result = self.inspect([{'category': 'CPU', 'name': 'Unmapped processor', 'price': 4500, 'offer_id': 12}])
        self.assertEqual(result['unknown_prices'], 1)
        self.assertEqual(result['prices'][0]['source'], 'unavailable_offer')
        self.assertIsNone(result['prediction'])
        self.assertIsNone(result['target_reached'])

    def test_all_categories_with_manual_details_return_unknown_without_crashing(self):
        names = {
            'CPU': 'AMD Ryzen 5 5600', 'GPU': 'GeForce RTX 3060', 'motherboard': 'ASRock B550M',
            'memory': 'DDR4 16GB 2x8GB KIT', 'storage': 'Kingston A400', 'psu': 'MSI MAG A650BN',
            'case': 'ExeGate BAA-403 Black', 'cooler': 'DeepCool AG300',
        }
        result = self.inspect([{'category': category, 'name': name, 'price': 1000}
                               for category, name in names.items()])
        self.assertEqual(result['missing'], [])
        self.assertEqual(result['known_total'], 8000)
        self.assertEqual(result['compatibility'], 'unknown')
        self.assertFalse(result['purchase_ready'])


    def test_gpu_and_cpu_change_recompute_power_and_fps(self):
        with Session(self.engine) as db:
            db.add_all([
                Hardware(type='CPU', name='AMD Ryzen 5 5600', raw_score=21819, normalized_score=25, socket='AM4'),
                Hardware(type='CPU', name='AMD Ryzen 9 9950X', raw_score=66666, normalized_score=85, socket='AM5'),
                Hardware(type='GPU', name='GeForce RTX 3060', raw_score=17101, normalized_score=40, vram=12),
                Hardware(type='GPU', name='GeForce RTX 5080', raw_score=36924, normalized_score=80, vram=16),
            ])
            db.commit()
        parts = [
            {'category': 'CPU', 'name': 'AMD Ryzen 5 5600'},
            {'category': 'GPU', 'name': 'GeForce RTX 3060'},
        ]
        scenario = {'game': 'Cyberpunk 2077', 'mode': '1080p_high', 'target_fps': 60}
        first = self.inspect(parts, **scenario)
        self.assertEqual(first['power']['required_watts'], 550)
        self.assertIn('psu', first['missing'])
        parts[0]['name'] = 'AMD Ryzen 9 9950X'
        faster_cpu = self.inspect(parts, **scenario)
        self.assertEqual(faster_cpu['power']['required_watts'], 750)
        parts[1]['name'] = 'GeForce RTX 5080'
        upgraded = self.inspect(parts, **scenario)
        self.assertEqual(upgraded['power']['required_watts'], 850)
        self.assertGreater(upgraded['prediction']['average_fps'], first['prediction']['average_fps'])
        self.assertFalse(upgraded['purchase_ready'])
