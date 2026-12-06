"""Profile local catalog search against isolated synthetic SQLite data."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, thread_time
from statistics import median
from math import ceil
from contextlib import ExitStack, nullcontext
from unittest.mock import patch
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from sqlalchemy import create_engine, event, insert
from sqlalchemy.orm import Session
from app.db.models import CatalogAccess, CatalogProduct, Hardware, Listing, ListingOwner, StoreOffer, User
from app.db.base import Base
from app.schemas.offers import SearchOffers
from app.services.offers import search_offers
from app.services.search_projection import rebuild


def run(size, repeats, clients, compare=False, mixed=False, memory=False, linked=0, only=None, projection=False):
    with TemporaryDirectory() as directory, ExitStack() as cleanup:
        engine = create_engine('sqlite:///' + (Path(directory) / 'profile.db').as_posix())
        cleanup.callback(engine.dispose)
        Base.metadata.create_all(engine)
        names = ('GeForce RTX 5060', 'GeForce RTX 4060', 'AMD Ryzen 5 7500F')
        observed = datetime.now(timezone.utc).replace(tzinfo=None)
        with engine.begin() as connection:
            if linked:
                connection.execute(insert(Hardware), [
                    dict(id=i+1, name=name, type='CPU' if i == 2 else 'GPU',
                         raw_score=22000, normalized_score=50, vram=None if i == 2 else 8,
                         socket='AM5' if i == 2 else None)
                    for i, name in enumerate(names)
                ])
            for start in range(0, size, 1000):
                batch = range(start, min(size, start + 1000))
                connection.execute(insert(StoreOffer), [
                    dict(id=i+1, source='e2e4' if mixed and i % 5 < 2 else 'regard',
                         url=f'https://moscow.e2e4online.ru/catalog/item/{i+1}/' if mixed and i % 5 < 2
                         else f'https://www.regard.ru/product/{i+1}/item',
                         name=names[i % 3], category='CPU' if i % 3 == 2 else 'GPU',
                         price_rub=10000 + i % 80000, condition='new',
                         hardware_id=i % 3 + 1 if (i // 3) % 100 < linked else None,
                         observed_at=observed,
                         origin='catalog_import' if mixed and i % 5 < 2 else 'public_page', attributes='{}')
                    for i in batch
                ])
                products = [dict(key=f'fixture-e2e4-{i}', source='e2e4', external_key=str(i),
                                 payload='{"eligible":true}', offer_id=i+1)
                            for i in batch if mixed and i % 5 < 2]
                if products:
                    connection.execute(insert(CatalogProduct), products)
            if mixed:
                rights = dict(source='e2e4', development=True, public_display=True, commercial=False,
                              automatic_download=False, basis='Synthetic benchmark fixture',
                              owner_confirmed_by='Fixture maintainer', confirmed_at='2020-01-01T00:00:00Z')
                connection.execute(insert(CatalogAccess), dict(
                    source='e2e4', rights=json.dumps(rights), public_enabled=True, fixture=False))
                connection.execute(insert(User), dict(
                    id=1, name='Fixture seller', email='fixture@example.invalid', password_hash='unused'))
                connection.execute(insert(Listing), dict(
                    id=1, title=names[0], price='17000', category='GPU', condition='Б/У', contact='fixture',
                    description='', listing_type='sale', publication_status='active', created_at=observed, updated_at=observed))
                connection.execute(insert(ListingOwner), dict(listing_id=1, user_id=1))
            if compare or projection:
                rebuild(connection)

        @event.listens_for(engine, 'before_cursor_execute')
        def start_sql(conn, cursor, statement, parameters, context, many):
            context.audit_start = perf_counter()

        @event.listens_for(engine, 'after_cursor_execute')
        def stop_sql(conn, cursor, statement, parameters, context, many):
            if 'audit' in conn.info:
                sample = conn.info['audit']
                sample[0] += 1
                sample[1] += (perf_counter() - context.audit_start) * 1000
                if ('facet_counts AS' in statement or
                        ('FROM store_offers' in statement and 'ORDER BY store_offers.price_rub' in statement)):
                    sample[2] = (statement, parameters)

        def measure(scenario):
            query, filters = scenario
            sample = [0, 0, None, 0]
            with engine.connect() as conn, Session(bind=conn) as db:
                @event.listens_for(db, 'loaded_as_persistent')
                def count_offers(_, instance):
                    if isinstance(instance, StoreOffer):
                        sample[3] += 1

                conn.info['audit'] = sample
                try:
                    start, cpu = perf_counter(), thread_time()
                    result = search_offers(db, SearchOffers(query=query, catalog_only=True, **filters))
                    service = perf_counter()
                    body = json.dumps(result, default=str, ensure_ascii=False).encode()
                    end = perf_counter()
                    measured = [1000 * (end-start), sample[0], sample[1], 1000 * (end-service),
                                len(body), 1000 * (thread_time()-cpu), result['diagnostics']['matched'], sample[3]]
                    plan = []
                    if sample[2]:
                        sql, params = sample[2]
                        plan = [row[-1] for row in conn.exec_driver_sql('EXPLAIN QUERY PLAN ' + sql, params)]
                    return measured, plan
                finally:
                    conn.info.pop('audit', None)

        all_sources = ['regard', 'e2e4', 'upgradelab'] if mixed else ['regard']
        for query, filters in [
            ('RTX', dict(sources=all_sources)),
            ('RTX 5060', dict(sources=['regard'], category='GPU', max_price=40000)),
            ('rtx5060', dict(sources=['regard', 'e2e4', 'upgradelab'], category='GPU')),
            ('Ryzen 5 7500F', dict(sources=['regard'], category='CPU')),
            ('', dict(sources=all_sources, category='GPU')),
            ('RTX', dict(sources=['upgradelab'])),
            ('nonexistent', dict(sources=all_sources, category='GPU')),
            ('nonexistent', dict(sources=['upgradelab'])),
        ]:
            if only is not None and query != only:
                continue
            for variant in (('legacy', 'projection') if compare else ('projection',) if projection else ('current',)):
                use = patch('app.services.offers.search_page', return_value=None) if variant == 'legacy' else nullcontext()
                with use, ThreadPoolExecutor(max_workers=clients) as pool:
                    if compare or projection:
                        pool.submit(measure, (query, filters)).result()
                    results = list(pool.map(measure, [(query, filters)] * repeats))
                    peak = None
                    if memory:
                        tracemalloc.start()
                        try:
                            pool.submit(measure, (query, filters)).result()
                            peak = tracemalloc.get_traced_memory()[1]
                        finally:
                            tracemalloc.stop()
                summarize(size, clients, query, filters, repeats, results, variant, peak, linked)


def summarize(size, clients, query, filters, repeats, results, variant, peak, linked):
    samples, plans = zip(*results)
    latencies = sorted(row[0] for row in samples)
    print(json.dumps(dict(rows=size, clients=clients, query=query, filters=filters, variant=variant, linked_percent=linked,
                          p50_ms=round(median(latencies), 2),
                          p95_ms=round(latencies[ceil(.95 * repeats)-1], 2),
                          median_sql_count=median(row[1] for row in samples),
                          median_sql_execute_ms=round(median(row[2] for row in samples), 2),
                          median_json_ms=round(median(row[3] for row in samples), 2),
                          response_bytes=samples[0][4], matches=samples[0][6],
                          median_thread_cpu_ms=round(median(row[5] for row in samples), 2),
                          median_offer_orm_count=median(row[7] for row in samples),
                          peak_traced_python_bytes=peak,
                          plan=plans[0])), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', nargs='+', type=int, default=[1000, 10000, 50000, 100000])
    parser.add_argument('--repeats', type=int, default=10)
    parser.add_argument('--clients', type=int, default=1)
    parser.add_argument('--compare', action='store_true')
    parser.add_argument('--projection', action='store_true', help='Build the projection and measure only the indexed path')
    parser.add_argument('--mixed', action='store_true')
    parser.add_argument('--memory', action='store_true', help='Separate allocation sample, outside latency timings')
    parser.add_argument('--linked', nargs='+', type=int, choices=range(101), default=[0], metavar='PERCENT')
    parser.add_argument('--query', help='Measure only an existing scenario with this exact query')
    args = parser.parse_args()
    for ratio in args.linked:
        for size in args.sizes:
            run(size, args.repeats, args.clients, args.compare, args.mixed, args.memory, ratio, args.query, projection=args.projection)
