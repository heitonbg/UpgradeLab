"""Import the verified December workbooks into an isolated copy and replay locally."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import time
from unittest.mock import patch

from profile_assembly import ROOT, create_engine, Session, select, closed_catalog_analysis

from app.api.manual_builds import InspectionRequest, inspect_manual_build
from app.api.calculate import post_calculate
from app.db.migrations import migrate_search_jobs, migrate_hardware_specifications, migrate_hardware_cpu_marks
from app.db.models import Base, HardwareSpecification, Listing, ListingOwner, SavedBuild, StoreOffer, User
from app.schemas.calculate import CalculateRequest
from app.services.builds import BuildRequest, assemble
from app.services.catalog_access import visible_catalog_ids
from app.services.catalog_import import apply_import, prepare_import
from app.services.manufacturer_specs import imported_reference
from app.services.retail_catalog_sync import _default_pack
from scripts.regard_feed import schema as regard_schema


STAMP = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


def protected_rows(db):
    return tuple(tuple(db.execute(select(model.__table__).order_by(*model.__table__.primary_key)))
                 for model in (HardwareSpecification, User, Listing, ListingOwner, SavedBuild))


def import_sources(engine, output, files):
    staging = ROOT / 'UpgradeLab_hardware_2026-12-07/hardware_specs_2026-12-07.json'
    expected = {item['store']: item['sha256'] for item in json.loads(staging.read_bytes())['metadata']['sources']}
    for source, path in files.items():
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected[source]:
                raise ValueError(f'Unexpected SHA-256 for {source}')

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(email='release-acceptance@example.invalid', name='Local fixture', password_hash='fixture')
        listing = Listing(title='Historical fixture', condition='used', price='1000',
                          contact='fixture', publication_status='removed')
        db.add_all([user, listing])
        db.flush()
        db.add_all([ListingOwner(user_id=user.id, listing_id=listing.id),
                    SavedBuild(user_id=user.id, data='{"config":{"scenario":"manual"},"result":{"parts":[]}}')])
        db.commit()
        before_migration = protected_rows(db)[1:]
    for _ in range(2):
        migrate_search_jobs(engine)
        migrate_hardware_specifications(engine)
        migrate_hardware_cpu_marks(engine)
    with Session(engine) as db:
        before = protected_rows(db)
        assert before[1:] == before_migration
    reports = {}
    for source, path in files.items():
        schema = regard_schema() if source == 'regard' else {**_default_pack(source), 'complete': True}
        mapping = output / f'{source}-schema.json'
        save(mapping, schema)
        permission = dict(source=source, development=True, public_display=False, commercial=False,
                          automatic_download=False, confirmed_at=STAMP.isoformat(),
                          basis='Owner supplied XLSX for local acceptance', owner_confirmed_by='UpgradeLab owner')
        started = time.perf_counter()
        plan = prepare_import(engine, path, mapping)
        receipt = apply_import(engine, path, mapping, plan, permission, analysis=True, allow_rejected=True)
        repeat = apply_import(engine, path, mapping, plan, permission, analysis=True, allow_rejected=True)
        assert repeat['idempotent'] and receipt['published'] == 0
        models, physical_keys, exact, availability = {}, {}, Counter(), Counter()
        for item in plan['rows']:
            category, hardware, title = item['category'], item['hardware_id'], item['normalized_title'].casefold()
            models.setdefault(category, set()).add(('hardware', hardware) if hardware else ('exact_title', title))
            reference = imported_reference(item)
            article = item.get('vendor_code')
            model_key = ('manufacturer', reference['id']) if reference else (
                'article', (item.get('brand') or '').casefold(), article.casefold(), title
            ) if article else ('exact_title', title)
            physical_keys.setdefault(category, set()).add(model_key)
            exact[bool(reference)] += 1
            availability[item['availability']] += 1
        reports[source] = {
            'receipt': receipt, 'repeat_idempotent': True,
            'distinct_model_keys_by_category': {category: len(keys) for category, keys in models.items()},
            'distinct_offer_model_keys_by_category': {category: len(keys) for category, keys in physical_keys.items()},
            'duplicates_rejected': Counter(i['reason'] for i in plan['report']['errors'])['duplicate_identity_or_url'],
            'accepted_with_manufacturer_fields': exact[True], 'accepted_without_snapshot_match': exact[False],
            'availability': availability, 'wall_with_repeat_s': time.perf_counter() - started,
        }
        print(source, receipt['accepted'], receipt['materialized_offers'], flush=True)
    with Session(engine) as db:
        assert protected_rows(db) == before
        assert not any(visible_catalog_ids(db).values())
        with closed_catalog_analysis(engine):
            visible = visible_catalog_ids(db)
            for source in files:
                offers = list(db.scalars(select(StoreOffer).where(StoreOffer.source == source)))
                reports[source]['closed_visible'] = sum(visible.get(row.id, False) for row in offers)
                reports[source]['visible_with_manufacturer_reference'] = sum(
                    visible.get(row.id, False) and bool(json.loads(row.attributes).get('catalog_import', {}).get(
                        'manufacturer_reference')) for row in offers)
    save(output / 'import.json', {'sources': reports, 'protected_rows_preserved': True,
                                'protected_row_counts': dict(zip(('specifications','users','listings','listing_owners','saved_builds'),
                                                                 map(len, before)))})


def replay(engine, output, only):
    archive = ROOT / '.artifacts/december-final-acceptance-after.jsonl'
    prior = list(map(json.loads, archive.read_text(encoding='utf-8').splitlines()))
    upgrades = ROOT / '.artifacts/december-final-four-upgrades.jsonl'
    restrictions = {'AM4-DDR4': ('AM4', 'DDR4'), 'AM5-DDR5': ('AM5', 'DDR5'),
                    'LGA1700-DDR4': ('LGA1700', 'DDR4'), 'LGA1700-DDR5': ('LGA1700', 'DDR5'),
                    'LGA1851-DDR5': ('LGA1851', 'DDR5')}
    with Session(engine) as db, closed_catalog_analysis(engine), output.open('w', encoding='utf-8') as stream:
        for sources in (['regard'], ['e2e4'], ['regard', 'e2e4']):
            for row in prior:
                label, task = row['label'], row['task']
                if only and label not in only:
                    continue
                socket, ram_type = restrictions.get(label, ('AUTO','AUTO'))
                minimum = 1000 if '1tb' in label else None
                request = BuildRequest(scenario='build', game=row['game'], mode=row['mode'], target_fps=row['target'],
                    budget=row['budget'], task_description=task, purpose='programming' if task else 'gaming',
                    workload='cpu_work' if task else 'gaming', socket=socket, ram_type=ram_type,
                    ram_capacity_gb=16, auto_parts=True, include_stretch=not minimum and socket == 'AUTO',
                    minimum_storage_gb=minimum, allow_platform_change=socket == 'AUTO',
                    selection_policy='target_fps', catalog_only=True, allow_store_fallback=False,
                    pricing_mode='offers', price_sources=sources)
                tick = time.perf_counter()
                result = assemble(request, db)
                elapsed = time.perf_counter() - tick
                inspections = []
                for card in [result, *result.get('alternatives', ()), *result.get('stretch_alternatives', ())]:
                    parts = [{'category': p['type'], 'name': p['name'], 'price': p.get('price'),
                              'quantity': p.get('quantity', 1), 'offer_id': p.get('offer_id')}
                             for p in card.get('parts', [])]
                    inspection = inspect_manual_build(InspectionRequest(parts=parts), db) if parts else None
                    inspections.append(inspection)
                stream.write(json.dumps(dict(label=label, sources=sources, seconds=elapsed,
                                             result=result, inspections=inspections), ensure_ascii=False, default=str)+'\n')
                stream.flush()
                print('+'.join(sources), label, result['status'], round(elapsed, 2), flush=True)
            if not only:
                for row in map(json.loads, upgrades.read_text(encoding='utf-8').splitlines()):
                    request = CalculateRequest.model_validate({**row['request'], 'price_sources': sources,
                                                               'catalog_only': True, 'refresh_avito_prices': False})
                    result = post_calculate(request, db)
                    stream.write(json.dumps(dict(label='upgrade', sources=sources, request=request.model_dump(),
                                                 result=result.model_dump()), ensure_ascii=False, default=str)+'\n')
                    stream.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--regard', type=Path)
    parser.add_argument('--e2e4', type=Path)
    parser.add_argument('--replay', type=Path)
    parser.add_argument('--only', nargs='+')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output.resolve() / 'december.analysis.db'
    if path.exists():
        parser.error('Choose a directory without an existing analysis database')
    if not args.replay and not (args.regard and args.e2e4):
        parser.error('Both XLSX originals are required for an import')
    shutil.copyfile(args.replay or ROOT / '.artifacts/cpu-archive-final/regard.analysis.db', path)
    engine = create_engine('sqlite:///' + path.as_posix())
    with patch('app.core.price_time.utc_now', lambda: STAMP), patch(
        'socket.socket', side_effect=AssertionError('Offline acceptance forbids sockets')
    ):
        try:
            if not args.replay:
                import_sources(engine, args.output, {'regard': args.regard, 'e2e4': args.e2e4})
            replay(engine, args.output / 'replay.jsonl', args.only)
        finally:
            engine.dispose()


if __name__ == '__main__':
    main()
