"""Remove retired price series and community benchmark tables from an existing SQLite file."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


RETIRED_TABLES = (
    'catalog_price_corrections',
    'catalog_daily_prices',
    'catalog_observations',
    'benchmark_captures',
    'benchmark_quotas',
    'benchmark_submissions',
)
CORE_TABLES = {'hardware', 'store_offers', 'catalog_products', 'catalog_imports'}


def migrate(path: Path, *, apply: bool = False) -> dict:
    database = path.resolve(strict=True)
    if not database.is_file():
        raise ValueError('Укажите файл SQLite UpgradeLab')
    mode = 'rw' if apply else 'ro'
    with closing(sqlite3.connect(f'{database.as_uri()}?mode={mode}', uri=True)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        tables = {name.casefold() for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not CORE_TABLES <= tables:
            raise ValueError('Файл не содержит ожидаемую схему SQLite UpgradeLab')
        retired = [table for table in RETIRED_TABLES if table in tables]
        if apply and retired:
            for table, parent in db.execute('''
                SELECT m.name, f."table" FROM sqlite_schema AS m
                JOIN pragma_foreign_key_list(m.name) AS f
                WHERE m.type = 'table'
            '''):
                if table.casefold() not in retired and parent.casefold() in retired:
                    raise ValueError(f'Таблица {table} ссылается на удаляемую таблицу {parent}')
            names = re.compile(r'\b(?:' + '|'.join(retired) + r')\b', re.IGNORECASE)
            for name, owner, sql in db.execute("SELECT name, tbl_name, sql FROM sqlite_schema WHERE type IN ('view', 'trigger')"):
                if owner.casefold() not in retired and sql and names.search(sql):
                    raise ValueError(f'Объект {name} ссылается на удаляемые таблицы')
            for table in retired:
                db.execute(f'DROP TABLE "{table}"')
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Проверка целостности SQLite не пройдена')
    return {'applied': apply, 'tables': retired}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path, help='Путь к существующей SQLite UpgradeLab')
    parser.add_argument('--apply', action='store_true', help='Удалить перечисленные таблицы. Без флага доступен просмотр.')
    args = parser.parse_args()
    print(json.dumps(migrate(args.database, apply=args.apply), ensure_ascii=False))


if __name__ == '__main__':
    main()
