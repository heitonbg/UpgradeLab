import unittest
from types import SimpleNamespace

from app.services.assembly_policy import psu_requirement


class AssemblyPowerTests(unittest.TestCase):
    def test_high_turbo_power_increases_headroom_for_rtx_3080(self):
        gpu = SimpleNamespace(name="GeForce RTX 3080 10GB", vram=10)
        self.assertEqual(psu_requirement(SimpleNamespace(name="Intel Core i5-12400F"), gpu), 750)
        self.assertEqual(psu_requirement(SimpleNamespace(name="Intel Core i7-14700KF"), gpu), 850)

    def test_rtx_5090_preserves_manufacturer_system_floor(self):
        self.assertGreaterEqual(psu_requirement(SimpleNamespace(name="AMD Ryzen 9 9950X"),
                                                SimpleNamespace(name="GeForce RTX 5090")), 1000)
