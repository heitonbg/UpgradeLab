"""Exercise the actual bounded SQLite queue without external services."""
import argparse
import json
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
from fastapi import HTTPException

from profile_assembly import ROOT, SOURCES, STAMP, create_engine, Session, expand, peak_rss
from test_assembly_quality import SCENARIOS
from app.db.models import SearchJob
from app.db.migrations import migrate_search_jobs
from app.services import search_jobs
from app.services.catalog_access import closed_catalog_analysis, fixture_catalog


def main(args):
    with TemporaryDirectory(dir=ROOT / '.artifacts') as directory:
        dbpath = Path(directory) / 'queue.analysis.db'
        shutil.copyfile(args.archive, dbpath)
        engine = create_engine('sqlite:///' + dbpath.as_posix())
        SearchJob.__table__.create(engine, checkfirst=True)
        migrate_search_jobs(engine)
        expand(engine, args.size, False)
        original_job = search_jobs.run_job

        def guarded_job(job_id):
            with closed_catalog_analysis(engine), fixture_catalog():
                return original_job(job_id)

        budget, game, mode, target, purpose, task = SCENARIOS[args.scenario - 1]
        payload = dict(scenario='build', auto_parts=True, budget=budget, target_fps=target, game=game,
                       mode=mode, socket='AUTO', ram_type='AUTO', ram_capacity_gb=16, price_sources=SOURCES,
                       selection_policy='target_fps', catalog_only=True, allow_store_fallback=False,
                       purpose=purpose, task_description=task, include_games=args.scenario == 6,
                       include_stretch=True, pricing_mode='offers')
        try:
            with (
                patch.object(search_jobs, 'SessionLocal', lambda: Session(engine)),
                patch.object(search_jobs, 'run_job', guarded_job),
                patch('app.core.price_time.utc_now', return_value=STAMP),
                patch('socket.socket', side_effect=AssertionError('Offline replay')),
                Path(args.out).open('w', encoding='utf-8') as output,
            ):
                for clients in args.clients:
                    for wave in range(args.repeats):
                        jobs = {}
                        submitted = time.perf_counter()
                        for _ in range(clients):
                            with Session(engine) as db:
                                request_id = uuid4().hex
                                before = time.perf_counter()
                                try:
                                    job = search_jobs.create_job(db, 'assemble', payload, request_id, owner_key=request_id)
                                except HTTPException as error:
                                    if error.status_code != 429:
                                        raise
                                    output.write(json.dumps(dict(clients=clients, wave=wave, status='rejected',
                                        post_ms=(time.perf_counter() - before) * 1000)) + '\n')
                                    continue
                                jobs[job['id']] = (before, time.perf_counter() - before, 0)
                        stop = time.monotonic() + 600
                        while jobs and time.monotonic() < stop:
                            for identifier, (before, post, polls) in list(jobs.items()):
                                with Session(engine) as db:
                                    job = db.get(SearchJob, identifier)
                                    if job.status in ('queued', 'running'):
                                        jobs[identifier] = (before, post, polls + 1)
                                        continue
                                    started = time.perf_counter()
                                    with closed_catalog_analysis(engine), fixture_catalog():
                                        public = search_jobs.public_job(job, db)
                                    read_ms = (time.perf_counter() - started) * 1000
                                row = dict(clients=clients, wave=wave, post_ms=post * 1000,
                                           polls=polls, read_ms=read_ms, elapsed_ms=(time.perf_counter()-before)*1000,
                                           rss_peak_mib=peak_rss(), status=public['status'], **public['timings'])
                                output.write(json.dumps(row) + '\n')
                                output.flush()
                                jobs.pop(identifier)
                            if jobs:
                                time.sleep(1)
                        assert not jobs, 'Queue did not drain'
                        print(clients, wave, round(time.perf_counter() - submitted, 2), flush=True)
        finally:
            search_jobs.executor.shutdown()
            engine.dispose()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', default=ROOT / '.artifacts/regard-real-iteration12-final/regard.analysis.db')
    parser.add_argument('--size', default=10000, type=int)
    parser.add_argument('--scenario', default=4, type=int)
    parser.add_argument('--clients', nargs='+', type=int, default=[1, 2, 4])
    parser.add_argument('--repeats', default=2, type=int)
    parser.add_argument('--out', required=True)
    main(parser.parse_args())
