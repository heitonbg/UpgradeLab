import unittest
from app.services.builds import BuildRequest

class WorkloadTests(unittest.TestCase):
    def request(self, **changes):
        return BuildRequest(scenario="build", budget=80000, game="CS2", mode="1080p_high",
                            socket="AUTO", ram_type="AUTO", ram_capacity_gb=16, **changes)

    def test_game_with_programming_keeps_game_objective_and_memory_floor(self):
        request = BuildRequest(scenario='build', budget=120000, game="Baldur's Gate 3",
                               mode='1440p_high', purpose='programming', include_games=True,
                               task_description='Docker', ram_capacity_gb=16, socket='AUTO', ram_type='AUTO')
        self.assertEqual(request.workload, 'gaming')
        self.assertEqual(request.ram_capacity_gb, 32)

    def test_programming_description_reserves_virtual_machine_memory(self):
        row=self.request(purpose="programming",task_description="Docker и виртуальные машины")
        self.assertEqual(row.workload,"cpu_work")
        self.assertEqual(row.ram_capacity_gb,32)

    def test_explicitly_excluded_docker_does_not_raise_memory_floor(self):
        row = self.request(purpose="programming",
                           task_description="VS Code, без Docker и виртуальных машин")
        self.assertEqual(row.ram_capacity_gb, 16)
        row = self.request(purpose="programming",
                           task_description="без Docker, но нужен Blender")
        self.assertEqual(row.ram_capacity_gb, 32)
        row = self.request(purpose="programming", task_description="Хочу без лагов работать в Blender")
        self.assertEqual(row.ram_capacity_gb, 32)

    def test_all_purpose_presets_set_consistent_modes_and_memory(self):
        floors = {'gaming': 16, 'office': 16, 'programming': 16,
                  'rendering': 32, 'editing': 32, 'local_ai': 32}
        for purpose, floor in floors.items():
            with self.subTest(purpose=purpose):
                request = self.request(purpose=purpose)
                self.assertEqual(request.ram_capacity_gb, floor)
                self.assertEqual(request.workload, 'gaming' if purpose == 'gaming' else 'cpu_work')
                self.assertEqual(self.request(purpose=purpose, include_games=True).workload, 'gaming')

    def test_rendering_preserves_higher_user_memory_constraint(self):
        row=self.request(purpose="rendering")
        self.assertEqual(row.ram_capacity_gb,32)
        self.assertEqual(row.workload,"cpu_work")

    def test_default_gaming_stays_on_game_objective(self):
        self.assertEqual(self.request().workload,"gaming")

    def test_ai_purpose_does_not_use_game_fps_as_workload_objective(self):
        row=self.request(purpose="local_ai")
        self.assertEqual(row.workload,"cpu_work")
        self.assertEqual(row.ram_capacity_gb,32)

    def test_work_upgrade_uses_budget_and_hardware_scores_without_a_game(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from app.api.calculate import WorkUpgradeRequest, calculate_work_upgrade
        from app.db.base import Base
        from app.db.models import Hardware, StoreOffer

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            for id, kind, name, socket, score in [
                (1, 'CPU', 'Ryzen 5 5600', 'AM4', 21000),
                (2, 'GPU', 'GeForce RTX 3060 Ti', None, 20000),
                (3, 'GPU', 'GeForce RTX 3070', None, 22500),
                (4, 'GPU', 'GeForce RTX 3070 Ti', None, 24000),
            ]:
                db.add(Hardware(id=id, type=kind, name=name, socket=socket, raw_score=score, normalized_score=50))
            db.commit()
            quotes = {id: SimpleNamespace(price_rub=price, source='regard', market='retail_ru',
                      source_url=None, observed_at=datetime.now(timezone.utc))
                      for id, price in [(3, 23000), (4, 28000)]}
            payload = WorkUpgradeRequest(cpu_id=1, gpu_id=2, purpose='graphics',
                                         mode='1080p_high', budget=25000)
            with patch('app.services.prices.price_map', return_value=quotes):
                result = calculate_work_upgrade(payload, db)
            self.assertEqual([item['name'] for item in result['options']], ['GeForce RTX 3070'])

    def test_docker_upgrade_prioritizes_priced_memory_and_omits_gpu(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from app.api.calculate import WorkUpgradeRequest, calculate_work_upgrade
        from app.db.base import Base
        from app.db.models import Hardware, StoreOffer

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            for ident, kind, name, socket, score in (
                (1, 'CPU', 'Ryzen 5 3600', 'AM4', 18000),
                (2, 'GPU', 'GeForce RTX 2060', None, 13000),
                (3, 'CPU', 'Ryzen 7 5700X', 'AM4', 28000),
                (4, 'GPU', 'GeForce RTX 5060', None, 25000),
            ):
                db.add(Hardware(id=ident, type=kind, name=name, socket=socket,
                                raw_score=score, normalized_score=50))
            db.commit()
            quotes = {ident: SimpleNamespace(price_rub=price, source='regard', market='retail_ru',
                      source_url=None, observed_at=datetime.now(timezone.utc))
                      for ident, price in ((3, 14710), (4, 30000))}
            payload = WorkUpgradeRequest(cpu_id=1, gpu_id=2, purpose='programming',
                                         task_description='Docker и виртуальные машины',
                                         ram_manual={'capacity_gb': 8, 'type': 'DDR4'},
                                         mode='1080p_high', budget=30000)
            memory = StoreOffer(id=40, category='memory', name='DDR4 2x16GB 3200', price_rub=12000,
                                source='regard', url='https://www.regard.ru/product/40',
                                condition='new', observed_at=datetime.now(timezone.utc),
                                origin='feed', attributes='{}')
            with patch('app.services.prices.price_map', return_value=quotes), patch(
                    'app.services.offers.available_offers', return_value=[memory]):
                result = calculate_work_upgrade(payload, db)
            self.assertFalse(any(item['type'] == 'GPU' for item in result['options']))
            self.assertEqual(result['options'][0]['type'], 'memory')
            self.assertEqual(result['options'][0]['price'], 12000)
            self.assertEqual(result['options'][0]['offer_id'], 40)
            self.assertEqual(result['options'][-1]['type'], 'bundle')
            self.assertEqual(result['options'][-1]['price'], 26710)
            self.assertIsNone(result['memory_hint'])
            unknown_type = payload.model_copy(update={'ram_manual': payload.ram_manual.model_copy(update={'type': None})})
            with patch('app.services.prices.price_map', return_value=quotes), patch(
                    'app.services.offers.available_offers', return_value=[memory]):
                uncertain = calculate_work_upgrade(unknown_type, db)
            self.assertFalse(any(item['type'] in ('memory', 'bundle') for item in uncertain['options']))

    def test_unlimited_budget_with_empty_catalog_returns_explicit_partial(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from app.db.base import Base
        from app.services.builds import assemble
        engine=create_engine("sqlite://")
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as db:
                payload=self.request()
                payload.budget=None
                payload.auto_parts=True
                result=assemble(payload,db)
                self.assertEqual(result["status"],"partial")
                self.assertTrue(result["budget_unlimited"])
                self.assertIsNone(result["remaining_budget"])
        finally:
            engine.dispose()
