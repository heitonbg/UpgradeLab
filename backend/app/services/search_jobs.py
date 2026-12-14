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
from sqlalchemy import and_, delete, event, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine
from app.db.base import SessionLocal
from app.db.models import SearchJob
from app.core.config import settings
from app.core.stores import PUBLIC_CATALOG_SOURCES
from app.services.search_budget import SearchStopped, _checkpoint, checkpoint

logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='component-search')
submission_lock = Lock()
compute_slot = Lock()
progress_callback = ContextVar('search_progress', default=None)
timing_logger = logging.getLogger('uvicorn.error')
sql_counter = ContextVar('search_sql_counter', default=None)


@event.listens_for(Engine, 'before_cursor_execute')
def _count_search_sql(*_):
    counter = sql_counter.get()
    if counter is not None:
        counter[0] += 1


def _event(stage, job_id, **metrics):
    timing_logger.info('search_job %s', json.dumps(
        {'stage': stage, 'job_id': job_id, 'trace_id': job_id, **metrics}, ensure_ascii=False))


def cancelled_waiting():
    return and_(SearchJob.status == 'cancelled', SearchJob.finished_at.is_(None))


def report_progress(message):
    checkpoint()
    callback = progress_callback.get()
    if callback:
        callback(message[:300])


def local_search_request(request):
    """Keep automatic calculation on the available local inventory."""
    sources = [source for source in (request.price_sources or PUBLIC_CATALOG_SOURCES)
               if source in PUBLIC_CATALOG_SOURCES]
    if not sources:
        raise HTTPException(422, 'Выберите доступный локальный каталог цен.')
    updates = {'price_sources': sources, 'catalog_only': True}
    for flag in ('allow_store_fallback', 'refresh_avito_prices'):
        if hasattr(request, flag):
            updates[flag] = False
    return request.model_copy(update=updates)


def _milliseconds(start, end):
    return round(max(0, (end - start).total_seconds() * 1000)) if start and end else None


def public_job(job,db=None):
    tick = time.perf_counter()
    started = getattr(job, 'started_at', None)
    finished = getattr(job, 'finished_at', None)
    timings = {'queue_wait_ms': _milliseconds(job.created_at, started),
               'compute_ms': _milliseconds(started, finished),
               'total_ms': _milliseconds(job.created_at, finished)}
    result = json.loads(job.result) if job.result is not None else None
    if db is not None and result:
        from app.services.result_access import current_result_many
        if not current_result_many(db, result, assembly=job.kind == 'assemble'):
            _event('read_rejected', job.id, read_ms=round((time.perf_counter() - tick) * 1000))
            return {'id':job.id,'kind':job.kind,'status':'failed','progress':'Предложения изменились',
                'created_at':job.created_at.isoformat()+'Z','updated_at':job.updated_at.isoformat()+'Z',
                'timings':timings,'result':None,'error':'Предложения или сведения о совместимости изменились. Повторите поиск.'}
    if db is not None and result:
        _event('read_result', job.id, read_ms=round((time.perf_counter() - tick) * 1000))
    return {'id': job.id, 'kind': job.kind, 'status': job.status, 'progress': job.progress,
            'created_at': job.created_at.isoformat()+'Z', 'updated_at': job.updated_at.isoformat()+'Z',
            'timings': timings, 'result': result, 'error': job.error}


def run_job(job_id):
    started_tick = time.perf_counter()
    started = datetime.utcnow()
    with SessionLocal() as db:
        claimed = db.execute(update(SearchJob).where(SearchJob.id == job_id, SearchJob.status == 'queued').values(
            status='running', progress='Проверяем конфигурацию и доступные цены', updated_at=started, started_at=started))
        db.commit()
        if claimed.rowcount != 1:
            db.execute(update(SearchJob).where(SearchJob.id == job_id, cancelled_waiting()).values(finished_at=started))
            db.commit()
            return
        job = db.get(SearchJob, job_id)
        kind, raw_payload = job.kind, job.payload
        queue_ms = _milliseconds(job.created_at, started)
    _event('claimed', job_id, kind=kind, queue_ms=queue_ms,
           claim_ms=round((time.perf_counter() - started_tick) * 1000))
    deadline = started_tick + settings.search_execution_seconds
    next_status_check = started_tick

    def check(now):
        nonlocal next_status_check
        if now >= deadline:
            raise SearchStopped('Поиск достиг лимита времени. Уточните параметры и повторите подбор.')
        if now >= next_status_check:
            next_status_check = now + .5
            with SessionLocal() as db:
                status = db.scalar(select(SearchJob.status).where(SearchJob.id == job_id))
            if status != 'running':
                raise SearchStopped('Поиск отменён.')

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
        _event('progress', job_id, elapsed_ms=round((now - started_tick) * 1000), progress=message)
    token = progress_callback.set(progress)
    budget_token = _checkpoint.set(check)
    stage_metrics = {}
    try:
        if queue_ms >= settings.search_queue_seconds * 1000:
            raise SearchStopped('Истёк срок ожидания в очереди. Повторите поиск.')
        payload = json.loads(raw_payload)
        checkpoint()
        if kind != 'calculate_work' and payload.get('workload', 'gaming') == 'gaming' and payload.get('game'):
            from app.services.steam_storage import wait_for_search_requirements
            from sqlalchemy.exc import SQLAlchemyError
            try:
                wait_for_search_requirements(SessionLocal, payload['game'], report_progress, assembly=kind == 'assemble')
            except SQLAlchemyError:
                logger.warning('Steam requirements unavailable for search job %s; using existing evidence', job_id)
        requirements_tick = time.perf_counter()
        _event('requirements_done', job_id, requirements_ms=round((requirements_tick - started_tick) * 1000))
        report_progress('Проверяем конфигурацию и доступные цены')
        while not compute_slot.acquire(timeout=.25):
            checkpoint()
        try:
            checkpoint()
            with SessionLocal() as db:
                solver_tick = time.perf_counter()
                _event('compute_started', job_id, slot_ms=round((solver_tick - requirements_tick) * 1000))
                sql_count = [0]
                sql_token = sql_counter.set(sql_count)
                try:
                    if kind == 'assemble':
                        from app.services.builds import BuildRequest, assemble
                        result = assemble(local_search_request(BuildRequest.model_validate(payload)), db)
                    elif kind == 'calculate_work':
                        from app.api.calculate import WorkUpgradeRequest, _calculate_work_upgrade
                        result = _calculate_work_upgrade(local_search_request(WorkUpgradeRequest.model_validate(payload)), db)
                    else:
                        from app.api.calculate import post_calculate
                        from app.schemas.calculate import CalculateRequest
                        result = post_calculate(local_search_request(CalculateRequest.model_validate(payload)), db)
                finally:
                    sql_counter.reset(sql_token)
            checkpoint()
            serialize_tick = time.perf_counter()
            encoded = json.dumps(jsonable_encoder(result), ensure_ascii=False)
            stage_metrics = {
                'requirements_ms': round((requirements_tick - started_tick) * 1000),
                'slot_ms': round((solver_tick - requirements_tick) * 1000),
                'compute_ms': round((serialize_tick - solver_tick) * 1000),
                'serialize_ms': round((time.perf_counter() - serialize_tick) * 1000),
                'sql_count': sql_count[0],
            }
            if kind == 'assemble' and isinstance(result, dict):
                diagnostics = result.get('solver_diagnostics') or {}
                profiles = diagnostics.get('profiles', [diagnostics])
                fields = ('pairs_examined', 'cpu_candidates', 'gpu_candidates', 'time_limit_reached', 'excluded_pairs')
                stage_metrics['profiles'] = [{k: row[k] for k in fields if k in row} for row in profiles]
        finally:
            compute_slot.release()
            _event('compute_released', job_id, execution_ms=round((time.perf_counter() - started_tick) * 1000))
        checkpoint()
        status = _finish_job(job_id, 'completed', 'Результат готов', result=encoded)
    except Exception as error:
        if isinstance(error, SearchStopped):
            message = str(error)
        elif isinstance(error, HTTPException):
            message = str(error.detail)
        else:
            logger.error('Search job %s failed (%s)', job_id, type(error).__name__)
            message = 'Поиск не завершился из-за ошибки сервера. Повторите подбор.'
        status = _finish_job(job_id, 'failed', 'Поиск завершился с ошибкой', error=message[:1000])
    finally:
        progress_callback.reset(token)
        _checkpoint.reset(budget_token)
    status, persist_ms = status
    elapsed = round((time.perf_counter() - started_tick) * 1000)
    _event('terminal', job_id, kind=kind, status=status, queue_ms=queue_ms, persist_ms=persist_ms,
           total_ms=queue_ms + elapsed, **stage_metrics)


def _finish_job(job_id, status, progress, **values):
    tick = time.perf_counter()
    now = datetime.utcnow()
    with SessionLocal() as db:
        changed = db.execute(update(SearchJob).where(SearchJob.id == job_id, SearchJob.status == 'running')
                             .values(status=status, progress=progress, updated_at=now, finished_at=now, **values))
        if changed.rowcount != 1:
            db.execute(update(SearchJob).where(SearchJob.id == job_id, cancelled_waiting()).values(finished_at=now))
            status = db.scalar(select(SearchJob.status).where(SearchJob.id == job_id))
        db.commit()
    return status, round((time.perf_counter() - tick) * 1000)


def _submit_job(job_id):
    try:
        executor.submit(run_job, job_id)
    except RuntimeError:
        logger.exception('Could not enqueue search job %s', job_id)
        with SessionLocal() as db:
            now = datetime.utcnow()
            db.execute(update(SearchJob).where(SearchJob.id == job_id, SearchJob.status == 'queued')
                       .values(status='failed', progress='Очередь поиска недоступна', finished_at=now,
                               updated_at=now, error='Очередь поиска недоступна. Повторите позже.'))
            db.commit()
        _event('terminal', job_id, status='failed', reason='submission_failed')
        return False
    _event('enqueued', job_id)
    return True


def prune_jobs(db):
    terminal = or_(SearchJob.status.in_(['completed', 'failed']),
                   and_(SearchJob.status == 'cancelled', SearchJob.finished_at.is_not(None)))
    db.execute(delete(SearchJob).where(terminal, SearchJob.updated_at < datetime.utcnow() - timedelta(days=1)))
    overflow = select(SearchJob.id).where(terminal).order_by(SearchJob.updated_at.desc(), SearchJob.id).offset(255)
    db.execute(delete(SearchJob).where(SearchJob.id.in_(overflow)))


def create_job(db, kind, payload, client_request_id, *, owner_key=None):
    from app.services.result_access import listing_revision
    with submission_lock:
        revision = listing_revision(db)
        canonical = json.dumps([kind, client_request_id, payload, revision, owner_key],
                               sort_keys=True, ensure_ascii=False)
        request_key = hashlib.sha256(canonical.encode()).hexdigest()
        previous = db.scalar(select(SearchJob).where(SearchJob.request_key == request_key))
        if previous and (previous.status in ('queued', 'running') or previous.updated_at >= datetime.utcnow() - timedelta(days=1)):
            _event('deduplicated', previous.id, kind=kind)
            return public_job(previous,db)
        equivalence_key = None
        if owner_key is not None:
            equivalent = json.dumps([kind, payload, revision, owner_key], sort_keys=True, ensure_ascii=False)
            equivalence_key = hashlib.sha256(equivalent.encode()).hexdigest()
            active_match = db.scalar(select(SearchJob).where(
                SearchJob.equivalence_key == equivalence_key, SearchJob.status.in_(['queued', 'running'])
            ).order_by(SearchJob.created_at, SearchJob.id).limit(1))
            if active_match is not None:
                _event('deduplicated', active_match.id, kind=kind)
                return public_job(active_match, db)
        # A cancelled job still occupies one executor entry until the worker
        # drains it. Counting that entry bounds submit/cancel loops.
        active = list(db.scalars(select(SearchJob.owner_key).where(
            or_(SearchJob.status.in_(['queued', 'running']), cancelled_waiting()))))
        if len(active) >= 4 or owner_key is not None and active.count(owner_key) >= 2:
            raise HTTPException(429, 'Слишком много одновременных поисков. Дождитесь окончания расчёта.',
                                headers={'Retry-After': '10'})
        prune_jobs(db)
        job = SearchJob(id=secrets.token_hex(24), request_key=request_key, owner_key=owner_key,
            equivalence_key=equivalence_key, kind=kind,
            payload=json.dumps(payload, ensure_ascii=False), status='queued', progress='Поиск в очереди',
            created_at=datetime.utcnow(), updated_at=datetime.utcnow())
        db.add(job)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return public_job(db.scalar(select(SearchJob).where(SearchJob.request_key == request_key)),db)
        response = public_job(job,db)
        _event('accepted', job.id, kind=kind, active=len(active) + 1)
        if not _submit_job(job.id):
            db.refresh(job)
            return public_job(job, db)
        return response


def recover_jobs():
    """Keep completed results; report an interrupted process instead of hanging forever."""
    with SessionLocal() as db:
        db.execute(update(SearchJob).where(cancelled_waiting()).values(finished_at=datetime.utcnow()))
        db.execute(update(SearchJob).where(SearchJob.status == 'running').values(status='failed',
            error='Backend перезапустился во время поиска. Полученные цены сохранены; повторите подбор.',
            progress='Поиск прерван перезапуском сервера', updated_at=datetime.utcnow(), finished_at=datetime.utcnow()))
        prune_jobs(db)
        now = datetime.utcnow()
        db.execute(update(SearchJob).where(SearchJob.status == 'queued',
            SearchJob.created_at <= now - timedelta(seconds=settings.search_queue_seconds)).values(
                status='failed', progress='Истёк срок ожидания в очереди', updated_at=now, finished_at=now,
                error='Истёк срок ожидания в очереди. Повторите поиск.'))
        pending = list(db.scalars(select(SearchJob.id).where(SearchJob.status == 'queued')
                                  .order_by(SearchJob.created_at, SearchJob.id).limit(4)))
        db.execute(update(SearchJob).where(SearchJob.status == 'queued', SearchJob.id.not_in(pending))
                   .values(status='failed', progress='Очередь переполнена при запуске', updated_at=now,
                           finished_at=now, error='Очередь переполнена. Повторите поиск.'))
        db.commit()
    for job_id in pending:
        _submit_job(job_id)
