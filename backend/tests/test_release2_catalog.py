import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copyfile
from unittest.mock import patch
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.services.builds import BuildRequest, assemble
from app.services.catalog_access import closed_catalog_analysis


ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / '.artifacts/release2-real-before/december.analysis.db'


@unittest.skipUnless((ARCHIVE.parent / 'import.json').exists(), 'isolated December price import required')
class Release2CatalogAcceptanceTests(unittest.TestCase):
    def test_e2e4_container_build_prefers_affordable_integrated_graphics(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'december.analysis.db'
            copyfile(ARCHIVE, path)
            engine = create_engine('sqlite:///' + path.as_posix())
            try:
                stamp = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
                with Session(engine) as db, closed_catalog_analysis(engine), patch(
                    'app.core.price_time.utc_now', lambda: stamp
                ), patch('socket.socket', side_effect=AssertionError('Offline replay')):
                    for sources in (['e2e4'], ['regard', 'e2e4']):
                        with self.subTest(sources=sources):
                            result = assemble(BuildRequest(
                                scenario='build', game='CS2', mode='1080p_high', target_fps=60, budget=120000,
                                task_description='Docker и виртуальные машины', purpose='programming',
                                workload='cpu_work', socket='AUTO', ram_type='AUTO', ram_capacity_gb=16,
                                auto_parts=True, selection_policy='target_fps', catalog_only=True,
                                allow_store_fallback=False, pricing_mode='offers', price_sources=sources,
                            ), db)
                            self.assertEqual(result['status'], 'draft')
                            self.assertTrue(result.get('integrated_graphics'))
                            self.assertGreaterEqual(result['work_assessment']['storage_gb'], 960)
                            self.assertLessEqual(result['total_price'], 76000)
                            if len(sources) == 2:
                                upgrades = [v for v in result['alternatives'] if v.get('integrated_graphics')
                                            and v['actual_config']['ram_capacity_gb'] >= 64]
                                self.assertTrue(upgrades)
                                for upgrade in upgrades:
                                    self.assertLessEqual(upgrade['total_price'], 120000)
                                    self.assertEqual(sum(p['price'] for p in upgrade['parts']), upgrade['total_price'])
                                    self.assertEqual(upgrade['work_assessment']['ram_gb'], upgrade['actual_config']['ram_capacity_gb'])
            finally:
                engine.dispose()
