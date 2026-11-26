import json
import unittest
from types import SimpleNamespace

from app.services.catalog_facets import catalog_specs


def specs(category, name, **attributes):
    row = SimpleNamespace(category=category, condition='new', name=name,
                          attributes=json.dumps(attributes))
    return catalog_specs(row)


class CatalogFacetTests(unittest.TestCase):
    def test_motherboard_socket_chipset_format_and_memory_are_independent(self):
        actual = specs('motherboard', 'Gigabyte B650M DDR5 Micro-ATX')
        self.assertEqual(actual['chipset'], ('B650',))
        self.assertEqual(actual['socket'], ('AM5',))
        self.assertEqual(actual['ram_type'], ('DDR5',))
        self.assertEqual(actual['form_factor'], ('Micro-ATX',))
        self.assertEqual(actual['manufacturer'], ('GIGABYTE',))
        self.assertEqual(specs('motherboard', 'ASRock B860M')['socket'], ('LGA1851',))
        self.assertNotIn('ram_type', specs('motherboard', 'Gigabyte H610M'))

    def test_memory_generation_and_total_kit_capacity(self):
        for generation in ('DDR3', 'DDR4', 'DDR5'):
            actual = specs('memory', f'Kingston {generation} 2x8GB KIT')
            self.assertEqual(actual['ram_type'], (generation,))
            self.assertEqual(actual['capacity_gb'], ('16',))
        self.assertNotIn('capacity_gb', specs('memory', 'Kingston DDR4 2x8GB KIT', capacity_gb=8))

    def test_gpu_memory_comes_from_exact_offer(self):
        actual = specs('GPU', 'Sapphire Radeon RX 9070 XT 16GB')
        self.assertEqual(actual['vram_gb'], ('16',))
        self.assertEqual(actual['gpu_vendor'], ('AMD',))
        self.assertEqual(actual['manufacturer'], ('SAPPHIRE',))
        self.assertNotIn('vram_gb', specs('GPU', 'Radeon RX 9070 XT'))
        self.assertNotIn('vram_gb', specs('GPU', 'GeForce RTX 4060 Ti 8GB / 16GB'))
        self.assertNotIn('availability', specs('GPU', 'GeForce RTX 5060'))

    def test_case_uses_declared_supported_board_sizes(self):
        actual = specs('case', 'Корпус', board_formats=['mATX', 'Mini-ITX'])
        self.assertEqual(actual['form_factor'], ('Micro-ATX', 'Mini-ITX'))
        self.assertEqual(specs('cooler', 'Кулер', sockets=['AM4', 'AM5'])['socket'], ('AM4', 'AM5'))

    def test_extended_filters_use_explicit_offer_specs(self):
        cases = [
            ('CPU', 'AMD Ryzen 7 5700X 8 ядер OEM', 'cores', '8'),
            ('motherboard', 'MSI B650 Wi-Fi 6E', 'wifi_standard', 'WI-FI 6E'),
            ('memory', 'DDR5 6000 MT/s (2x16GB)', 'speed_mt_s', '6000'),
            ('memory', 'DDR5 6000 MT/s (2x16GB)', 'modules', '2'),
            ('GPU', 'GeForce RTX 5070 12GB GDDR7', 'gpu_memory_type', 'GDDR7'),
            ('storage', 'SSD NVMe M.2 PCIe 4.0', 'pcie_generation', '4'),
            ('psu', 'DeepCool PN850M 80 Plus Gold', 'efficiency', 'GOLD'),
            ('case', 'Компьютерный корпус Mid-Tower', 'case_type', 'MID Tower'),
            ('cooler', 'СЖО ARCTIC 360 мм', 'radiator_mm', '360'),
        ]
        for category, title, key, expected in cases:
            with self.subTest(title=title, key=key):
                self.assertEqual(specs(category, title)[key], (expected,))
        self.assertNotIn('speed_mt_s', specs('memory', 'DDR5 16GB'))
