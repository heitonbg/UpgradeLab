"""Build the optional search projection in an explicitly selected SQLite file."""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from sqlalchemy import URL, create_engine

from app.services.search_projection import rebuild


def backup_database(source, target):
    with target.open('xb'):
        pass
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
        with closing(sqlite3.connect(target)) as snapshot:
            original.backup(snapshot)
            if snapshot.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise RuntimeError('SQLite backup integrity check failed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--backup', type=Path, help='New path for an online SQLite backup before the build')
    args = parser.parse_args()
    path = args.database.resolve(strict=True)
    if not path.is_file():
        parser.error('An existing SQLite database file is required.')
    if args.backup:
        backup_database(path, args.backup.resolve())
    engine = create_engine(URL.create('sqlite', database=str(path)))
    try:
        with engine.begin() as connection:
            print(f'Projection rows filled: {rebuild(connection)}')
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
