from itertools import combinations_with_replacement
from statistics import median
import sqlite3
import unittest

from app.services.offer_safety import peer_median, price_variant
from app.services.offers import signature
from app.services.search_projection import median_rejection


class PeerMedianTests(unittest.TestCase):
    def test_sql_rejection_matches_legacy_exclusion(self):
        sql = """WITH cohort(n,low,mid,high) AS (VALUES (?,?,?,?)),
            raw(goods_price,in_group) AS (VALUES (?,?)) SELECT """
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for minimum, ratio in ((2, .2), (3, .35)):
            expression = median_rejection('cohort', 'raw.in_group', minimum, ratio)
            for count in range(1, 7):
                for values in combinations_with_replacement((1, 2, 8, 20), count):
                    m = count // 2
                    slots = [values[i] if 0 <= i < count else None for i in (m-1, m, m+1)]
                    for excluded in (*set(values), None):
                        peers = list(values)
                        if excluded is not None:
                            peers.remove(excluded)
                        for price in (1, 2, 8, 20) if excluded is None else (excluded,):
                            expected = len(peers) >= minimum and price < ratio * median(peers)
                            actual, = db.execute(sql + expression + ' FROM cohort CROSS JOIN raw',
                                (count, *slots, price, excluded is not None)).fetchone()
                            self.assertEqual(bool(actual), expected)

    def test_price_variant_separates_packaging_memory_and_revision(self):
        self.assertEqual(price_variant('Ryzen 5 7500F OEM', 'CPU'), price_variant('Ryzen 5 7500F TRAY', 'CPU'))
        self.assertNotEqual(price_variant('Ryzen 5 7500F OEM', 'CPU'), price_variant('Ryzen 5 7500F BOX', 'CPU'))
        self.assertNotEqual(price_variant('RTX 5060 8GB Rev 2', 'GPU'), price_variant('RTX 5060 8GB Rev 3', 'GPU'))
        self.assertNotEqual(price_variant('RTX 5060 8GB Rev 2', 'GPU'), price_variant('RTX 5060 16GB Rev 2', 'GPU'))

    def test_gpu_signature_respects_hyphens_and_suffixes(self):
        self.assertEqual(signature('GeForce RTX-5060 8GB', 'GPU'), 'rtx5060')
        self.assertEqual(signature('RTX-5060-Ti 16GB', 'GPU'), 'rtx5060ti')
        self.assertEqual(signature('RTX 4070 Ti-SUPER', 'GPU'), 'rtx4070tisuper')
        self.assertIsNone(signature('RTX 50600', 'GPU'))

    def test_matches_old_median_with_duplicates_and_thresholds(self):
        for count in range(7):
            for prices in combinations_with_replacement(range(1, 5), count):
                for excluded in (None, *set(prices)):
                    peers = list(prices)
                    if excluded is not None:
                        peers.remove(excluded)
                    for minimum in (2, 3):
                        expected = median(peers) if len(peers) >= minimum else None
                        self.assertEqual(peer_median(prices, excluded, minimum), expected)
