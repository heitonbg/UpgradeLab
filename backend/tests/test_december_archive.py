"""Reproduce the two reported ranking issues on the retained Regard archive."""
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.migrations import migrate_hardware_cpu_marks, migrate_hardware_specifications
from app.services.builds import BuildRequest, assemble
from app.services.catalog_access import closed_catalog_analysis, fixture_catalog


ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / '.artifacts/cpu-archive-final/regard.analysis.db'


@unittest.skipUnless(ARCHIVE.is_file(), 'historical Regard replay archive unavailable')
class DecemberArchiveTests(unittest.TestCase):
    def replay(self, **overrides):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / 'regard.analysis.db'
            shutil.copyfile(ARCHIVE, copy)
            engine = create_engine('sqlite:///' + copy.as_posix())
            try:
                migrate_hardware_specifications(engine)
                migrate_hardware_cpu_marks(engine)
                with Session(engine) as db, closed_catalog_analysis(engine), fixture_catalog(), patch(
                    'app.core.price_time.utc_now', return_value=datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
                ), patch('socket.socket', side_effect=AssertionError('Offline replay')):
                    return assemble(BuildRequest(**({
                        'scenario': 'build', 'game': "Baldur's Gate 3", 'mode': '1440p_high',
                        'budget': 150000, 'target_fps': 60, 'socket': 'AUTO', 'ram_type': 'AUTO',
                        'ram_capacity_gb': 16, 'auto_parts': True, 'price_sources': ['regard'],
                        'catalog_only': True, 'pricing_mode': 'offers', 'selection_policy': 'target_fps',
                        'allow_store_fallback': False,
                    } | overrides)), db)
            finally:
                engine.dispose()

    def test_performance_build_can_buy_larger_ssd_within_budget(self):
        result = self.replay()
        fast = max([result, *result['alternatives']], key=lambda item: item['fps_result']['average_fps'])
        self.assertGreater(fast['fps_result']['average_fps'], result['fps_result']['average_fps'])
        drive = next(part for part in fast['parts'] if part['type'] == 'storage')
        self.assertGreaterEqual(drive['quality']['capacity_gb'], 960)
        self.assertLessEqual(fast['total_price'], 150000)

    def test_docker_can_choose_useful_igpu_configuration_with_no_storage_minimum(self):
        result = self.replay(game='CS2', mode='1080p_high', workload='cpu_work',
                             purpose='programming', task_description='Docker и виртуальные машины', budget=120000)
        self.assertTrue(result.get('integrated_graphics'))
        self.assertGreaterEqual(result['work_assessment']['storage_gb'], 960)
        self.assertGreaterEqual(result['work_assessment']['ram_gb'], 32)
        self.assertLess(result['total_price'], 90740)
