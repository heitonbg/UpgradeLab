"""Reproduce the build quality matrix using an isolated copy of Hardware and E2E4 XLSX.

Never copies accounts, listings or saved builds. The input SQLite is opened read-only.
No network adapters or background workers are started by this script.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hardware-db', type=Path, required=True)
    parser.add_argument('--e2e4-price', type=Path, required=True)
    parser.add_argument('--budgets', type=int, nargs='+', default=[40000, 60000, 80000, 90000, 100000, 120000, 150000, 200000, 300000])
    args = parser.parse_args()
    if not args.hardware_db.is_file() or not args.e2e4_price.is_file():
        parser.error('Both input files must exist; inputs are never downloaded.')
    directory = Path(tempfile.mkdtemp(prefix='upgradelab-quality-'))
    os.environ.update(DATABASE_URL='sqlite:///' + (directory / 'catalog.db').as_posix(),
                      STEAM_REQUIREMENTS_ENABLED='false', STEAM_WORKER_ENABLED='false',
                      REGARD_BOOTSTRAP_ON_START='false', REGARD_DAILY_SYNC_ENABLED='false',
                      REGARD_DOWNLOAD_ENABLED='false')
    from sqlalchemy import create_engine, insert, select, func
    from sqlalchemy.orm import Session
    from app.db.models import Base, Hardware, StoreOffer
    from app.services.retail_catalog_sync import ensure_partner_catalog_packs, import_price_pack
    from app.services.builds import BuildRequest, assemble

    engine = create_engine(os.environ['DATABASE_URL'])
    Base.metadata.create_all(engine)
    with sqlite3.connect(args.hardware_db.resolve().as_uri() + '?mode=ro', uri=True) as source:
        source.row_factory = sqlite3.Row
        rows = [dict(row) for row in source.execute('SELECT * FROM hardware')]
    with engine.begin() as connection:
        connection.execute(insert(Hardware), rows)
    packs = directory / 'catalog-import'
    ensure_partner_catalog_packs(packs)
    shutil.copyfile(args.e2e4_price, packs / 'e2e4' / 'price.xlsx')
    import_price_pack(engine, packs, 'e2e4')
    with Session(engine) as db:
        count = db.scalar(select(func.count()).select_from(StoreOffer))
    print(json.dumps({'directory': str(directory), 'hardware': len(rows), 'offers': count}), flush=True)
    results = []
    try:
        for index, budget in enumerate(args.budgets):
            game = ('CS2', 'Cyberpunk 2077', "Baldur's Gate 3")[index % 3]
            mode = ('1080p_high', '1440p_high', '4k_high')[index % 3]
            target = (60, 120, 144, 240)[index % 4]
            if budget == 90000:
                game, mode = 'CS2', '4k_high'
            if budget == 120000:
                game, mode, target = 'Cyberpunk 2077', '1440p_high', 60
            request = BuildRequest(scenario='build', catalog_only=True, auto_parts=True,
                                   ram_capacity_gb=16, socket='AUTO', ram_type='AUTO',
                                   budget=budget, game=game, mode=mode, target_fps=target,
                                   selection_policy='target_fps', price_sources=['e2e4'],
                                   allow_store_fallback=False)
            started = time.perf_counter()
            entry = {'request': request.model_dump(mode='json')}
            try:
                with Session(engine) as db:
                    entry['result'] = assemble(request, db)
                # Validate JSON before appending, so a serialization defect is recorded.
                json.dumps(entry, default=str)
            except Exception as error:
                entry = {'request': request.model_dump(mode='json'), 'error': str(error)}
            entry['seconds'] = time.perf_counter() - started
            results.append(entry)
            (directory / 'matrix.json').write_text(json.dumps(results, ensure_ascii=False, default=str), encoding='utf-8')
            print(json.dumps({'budget': budget, 'seconds': round(entry['seconds'], 2),
                              'total': entry.get('result', {}).get('total_price'),
                              'error': entry.get('error')}), flush=True)
    finally:
        engine.dispose()
    print('Evidence: ' + str(directory / 'matrix.json'))


if __name__ == '__main__':
    main()
