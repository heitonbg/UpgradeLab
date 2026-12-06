import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from scripts.retire_optional_features import RETIRED_TABLES, migrate


class RetiredFeatureMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'legacy.sqlite'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE hardware (id INTEGER PRIMARY KEY, raw_score INTEGER);
                CREATE TABLE store_offers (id INTEGER PRIMARY KEY, price_rub INTEGER, observed_at TEXT);
                CREATE TABLE catalog_products (key TEXT PRIMARY KEY, offer_id INTEGER);
                CREATE TABLE catalog_imports (key TEXT PRIMARY KEY, report TEXT);
                CREATE TABLE saved_builds (id INTEGER PRIMARY KEY, data TEXT);
                CREATE TABLE benchmark_sources (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE benchmark_measurements (id INTEGER PRIMARY KEY, fps REAL);
                INSERT INTO hardware VALUES (1, 20000);
                INSERT INTO store_offers VALUES (1, 1000, '2026-11-23 04:51:50');
                INSERT INTO catalog_products VALUES ('part', 1);
                INSERT INTO catalog_imports VALUES ('receipt', '{"published":1}');
                INSERT INTO saved_builds VALUES (1, '{"price_snapshot":{}}');
                INSERT INTO benchmark_sources VALUES (1, 'fixture source');
                INSERT INTO benchmark_measurements VALUES (1, 90.5);
            ''')
            db.execute('CREATE TABLE benchmark_submissions (id INTEGER PRIMARY KEY)')
            db.execute('CREATE TABLE benchmark_captures (submission_id INTEGER REFERENCES benchmark_submissions(id))')
            for table in set(RETIRED_TABLES) - {'benchmark_submissions', 'benchmark_captures'}:
                db.execute(f'CREATE TABLE {table} (payload BLOB)')
                db.execute(f'INSERT INTO {table} VALUES (zeroblob(8192))')
            db.execute('INSERT INTO benchmark_submissions VALUES (1)')
            db.execute('INSERT INTO benchmark_captures VALUES (1)')

    def test_preview_and_repeat_preserve_active_data_and_curated_measurements(self):
        before = self.path.read_bytes()
        self.assertEqual(set(migrate(self.path)['tables']), set(RETIRED_TABLES))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(set(migrate(self.path, apply=True)['tables']), set(RETIRED_TABLES))
        self.assertEqual(migrate(self.path, apply=True)['tables'], [])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('SELECT price_rub, observed_at FROM store_offers').fetchone(),
                             (1000, '2026-11-23 04:51:50'))
            self.assertEqual(db.execute('SELECT report FROM catalog_imports').fetchone()[0], '{"published":1}')
            self.assertEqual(db.execute('SELECT data FROM saved_builds').fetchone()[0], '{"price_snapshot":{}}')
            self.assertEqual(db.execute('SELECT raw_score FROM hardware').fetchone()[0], 20000)
            self.assertEqual(db.execute('SELECT fps FROM benchmark_measurements').fetchone()[0], 90.5)

    def test_live_foreign_key_dependency_blocks_all_drops(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE extension (submission_id INTEGER REFERENCES benchmark_submissions(id))')
        with self.assertRaisesRegex(ValueError, 'extension'):
            migrate(self.path, apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            self.assertTrue(set(RETIRED_TABLES) <= tables)

    def test_unrelated_or_missing_database_is_left_alone(self):
        path = self.path.with_name('unrelated.sqlite')
        with self.assertRaises(FileNotFoundError):
            migrate(path, apply=True)
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE benchmark_submissions (id INTEGER)')
        with self.assertRaisesRegex(ValueError, 'UpgradeLab'):
            migrate(path, apply=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute('SELECT * FROM benchmark_submissions')
