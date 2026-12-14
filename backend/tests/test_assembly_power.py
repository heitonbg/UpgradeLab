import unittest
from types import SimpleNamespace

from app.services.assembly_policy import psu_requirement

class AssemblyPowerTests(unittest.TestCase):
    def test_low_power_desktop_rtx_2000_ada_does_not_require_850w(self):
        cpu = SimpleNamespace(name='Intel Core i5-12400F')
        gpu = SimpleNamespace(name='RTX 2000 Ada Generation')
        self.assertEqual(psu_requirement(cpu, gpu), 450)

    def test_high_turbo_power_increases_headroom_for_rtx_3080(self):
        gpu = SimpleNamespace(name="GeForce RTX 3080 10GB", vram=10)
        self.assertEqual(psu_requirement(SimpleNamespace(name="Intel Core i5-12400F"), gpu), 750)
        self.assertEqual(psu_requirement(SimpleNamespace(name="Intel Core i7-14700KF"), gpu), 850)

    def test_rtx_5090_preserves_manufacturer_system_floor(self):
        cpu = SimpleNamespace(name="AMD Ryzen 9 9950X")
        for name in ("GeForce RTX 5090", "GeForce RTX 5090 D", "GeForce RTX 5090D V2"):
            with self.subTest(name=name):
                self.assertGreaterEqual(psu_requirement(cpu, SimpleNamespace(name=name)), 1000)

    def test_rtx_4090_reserves_headroom_for_i9_13900f_turbo_power(self):
        gpu = SimpleNamespace(name="GeForce RTX 4090")
        self.assertEqual(psu_requirement(SimpleNamespace(name="Intel Core i9-13900F"), gpu), 1000)
