"""A single bounded search worker, durable results, and short HTTP polling.

No Redis, external worker, paid API, or long-lived HTTP connection is required.
Job IDs are random access capabilities; do not list them through the public API.
"""
import hashlib
import json
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime, timedelta
from threading import Lock
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select, delete, update
from sqlalchemy.exc import IntegrityError
from app.db.base import SessionLocal
from app.db.models import SearchJob

logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='component-search')
submission_lock = Lock()
compute_slot = Lock()
progress_callback = ContextVar('search_progress', default=None)


def report_progress(message):
    callback = progress_callback.get()
    if callback:
        callback(message[:300])


def _milliseconds(start, end):
    return round(max(0, (end - start).total_seconds() * 1000)) if start and end else None


def public_job(job,db=None):
    started = getattr(job, 'started_at', None)
    finished = getattr(job, 'finished_at', None)
    timings = {'queue_wait_ms': _milliseconds(job.created_at, started),
               'compute_ms': _milliseconds(started, finished)}
    if db is not None and job.result:
        from app.services.result_access import current_result_many
        if not current_result_many(db,json.loads(job.result)):
            return {'id':job.id,'kind':job.kind,'status':'failed','progress':'Предложения изменились',
                'created_at':job.created_at.isoformat()+'Z','updated_at':job.updated_at.isoformat()+'Z',
                'timings':timings,'result':None,'error':'Объявления или права доступа изменились. Повторите поиск.'}
    return {'id': job.id, 'kind': job.kind, 'status': job.status, 'progress': job.progress,
            'created_at': job.created_at.isoformat()+'Z', 'updated_at': job.updated_at.isoformat()+'Z',
            'timings': timings, 'result': json.loads(job.result) if job.result is not None else None, 'error': job.error}


def run_job(job_id):
    started = datetime.utcnow()
    with SessionLocal() as db:
        claimed = db.execute(update(SearchJob).where(SearchJob.id == job_id, SearchJob.status == 'queued').values(
            status='running', progress='Проверяем конфигурацию и доступные цены', updated_at=started, started_at=started))
        db.commit()
        if claimed.rowcount != 1:
            return
        job = db.get(SearchJob, job_id)
        kind, payload = job.kind, json.loads(job.payload)
    last_progress = [0.0, None]
    def progress(message):
        now = time.monotonic()
        if message == last_progress[1] or now-last_progress[0] < 2:
            return
        with SessionLocal() as db:
            db.execute(update(SearchJob).where(SearchJob.id == job_id, SearchJob.status == 'running').values(
                progress=message, updated_at=datetime.utcnow()))
            db.commit()
        last_progress[:] = [now, message]
    from time import perf_counter
    started_tick = perf_counter()
    token = progress_callback.set(progress)
    try:
        if payload.get('workload', 'gaming') == 'gaming' and payload.get('game'):
            from app.services.steam_storage import wait_for_search_requirements
            from sqlalchemy.exc import SQLAlchemyError
            try:
                wait_for_search_requirements(SessionLocal, payload['game'], report_progress)
            except SQLAlchemyError:
                logger.warning('Steam requirements unavailable for search job %s; using existing evidence', job_id)
        requirements_tick = perf_counter()
        report_progress('Проверяем конфигурацию и доступные цены')
        with compute_slot, SessionLocal() as db:
            solver_tick = perf_counter()
            if kind == 'assemble':
                from app.services.builds import BuildRequest, assemble
                result = assemble(BuildRequest.model_validate(payload), db)
            else:
                from app.api.calculate import post_calculate
                from app.schemas.calculate import CalculateRequest
                result = post_calculate(CalculateRequest.model_validate(payload), db)
            serialize_tick = perf_counter()
            encoded = json.dumps(jsonable_encoder(result), ensure_ascii=False)
        logging.getLogger('uvicorn.error').info(
            'search_timing kind=%s requirements_ms=%d slot_ms=%d solver_ms=%d serialize_ms=%d',
            kind, (requirements_tick - started_tick) * 1000, (solver_tick - requirements_tick) * 1000,
            (serialize_tick - solver_tick) * 1000, (perf_counter() - serialize_tick) * 1000,
        )
        with SessionLocal() as db:
            db.execute(update(SearchJob).where(SearchJob.id == job_id).values(status='completed', result=encoded,
                progress='Результат готов', updated_at=datetime.utcnow(), finished_at=datetime.utcnow()))
            db.commit()
    except Exception as error:
        message = str(error.detail) if isinstance(error, HTTPException) else (
            'Поиск не завершился из-за ошибки сервера. Найденные цены сохранены; повторите подбор.')
        logger.exception('Search job %s failed', job_id)
        with SessionLocal() as db:
            db.execute(update(SearchJob).where(SearchJob.id == job_id).values(status='failed', error=message[:1000],
                progress='Поиск завершился с ошибкой', updated_at=datetime.utcnow(), finished_at=datetime.utcnow()))
            db.commit()
    finally:
        progress_callback.reset(token)


def create_job(db, kind, payload, client_request_id, *, owner_key=None):
    from app.services.result_access import listing_revision
    with submission_lock:
        canonical = json.dumps([kind, client_request_id, payload, listing_revision(db), owner_key],
                               sort_keys=True, ensure_ascii=False)
        request_key = hashlib.sha256(canonical.encode()).hexdigest()
        previous = db.scalar(select(SearchJob).where(SearchJob.request_key == request_key))
        if previous:
            return public_job(previous,db)
        active = list(db.scalars(select(SearchJob.owner_key).where(SearchJob.status.in_(['queued', 'running']))))
        if len(active) >= 4 or owner_key is not None and active.count(owner_key) >= 2:
            raise HTTPException(429, 'Слишком много одновременных поисков. Дождитесь окончания расчёта.',
                                headers={'Retry-After': '10'})
        db.execute(delete(SearchJob).where(SearchJob.updated_at < datetime.utcnow()-timedelta(days=1),
                                          SearchJob.status.in_(['completed', 'failed', 'cancelled'])))
        job = SearchJob(id=secrets.token_hex(24), request_key=request_key, owner_key=owner_key, kind=kind,
            payload=json.dumps(payload, ensure_ascii=False), status='queued', progress='Поиск в очереди',
            created_at=datetime.utcnow(), updated_at=datetime.utcnow())
        db.add(job)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return public_job(db.scalar(select(SearchJob).where(SearchJob.request_key == request_key)),db)
        response = public_job(job,db)
        executor.submit(run_job, job.id)
        return response


def recover_jobs():
    """Keep completed results; report an interrupted process instead of hanging forever."""
    with SessionLocal() as db:
        db.execute(update(SearchJob).where(SearchJob.status == 'running').values(status='failed',
            error='Backend перезапустился во время поиска. Полученные цены сохранены; повторите подбор.',
            progress='Поиск прерван перезапуском сервера', updated_at=datetime.utcnow()))
        pending = list(db.scalars(select(SearchJob.id).where(SearchJob.status == 'queued').order_by(SearchJob.created_at, SearchJob.id).limit(4)))
        db.commit()
    for job_id in pending:
        executor.submit(run_job, job_id)
