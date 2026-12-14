"""Replay automatic selection on a private copy and deterministic archive derivatives."""
import argparse
import cProfile
import json
import os
import random
import shutil
import sys
import time
from collections import defaultdict
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend((str(ROOT / 'backend'), str(ROOT / 'backend/tests')))
os.environ.update(DATABASE_URL='sqlite://', OFFERS_LIVE_SEARCH='false',
                  STEAM_WORKER_ENABLED='false', STEAM_REQUIREMENTS_ENABLED='false')
from pydantic_settings import BaseSettings

_settings_init = BaseSettings.__init__
BaseSettings.__init__ = lambda self, **kw: _settings_init(self, **({'_env_file': None} | kw))

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from app.core.config import settings
from app.db.models import CatalogAccess, CatalogProduct, StoreOffer
from app.services.catalog_access import closed_catalog_analysis, fixture_catalog
from test_assembly_quality import scenario

STAMP = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
SOURCES = ['regard', 'e2e4', 'kns']
SERVICES = 'app.services.'


def expand(engine, count, skew):
    with Session(engine) as db:
        rows = list(db.execute(select(StoreOffer, CatalogProduct.payload).join(
            CatalogProduct, CatalogProduct.offer_id == StoreOffer.id).order_by(StoreOffer.id)))
        if count < len(rows):
            raise ValueError('Requested size is smaller than the archive')
        rights = json.loads(db.get(CatalogAccess, 'regard').rights)
        for source in SOURCES[1:]:
            db.merge(CatalogAccess(source=source, fixture=1, public_enabled=0,
                                   rights=json.dumps(rights | {'source': source, 'public_display': False})))
        rng = random.Random(20261207)
        popular = [item for item in rows if item[0].category == 'GPU' and item[0].hardware_id]
        model = popular[0][0].hardware_id
        popular = [item for item in popular if item[0].hardware_id == model]
        start = max(row.id for row, _ in rows)
        for index in range(count - len(rows)):
            row, metadata = rng.choice(popular if skew and index % 4 != 0 else rows)
            source = SOURCES[1 + index % 2]
            available = index % 13 != 0
            payload = json.loads(metadata)
            payload.update(preliminary_eligible=bool(payload.get('analysis_eligible')),
                           availability='unknown' if available else 'out_of_stock')
            offer_id = start + index + 1
            db.add(StoreOffer(id=offer_id, source=source, url=f'https://fixture.invalid/{offer_id}',
                              name=row.name, category=row.category, hardware_id=row.hardware_id,
                              price_rub=round(row.price_rub * (1 + rng.uniform(.02, .30))),
                              condition='used' if index % 11 == 0 else row.condition, origin=row.origin,
                              observed_at=row.observed_at, attributes=row.attributes))
            db.add(CatalogProduct(key=f'profile-{offer_id}', source=source,
                                  external_key=str(offer_id), offer_id=offer_id,
                                  payload=json.dumps(payload, ensure_ascii=False)))
        db.commit()
        return model if skew else None


def signature(result):
    def card(build):
        return {key: build.get(key) for key in ('status', 'reason_code', 'build_role', 'total_price',
                                                'fps', 'target_reached_by_model', 'budget_shortfall',
                                                'remaining_budget', 'actual_config', 'work_assessment')} | {
            'parts': [(p.get('type'), p.get('offer_id'), p.get('name'), p.get('price')) for p in build['parts']],
            'storage': next((p.get('quality') for p in build['parts'] if p.get('type') == 'storage'), None),
            'reason': (build.get('recommendation_details') or {}).get('short_reason')}
    return [card(build) for build in [result, *result.get('alternatives', ()),
                                     *result.get('stretch_alternatives', ())]]


def metrics(stack, entries, sql, detailed=False):
    import importlib
    names = {
        'offers.available_offers': ('offers', 'assembly_search', 'assembly_draft', 'adaptive_builds', 'automatic_builds', 'builds'),
        'offers._load_available_offers': ('offers',),
        'offer_safety.safe_offers': ('offer_safety',),
        'catalog_access.filter_catalog': ('catalog_access',),
        'assembly_search.inventory': ('assembly_search',),
        'assembly_draft.draft_build': ('assembly_draft', 'assembly_search'),
        'adaptive_builds.solve_profiles': ('adaptive_builds', 'assembly_draft', 'assembly_search'),
        'automatic_builds.assemble_auto': ('automatic_builds', 'adaptive_builds'),
        'automatic_builds.forecast_candidates': ('automatic_builds',),
        'automatic_builds.ordered_hardware_pairs': ('automatic_builds',),
        'automatic_builds.memory_shortlist': ('automatic_builds',),
        'automatic_builds.storage_shortlist': ('automatic_builds',),
        'automatic_builds.price_map': ('automatic_builds',),
        'adaptive_fps.predict_adaptive_fps': ('adaptive_fps',),
        'automatic_builds.estimate_fps': ('automatic_builds',),
        'automatic_builds.physical_fit': ('automatic_builds',),
        'automatic_builds.memory_configuration': ('automatic_builds',),
        'automatic_builds.storage_status': ('technical_evidence',),
        'automatic_builds.psu_status': ('technical_evidence',),
        'component_quality.quality_check': ('component_quality', 'automatic_builds', 'assembly_search', 'assembly_draft'),
        'assembly_value.work_fit': ('assembly_value', 'automatic_builds'),
        'assembly_value.value_choices': ('assembly_value', 'automatic_builds'),
    }

    def wrapper(key, function):
        def timed(*args, **kwargs):
            started = time.perf_counter()
            sql_start = sql['statements']
            metric = entries[key]
            metric['calls'] += 1
            if key.endswith(('draft_build', 'solve_profiles', 'assemble_auto')):
                metric['budgets'].append(args[0].budget)
            try:
                result = function(*args, **kwargs)
                if isinstance(result, list):
                    metric['rows'] += len(result)
                return result
            finally:
                metric['ms'] += (time.perf_counter() - started) * 1000
                metric['sql'] += sql['statements'] - sql_start
                if detailed and key in {'offers.available_offers', 'assembly_draft.draft_build',
                                        'automatic_builds.assemble_auto'}:
                    metric['process_peak_rss_mib'] = peak_rss()
        return timed

    for key, modules in names.items():
        name = key.split('.')[-1]
        for module_name in modules:
            module = importlib.import_module(SERVICES + module_name)
            if hasattr(module, name):
                stack.enter_context(patch.object(module, name, wrapper(key, getattr(module, name))))


def run(args):
    archive = Path(args.archive).resolve()
    with Path(args.out).open('w', encoding='utf-8') as output, TemporaryDirectory(dir=ROOT / '.artifacts') as directory:
        for count in args.sizes:
            copy = Path(directory) / f'{count}.analysis.db'
            shutil.copyfile(archive, copy)
            engine = create_engine('sqlite:///' + copy.as_posix())
            try:
                skew_model = expand(engine, count, args.skew)
                sql = defaultdict(int)

                @event.listens_for(engine, 'before_cursor_execute')
                def count_sql(conn, cursor, statement, params, context, many):
                    sql['statements'] += 1
                    if 'FROM store_offers' in statement:
                        sql['offers'] += 1
                    context.profile_started = time.perf_counter()

                @event.listens_for(engine, 'after_cursor_execute')
                def time_sql(conn, cursor, statement, params, context, many):
                    sql['execute_ms'] += (time.perf_counter() - context.profile_started) * 1000

                for repeat in range(args.repeats):
                    if args.cold:
                        engine.dispose()
                    for number in args.scenarios:
                        entries = defaultdict(lambda: {'ms': 0.0, 'calls': 0, 'rows': 0, 'sql': 0, 'budgets': []})
                        sql.clear()
                        with ExitStack() as stack, Session(engine) as db:
                            stack.enter_context(closed_catalog_analysis(engine))
                            stack.enter_context(fixture_catalog())
                            stack.enter_context(patch('app.core.price_time.utc_now', return_value=args.stamp))
                            stack.enter_context(patch('socket.socket', side_effect=AssertionError('Offline replay')))
                            if args.verify_frontier:
                                stack.enter_context(patch.object(settings, 'builder_seconds_per_profile', 60))
                            metrics(stack, entries, sql, detailed=args.profile)
                            profile = cProfile.Profile() if args.profile else None
                            started = time.perf_counter()
                            cpu_started = time.process_time()
                            if profile:
                                profile.enable()
                            result = scenario(db, number, price_sources=SOURCES, include_stretch=True, pricing_mode='offers')
                            elapsed = time.perf_counter() - started
                            cpu_elapsed = time.process_time() - cpu_started
                            if profile:
                                profile.disable()
                                profile.dump_stats(str(Path(args.out).with_suffix(f'.{count}.{number}.pstats')))
                            started = time.perf_counter()
                            from fastapi.encoders import jsonable_encoder
                            encoded = json.dumps(jsonable_encoder(result), ensure_ascii=False)
                            serialization = time.perf_counter() - started
                        row = dict(size=count, scenario=number, repeat=repeat, cold=args.cold, skew_model=skew_model,
                                   seconds=elapsed, cpu_seconds=cpu_elapsed, serialization_ms=serialization * 1000,
                                   json_bytes=len(encoded.encode()), sql=dict(sql), stages=entries,
                                   rss_peak_mib=peak_rss(), result=signature(result),
                                   diagnostics=result.get('solver_diagnostics'),
                                   verify_frontier=args.verify_frontier)
                        output.write(json.dumps(row, ensure_ascii=False, default=str) + '\n')
                        output.flush()
                        print(count, number, repeat, round(elapsed, 2), sql['statements'], flush=True)
            finally:
                engine.dispose()


def peak_rss():
    if os.name == 'nt':
        import ctypes
        import ctypes.wintypes as win

        class Counters(ctypes.Structure):
            _fields_ = [('size', win.DWORD), ('faults', win.DWORD)] + [
                (name, ctypes.c_size_t) for name in
                ('peak', 'current', 'pool_peak', 'pool', 'nonpaged_peak', 'nonpaged', 'pagefile', 'peak_pagefile')]

        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = win.HANDLE
        psapi = ctypes.WinDLL('psapi')
        psapi.GetProcessMemoryInfo.argtypes = (win.HANDLE, ctypes.POINTER(Counters), win.DWORD)
        counters = Counters()
        counters.size = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
            return round(counters.peak / 2**20, 2)
    else:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (2**20 if sys.platform == 'darwin' else 1024), 2)
    return None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', default=ROOT / '.artifacts/regard-real-iteration12-final/regard.analysis.db')
    parser.add_argument('--out', required=True)
    parser.add_argument('--sizes', nargs='+', type=int, default=[2500])
    parser.add_argument('--scenarios', nargs='+', type=int, default=list(range(1, 11)))
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--profile', action='store_true')
    parser.add_argument('--skew', action='store_true')
    parser.add_argument('--cold', action='store_true', help='Reopen SQLite before each round')
    parser.add_argument('--stamp', type=datetime.fromisoformat, default=STAMP,
                        help='Frozen as-of time for catalogue freshness (ISO-8601 with offset)')
    parser.add_argument('--verify-frontier', action='store_true',
                        help='Use a longer diagnostic limit in this local replay only')
    run(parser.parse_args())
