import json
import unittest
from pathlib import Path
from sqlalchemy import create_engine, inspect, select
from app.db.base import Base
from app.db.migrations import migrate_hardware_cpu_marks, migrate_hardware_specifications
from app.db.models import Hardware, HardwareSpecification


class HardwareSpecMigrationTests(unittest.TestCase):
    def test_verified_am5_socket_is_restored_without_rewriting_known_sockets(self):
        from sqlalchemy.orm import Session

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        with Session(engine) as db:
            for name, socket in [('AMD Ryzen 5 7500F', None), ('AMD Ryzen 5 7600', None),
                                 ('AMD Ryzen 5 7600X', 'AM5'), ('AMD Ryzen 5 7640HS', None)]:
                db.add(Hardware(type='CPU', name=name, raw_score=26506,
                                normalized_score=50, socket=socket))
            db.commit()
        migrate_hardware_cpu_marks(engine)
        with Session(engine) as db:
            self.assertEqual(list(db.scalars(select(Hardware.socket).order_by(Hardware.id))),
                             ['AM5', 'AM5', 'AM5', None])

    def test_exact_legacy_x3d_uplifts_are_removed_idempotently(self):
        from sqlalchemy.orm import Session

        engine = create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        rows = [
            Hardware(type='CPU', name='AMD Ryzen 9 9950X3D', raw_score=80624,
                     normalized_score=100, cores=16),
            Hardware(type='CPU', name='AMD Ryzen 9 9950X3D2', raw_score=72090,
                     normalized_score=90, cores=16),
            Hardware(type='CPU', name='Intel Core i5-12400F', raw_score=19680,
                     normalized_score=35, cores=6),
        ]
        with Session(engine) as db:
            db.add_all(rows)
            db.commit()
            row_ids = [row.id for row in rows]

        migrate_hardware_cpu_marks(engine)
        migrate_hardware_cpu_marks(engine)
        with Session(engine) as db:
            migrated = list(db.scalars(select(Hardware).order_by(Hardware.id)))
            self.assertEqual([row.id for row in migrated], row_ids)
            self.assertEqual([row.raw_score for row in migrated], [70108, 72090, 19680])
            self.assertEqual([row.cores for row in migrated], [16, 16, 6])
            self.assertEqual([row.normalized_score for row in migrated], [97, 100, 10])

    def test_hybrid_core_totals_and_provenance_are_repaired_idempotently(self):
        from sqlalchemy.orm import Session

        engine = create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        rows = [
            Hardware(type='CPU', name='Intel Core i5-13600K', raw_score=37432,
                     normalized_score=80, cores=6),
            Hardware(type='CPU', name='Intel Core Ultra 5 245K', raw_score=42994,
                     normalized_score=85, cores=6),
            Hardware(type='CPU', name='Intel Core i7-13790F', raw_score=40000,
                     normalized_score=82, cores=8),
            Hardware(type='CPU', name='Intel Core i5-12400F', raw_score=19680,
                     normalized_score=45, cores=6),
            Hardware(type='CPU', name='Intel Core 5 120', raw_score=20000,
                     normalized_score=48, cores=None),
            Hardware(type='CPU', name='Intel Core 5 120F', raw_score=20000,
                     normalized_score=48, cores=None),
        ]
        with Session(engine) as db:
            db.add_all(rows)
            db.commit()
            ids = [row.id for row in rows]

        migrate_hardware_cpu_marks(engine)
        migrate_hardware_cpu_marks(engine)
        with Session(engine) as db:
            migrated = list(db.scalars(select(Hardware).order_by(Hardware.id)))
            specs = {row.hardware_id: json.loads(row.specs_json)
                     for row in db.scalars(select(HardwareSpecification))}
            provenance = {row.hardware_id: json.loads(row.provenance_json)
                          for row in db.scalars(select(HardwareSpecification))}
            self.assertEqual([row.id for row in migrated], ids)
            self.assertEqual([row.cores for row in migrated], [14, 14, None, 6, 6, 6])
            self.assertEqual(specs[ids[0]]['cpu_cores'],
                             {'total': 14, 'performance': 6, 'efficient': 8})
            self.assertEqual(specs[ids[1]]['cpu_cores'],
                             {'total': 14, 'performance': 6, 'efficient': 8})
            self.assertIn('intel.com', provenance[ids[0]]['cpu_cores']['url'])
            self.assertIn('intel.com', provenance[ids[1]]['cpu_cores']['url'])
            self.assertEqual(specs[ids[4]]['cpu_cores'],
                             {'total': 6, 'performance': 6, 'efficient': 0})
            self.assertEqual(specs[ids[5]]['cpu_cores'],
                             {'total': 6, 'performance': 6, 'efficient': 0})
            self.assertIn('intel.com', provenance[ids[4]]['cpu_cores']['url'])
            self.assertIn('intel.com', provenance[ids[5]]['cpu_cores']['url'])

    def test_correct_vram_restores_matching_without_renaming_variants(self):
        from sqlalchemy.orm import Session
        from app.services.catalog_import import model_match

        variants = {
            'GeForce RTX 5090': (28, 32),
            'GeForce RTX 5090 D': (28, 32),
            'GeForce RTX 5090 D v2': (28, 24),
            'GeForce RTX 4080': (12, 16),
            'GeForce RTX 4080 Laptop GPU': (12, 12),
            'Radeon RX 9070 XT': (2, 16),
            'Radeon RX 9070': (2, 16),
            'Radeon RX 9070 GRE': (2, 12),
            'GeForce RTX 5070 Ti': (12, 16),
            'GeForce RTX 3080 Ti': (16, 12),
            'Radeon RX 7600 XT': (8, 16),
            'Intel Arc B580': (2, 12),
            'GeForce GTX 1630': (2, 4),
        }
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        with Session(engine) as db:
            for name, (old, _) in variants.items():
                db.add(Hardware(type='GPU', name=name, raw_score=38000, normalized_score=80, vram=old))
            db.commit()
        migrate_hardware_specifications(engine)
        migrate_hardware_specifications(engine)
        seed = json.loads((Path(__file__).resolve().parents[1] / 'seed_data.json').read_text(encoding='utf-8'))
        seeded_vram = {item['name']: item.get('vram') for item in seed['gpus']}
        with Session(engine) as db:
            rows = list(db.scalars(select(Hardware).order_by(Hardware.id)))
            for ident, row in enumerate(rows, 1):
                with self.subTest(model=row.name):
                    self.assertEqual(row.id, ident)
                    self.assertEqual(row.raw_score, 38000)
                    self.assertEqual(row.vram, variants[row.name][1])
                    if 'Laptop' not in row.name:
                        self.assertEqual(row.vram, seeded_vram[row.name])
                        offer = {'category': 'GPU', 'title': f'{row.name} {row.vram} ГБ'}
                        self.assertEqual(model_match(rows, offer), (row.id,'matched'))

    def test_versioned_gpu_memory_catalog_clears_ambiguous_and_shared_memory_values(self):
        from sqlalchemy.orm import Session

        engine = create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        with Session(engine) as db:
            db.add_all([
                Hardware(type='GPU', name='GeForce RTX 3060', raw_score=10000,
                         normalized_score=50, vram=12),
                Hardware(type='GPU', name='Radeon RX Vega Ryzen 5 5600GT', raw_score=1000,
                         normalized_score=20, vram=4),
                Hardware(type='GPU', name='DisplayLink USB Device Ryzen 9 6900HX', raw_score=100,
                         normalized_score=5, vram=16),
                Hardware(type='GPU', name='GeForce RTX 5060 Ti 16GB', raw_score=45000,
                         normalized_score=90, vram=8),
            ])
            db.commit()
            ids = [row.id for row in db.scalars(select(Hardware).order_by(Hardware.id))]

        migrate_hardware_specifications(engine)
        migrate_hardware_specifications(engine)
        with Session(engine) as db:
            rows = list(db.scalars(select(Hardware).order_by(Hardware.id)))
            specs = {row.hardware_id: json.loads(row.specs_json)
                     for row in db.scalars(select(HardwareSpecification))}
            provenance = {row.hardware_id: json.loads(row.provenance_json)
                          for row in db.scalars(select(HardwareSpecification))}
            self.assertEqual([row.id for row in rows], ids)
            self.assertEqual([row.vram for row in rows], [None, None, None, 16])
            self.assertEqual(specs[ids[3]]['gpu_memory']['memory']['memory_type']['value'], 'GDDR7')
            self.assertEqual(provenance[ids[3]]['gpu_memory.dedicated_vram_gb']['status'], 'official')
            self.assertEqual(db.query(HardwareSpecification).count(), 4)

    def test_unknown_legacy_capacity_is_not_retained_as_two_gb(self):
        from sqlalchemy.orm import Session

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        with Session(engine) as db:
            for name in ('RTX PRO 6000 Blackwell Workstation Edition', 'GeForce GT 730', 'GeForce GT 1030'):
                db.add(Hardware(type='GPU', name=name, raw_score=1000, normalized_score=20, vram=2))
            db.commit()
        migrate_hardware_specifications(engine)
        with Session(engine) as db:
            self.assertEqual([row.vram for row in db.scalars(select(Hardware).order_by(Hardware.id))],
                             [96, None, 2])

    def test_exact_cpu_specifications_repair_core_and_socket_without_changing_score(self):
        from sqlalchemy.orm import Session
        from app.services.cpu_specs import cpu_core_count

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Hardware.__table__.create(engine)
        with Session(engine) as db:
            db.add(Hardware(type='CPU', name='AMD Ryzen 7 8700F', raw_score=30833,
                            normalized_score=80, cores=4))
            db.commit()
        migrate_hardware_cpu_marks(engine)
        with Session(engine) as db:
            row = db.scalar(select(Hardware))
            self.assertEqual((row.cores, row.socket, row.raw_score), (8, 'AM5', 30833))
            self.assertEqual(cpu_core_count('Intel Core i3-14100F', 8), 4)

    def test_additive_migration_preserves_legacy_hardware_and_is_idempotent(self):
        engine = create_engine('sqlite:///:memory:')
        try:
            Hardware.__table__.create(engine)
            from sqlalchemy.orm import Session
            with Session(engine) as db:
                db.add(Hardware(type='CPU', name='legacy CPU', raw_score=1, normalized_score=1))
                db.commit()
            migrate_hardware_specifications(engine)
            migrate_hardware_specifications(engine)
            with Session(engine) as db:
                self.assertEqual(db.query(Hardware).count(), 1)
                self.assertEqual(db.query(HardwareSpecification).count(), 0)
            self.assertIn('hardware_specifications', inspect(engine).get_table_names())
        finally:
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
