import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from tools.gpu_memory_catalog import (
    apply_database, build_catalog, build_record, preview_database,
    restore_database_backup, validate_catalog,
)


class GpuMemoryCatalogTests(unittest.TestCase):
    def test_curated_memory_fact_keys_have_no_casefold_collisions(self):
        from app.services.gpu_memory_facts import GPU_MEMORY_FACTS
        keys = [name.casefold() for name in GPU_MEMORY_FACTS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_all_seed_adapters_are_audited_and_have_explicit_memory_status(self):
        seed = json.loads((ROOT / "backend/seed_data.json").read_text(encoding="utf-8"))
        catalog = build_catalog()
        self.assertEqual(len(catalog["records"]), len(seed["gpus"]))
        self.assertTrue(validate_catalog(catalog))
        self.assertTrue(all(row["memory"]["dedicated_vram_gb"]["status"] for row in catalog["records"]))

    def test_virtual_gpu_profiles_report_allocated_framebuffer_separately(self):
        row = build_record({"name": "GRID RTX6000-6Q", "vram": None, "score": 1})
        self.assertIsNone(row["memory"]["dedicated_vram_gb"]["value"])
        self.assertEqual(row["device_type"]["value"], "virtual_adapter")
        self.assertEqual(row["memory"]["virtual_framebuffer_gb"]["value"], 6)
        self.assertEqual(row["memory"]["virtual_framebuffer_gb"]["status"], "official")

    def test_integrated_gpu_has_shared_memory_not_fixed_vram(self):
        row = build_record({"name": "Radeon Ryzen 7 PRO 5800H", "vram": 8, "score": 1})
        self.assertEqual(row["device_type"]["value"], "integrated")
        self.assertIsNone(row["memory"]["dedicated_vram_gb"]["value"])
        self.assertEqual(row["memory"]["shared_system_memory"]["value"], True)

    def test_researched_legacy_and_datacenter_capacities_are_source_backed(self):
        cases = {
            "GeForce GTX TITAN X": 12,
            "A100-SXM4-40GB": 40,
            "Radeon R9 390X": 8,
        }
        for name, capacity in cases.items():
            with self.subTest(name=name):
                row = build_record({"name": name, "vram": None, "score": 1})
                fact = row["memory"]["dedicated_vram_gb"]
                self.assertEqual(fact["value"], capacity)
                self.assertIn(fact["status"], {"official", "secondary"})
                self.assertTrue(fact["source"].startswith("https://"))

    def test_researched_display_and_legacy_adapters_have_memory_facts(self):
        cases = {
            "Barco MXRV-7100": 16,
            "Barco MXRV-3100": 4,
            "EIZO MED-XN44": 4,
            "EIZO Quadro MED-XN92": 8,
            "EIZO Quadro MED-XN91": 8,
            "Moore Threads MTT S80": 16,
            "Moore Threads MTT S70": 7,
            "Moore Threads MTT S30": 4,
            "NVIDIA L2": 24,
            "L2": 24,
            "Intel Arc A310 LP": 4,
        }
        for name, capacity in cases.items():
            with self.subTest(name=name):
                row = build_record({"name": name, "vram": None, "score": 1})
                fact = row["memory"]["dedicated_vram_gb"]
                self.assertEqual(fact["value"], capacity)
                self.assertTrue(fact["source"].startswith("https://"))

        glenfly = build_record({"name": "Glenfly Arise1020", "vram": None, "score": 1})
        self.assertEqual(glenfly["memory"]["possible_vram_variants_gb"]["value"], [2, 4])
        self.assertEqual(glenfly["memory"]["possible_vram_variants_gb"]["status"], "ambiguous")
        fantasy = build_record({"name": "Beijing Fantasy Technology Fantasy II-M", "vram": None, "score": 1})
        self.assertEqual(fantasy["memory"]["possible_vram_variants_gb"]["value"], [2, 4, 8])
        intel_pro = build_record({"name": "Intel Arc Pro", "vram": None, "score": 1})
        self.assertEqual(intel_pro["memory"]["possible_vram_variants_gb"]["value"], [6, 8, 12, 16, 24, 32])

    def test_driver_and_usb_display_adapters_are_not_misreported_as_physical_gpus(self):
        for name in ("SMI USB Display", "VMware Horizon Indirect Display Driver",
                     "Microsoft Basic Display Adapter Ryzen 3 7330U",
                     "Moore Threads S3000 MTvGPU-1132", "Insignia USB3.0 to dual HDMI Adapter"):
            with self.subTest(name=name):
                row = build_record({"name": name, "vram": None, "score": 1})
                self.assertEqual(row["device_type"]["value"], "virtual_adapter")
                self.assertEqual(row["record_status"], "not_a_physical_gpu")
                self.assertIsNone(row["memory"]["dedicated_vram_gb"]["value"])

    def test_mobile_and_zhaoxin_integrated_gpus_use_shared_memory_classification(self):
        for name in ("XiaoMi 9 Adreno 640 GPU", "Redmi K20 Pro Adreno 640 GPU",
                     "ZX C-1190", "Intel 1st Generation Intel HD", "Custom GPU 0932"):
            with self.subTest(name=name):
                row = build_record({"name": name, "vram": None, "score": 1})
                self.assertEqual(row["device_type"]["value"], "integrated")
                self.assertEqual(row["record_status"], "shared_system_memory")

    def test_exact_capacity_sku_is_not_overridden_by_ambiguous_family_variants(self):
        cases = {
            "GeForce RTX 3080 12GB": 12,
            "GeForce RTX 4060 Ti 16GB": 16,
            "GeForce GTX 1060 3GB": 3,
            "GeForce GTX 1060 5GB": 5,
        }
        seed = json.loads((ROOT / "backend/seed_data.json").read_text(encoding="utf-8"))
        source_rows = {row["name"]: row for row in seed["gpus"]}
        for name, capacity in cases.items():
            with self.subTest(name=name):
                record = build_record(source_rows[name])
                self.assertEqual(record["memory"]["dedicated_vram_gb"]["value"], capacity)
                self.assertNotEqual(record["memory"]["dedicated_vram_gb"]["status"], "ambiguous")

    def test_multi_gpu_card_keeps_per_gpu_vram_distinct_from_total_memory(self):
        record = build_record({"name": "GeForce GTX 690", "vram": None, "score": 1})
        self.assertEqual(record["memory"]["dedicated_vram_gb"]["value"], 2)
        self.assertEqual(record["memory"]["physical_gpu_count"]["value"], 2)
        self.assertEqual(record["memory"]["aggregate_vram_gb"]["value"], 4)

    def test_isolated_database_preview_apply_backup_and_restore(self):
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        from app.db.models import Hardware, HardwareSpecification

        artifact_root = ROOT / ".artifacts"
        artifact_root.mkdir(exist_ok=True)
        catalog = build_catalog()
        with tempfile.TemporaryDirectory(dir=artifact_root, prefix="gpu-catalog-test-") as temp_dir:
            temp_path = Path(temp_dir)
            target = temp_path / "isolated.sqlite"
            engine = create_engine(f"sqlite:///{target.as_posix()}")
            try:
                Hardware.__table__.create(engine)
                HardwareSpecification.__table__.create(engine)
                with Session(engine) as db:
                    known = Hardware(type="GPU", name="GeForce RTX 3080 12GB", raw_score=1,
                                     normalized_score=1, vram=2)
                    ambiguous = Hardware(type="GPU", name="GeForce RTX 3060", raw_score=2,
                                         normalized_score=2, vram=12)
                    db.add_all([known, ambiguous])
                    db.commit()
                    db.add(HardwareSpecification(hardware_id=known.id, normalized_name=known.name,
                                                 specs_json=json.dumps({"keep": "yes"}),
                                                 provenance_json=json.dumps({"keep": {"url": "https://example.test"}}),
                                                 conflicts_json="[]"))
                    db.commit()

                preview = preview_database(target, catalog)
                self.assertEqual(preview["matched"], 2)
                self.assertEqual(len(preview["vram_updates"]), 2)
                backup = apply_database(target, catalog, temp_path / "backups")
                with Session(engine) as db:
                    rows = {r.name: r for r in db.scalars(select(Hardware))}
                    self.assertEqual(rows["GeForce RTX 3080 12GB"].vram, 12)
                    self.assertIsNone(rows["GeForce RTX 3060"].vram)
                    spec = db.scalar(select(HardwareSpecification).where(
                        HardwareSpecification.hardware_id == rows["GeForce RTX 3080 12GB"].id))
                    self.assertEqual(json.loads(spec.specs_json)["keep"], "yes")
                    self.assertIn("gpu_memory", json.loads(spec.specs_json))
                    self.assertIn("keep", json.loads(spec.provenance_json))
                target.write_bytes(b"corrupt for restore test")
                restore_database_backup(target, backup)
                restored = create_engine(f"sqlite:///{target.as_posix()}")
                try:
                    with restored.connect() as conn:
                        self.assertEqual(conn.exec_driver_sql("select count(*) from hardware").scalar_one(), 2)
                finally:
                    restored.dispose()
            finally:
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
