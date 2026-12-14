"""Authenticated, operator-authorized price-sheet imports into the live catalog."""
import json
import logging
import os
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.account import AuthUser
from app.api.deps import DBSession
from app.core.price_time import db_now
from app.core.stores import PARTNER_CATALOG_SOURCES
from app.db.base import engine
from app.db.models import CatalogImport, CatalogSyncRun, CatalogUploadJob
from app.schemas.catalog import CatalogRights
from app.services.catalog_files import CatalogError, MAX_BYTES, MAX_PARTNER_BYTES, NATIVE_PARTNER_ADAPTERS, unpack_single_sheet
from app.services.catalog_import import load_schema, read_local

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix='/api/admin/catalog-import', tags=['catalog-import-admin'])
SOURCES = ('regard', *PARTNER_CATALOG_SOURCES)


def _admin(user):
    from app.core.config import settings
    if user.id not in settings.catalog_admin_ids:
        raise HTTPException(403, 'Нет доступа к управлению прайсами')


def _paths(source):
    if source not in SOURCES:
        raise HTTPException(404, 'Неизвестный источник прайса')
    db_path = engine.url.database
    if engine.url.get_backend_name() != 'sqlite' or not db_path or db_path == ':memory:':
        raise HTTPException(503, 'Импорт доступен только при постоянной SQLite базе')
    root = Path(db_path).resolve().parent
    if source == 'regard':
        return root, root / 'regard-schema.json', root / 'regard-rights.json', root / 'price.xlsx'
    folder = root / 'catalog-import' / source
    schema_path = folder / 'schema.json'
    try:
        schema = load_schema(schema_path)
    except Exception:
        suffix = 'xls' if source == 'kns' else 'xlsx' if source == 'e2e4' else 'xlsx'
        return root, schema_path, folder / 'rights.json', folder / f'price.{suffix}'
    return root, schema_path, folder / 'rights.json', folder / f'price.{schema.format}'


def _upload_formats(source, schema):
    if schema.input_adapter == 'e2e4-native-v1':
        return ['xlsx', 'zip']
    if schema.input_adapter == 'kns-native-v1':
        return ['xls', 'zip']
    return ['xlsx'] if source == 'regard' else [schema.format]


def _check_operator_pack(source, schema_path, rights_path):
    try:
        schema = load_schema(schema_path)
        rights = CatalogRights.model_validate_json(read_local(rights_path, 65536))
    except Exception as error:
        code = str(error) if isinstance(error, CatalogError) else 'missing_or_invalid_operator_files'
        raise HTTPException(409, f'Сначала загрузите корректные schema.json и rights.json ({code})') from None
    if schema.source != source or schema.fixture or rights.source != source or not rights.public_display or not rights.development:
        raise HTTPException(403, 'Прайс не импортирован: источник или разрешение на публичный показ не подтверждены')
    if source == 'regard' and schema.input_adapter != 'regard-native-v1':
        raise HTTPException(403, 'Для Регарда требуется штатная схема и разрешение владельца проекта')
    return schema, rights


def _replace_and_import(source, staged, schema_path, rights_path, canonical):
    from app.services.regard_sync import sync_lock, synchronize
    from app.services.retail_catalog_sync import _apply_partner_file

    with sync_lock(engine):
        schema, rights = _check_operator_pack(source, schema_path, rights_path)
        if source == 'regard':
            result = synchronize(engine, schema_path, rights.model_dump(), file=staged,
                                 audience='public-noncommercial', require_public_candidates=True,
                                 lock_held=True, update_only=True, min_products=1)
            receipt = result.get('receipt') or {}
        else:
            receipt = _apply_partner_file(engine, staged, schema_path, schema, rights)
        # Keep the previous canonical file until the database transaction has succeeded.
        os.replace(staged, canonical)
        return {'source': source, 'status': 'unchanged' if receipt.get('idempotent') else 'imported',
                'published': receipt.get('published', 0), 'receipt': receipt}


@router.get('/status')
def catalog_import_status(user: AuthUser, db: DBSession):
    _admin(user)
    result = []
    for source in SOURCES:
        _, schema_path, rights_path, price_path = _paths(source)
        try:
            file_format = load_schema(schema_path).format
        except Exception:
            file_format = None
        try:
            schema = load_schema(schema_path)
            upload_formats = _upload_formats(source, schema)
            adapter = schema.input_adapter
        except Exception:
            upload_formats = []
            adapter = None
        legacy = price_path.with_name('price')
        file_path = price_path if price_path.is_file() else legacy if source != 'regard' and legacy.is_file() else None
        latest = db.scalar(select(CatalogImport).where(CatalogImport.source == source)
                           .order_by(CatalogImport.created_at.desc()).limit(1))
        last_import = None
        if latest is not None:
            try:
                report = json.loads(latest.report or '{}')
            except (TypeError, ValueError):
                report = {}
            last_import = {'created_at': latest.created_at, 'published': report.get('published', 0)}
        result.append({'source': source, 'schema_ready': schema_path.is_file(),
                       'rights_ready': rights_path.is_file(), 'price_ready': file_path is not None,
                       'format': file_format, 'input_adapter': adapter, 'upload_formats': upload_formats,
                       'price_bytes': file_path.stat().st_size if file_path else 0,
                       'price_filename': file_path.name if file_path else None,
                       'last_import': last_import})
    sync_runs = list(db.scalars(select(CatalogSyncRun).order_by(CatalogSyncRun.started_at.desc()).limit(12)))
    imports = list(db.scalars(select(CatalogImport).order_by(CatalogImport.created_at.desc()).limit(12)))
    recent = [
        {'source': row.source, 'status': row.status, 'started_at': row.started_at,
         'finished_at': row.finished_at}
        for row in sync_runs
    ]
    for row in imports:
        try:
            report = json.loads(row.report or '{}')
        except (TypeError, ValueError):
            report = {}
        recent.append({'source': row.source, 'status': 'imported' if report.get('published') else 'unchanged',
                       'started_at': row.created_at, 'finished_at': row.created_at,
                       'published': report.get('published', 0)})
    recent.sort(key=lambda item: item['started_at'] or item['finished_at'], reverse=True)
    return {'sources': result, 'recent_imports': recent[:12]}


def _import_staged(source, incoming, staged, schema, schema_path, rights_path, canonical):
    try:
        if incoming != staged:
            unpack_single_sheet(incoming, staged, schema.format)
        with staged.open('rb') as staged_file:
            signature = staged_file.read(8)
        if schema.format == 'xlsx' and signature[:4] != b'PK\x03\x04':
            raise HTTPException(415, 'Файл не является XLSX')
        if schema.format == 'xls' and signature != bytes.fromhex('D0CF11E0A1B11AE1'):
            raise HTTPException(415, 'Файл не является XLS')
        return _replace_and_import(source, staged, schema_path, rights_path, canonical)
    except HTTPException:
        raise
    except Exception as error:
        code = str(error) if isinstance(error, CatalogError) else type(error).__name__
        LOGGER.warning('catalog_upload source=%s status=failed code=%s', source, code)
        if code == 'price_date_invalid_or_in_future':
            raise HTTPException(422, 'Дата прайса некорректна или находится в будущем. Проверьте дату файла и время сервера.') from None
        if code == 'sync_already_running':
            raise HTTPException(409, 'Сейчас уже выполняется импорт. Повторите загрузку через минуту.') from None
        if code == 'kns_no_ruble_pc_components':
            raise HTTPException(422, 'В прайсе KNS нет подходящих комплектующих с ценой в RUB/RUR. Загрузите рублёвый прайс.') from None
        raise HTTPException(422, f'Прайс не импортирован: {code}') from None
    finally:
        staged.unlink(missing_ok=True)
        if incoming != staged:
            incoming.unlink(missing_ok=True)


def _run_import_job(job_id, args):
    with Session(engine) as db:
        claimed = db.execute(update(CatalogUploadJob).where(
            CatalogUploadJob.id == job_id, CatalogUploadJob.status == 'processing'
        ).values(status='running')).rowcount
        db.commit()
    if not claimed:
        return
    try:
        outcome = _import_staged(*args)
    except HTTPException as error:
        outcome = {'status': 'failed', 'message': error.detail}
    except Exception:
        outcome = {'status': 'failed', 'message': 'Не удалось обработать загруженный файл.'}
    LOGGER.info('catalog_upload source=%s status=%s', args[0], outcome.get('status'))
    with Session(engine) as db:
        job = db.get(CatalogUploadJob, job_id)
        if job is not None:
            job.status = outcome['status']
            job.result = json.dumps({k: v for k, v in outcome.items() if k != 'receipt'}, ensure_ascii=False)
            db.commit()


def _register_job(job_id, owner_id, source):
    with Session(engine) as db:
        db.execute(text('BEGIN IMMEDIATE'))
        active = db.scalar(select(CatalogUploadJob.id).where(CatalogUploadJob.status.in_(('processing', 'running'))).limit(1))
        if active is not None:
            raise HTTPException(409, 'Импорт уже выполняется. Дождитесь его завершения.')
        now = db_now()
        db.execute(delete(CatalogUploadJob).where(CatalogUploadJob.created_at < now - timedelta(days=7)))
        db.add(CatalogUploadJob(id=job_id, owner_id=owner_id, source=source,
                                status='processing', created_at=now, result='{}'))
        db.commit()


def recover_catalog_uploads():
    """Publish a terminal status for an interrupted upload."""
    with Session(engine) as db:
        jobs = list(db.scalars(select(CatalogUploadJob).where(
            CatalogUploadJob.status.in_(('processing', 'running')))))
        for job in jobs:
            # Paths are reconstructed from a known source and the generated ID.
            if len(job.id) == 32 and all(ch in '0123456789abcdef' for ch in job.id):
                try:
                    folder = _paths(job.source)[-1].parent
                    for name in (f'.incoming-{job.id}.zip',
                                 *(f'.upload-{job.id}.{suffix}' for suffix in ('xlsx', 'xls', 'csv'))):
                        (folder / name).unlink(missing_ok=True)
                except (HTTPException, OSError):
                    LOGGER.warning('catalog_upload interrupted cleanup failed source=%s', job.source)
            job.status = 'failed'
            job.result = json.dumps({
                'message': 'Сервер перезапустился во время импорта. Проверьте историю или загрузите прайс повторно.'
            }, ensure_ascii=False)
        db.commit()


@router.get('/jobs/{job_id}')
def import_job_status(job_id: str, user: AuthUser, db: DBSession):
    _admin(user)
    job = db.get(CatalogUploadJob, job_id) if len(job_id) == 32 else None
    if job is None or job.owner_id != user.id:
        raise HTTPException(404, 'Статус импорта недоступен. Проверьте историю импортов.')
    return {**json.loads(job.result), 'source': job.source,
            'status': 'processing' if job.status == 'running' else job.status}


@router.put('/{source}')
async def upload_price_sheet(source: str, request: Request, user: AuthUser,
                             response: Response, background_tasks: BackgroundTasks, deferred: bool = False):
    _admin(user)
    root, schema_path, rights_path, canonical = _paths(source)
    schema, rights = _check_operator_pack(source, schema_path, rights_path)
    expected_suffix = schema.format
    content_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    allowed_types = {
        'xlsx': {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'application/octet-stream'},
        'xls': {'application/vnd.ms-excel', 'application/octet-stream'},
        'csv': {'text/csv', 'application/octet-stream'},
    }
    formats = _upload_formats(source, schema)
    size_limit = MAX_PARTNER_BYTES if schema.input_adapter in NATIVE_PARTNER_ADAPTERS else MAX_BYTES
    size_error = f'Размер загружаемого файла превышает {size_limit // (1024 * 1024)} МБ'
    allowed = allowed_types[schema.format] | ({'application/zip', 'application/x-zip-compressed'} if 'zip' in formats else set())
    if content_type not in allowed:
        raise HTTPException(415, f'Ожидается {" или ".join(item.upper() for item in formats)} по действующей схеме')
    declared = request.headers.get('content-length')
    if declared and (not declared.isdigit() or int(declared) > size_limit):
        raise HTTPException(413, size_error)
    canonical.parent.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex
    staged = canonical.with_name(f'.upload-{job_id}.{expected_suffix}')
    incoming = canonical.with_name(f'.incoming-{job_id}.zip') if content_type in ('application/zip', 'application/x-zip-compressed') else staged
    size = 0
    queued = False
    try:
        with incoming.open('wb') as output:
            async for chunk in request.stream():
                size += len(chunk)
                if size > size_limit:
                    raise HTTPException(413, size_error)
                output.write(chunk)
        if size == 0:
            raise HTTPException(400, 'Файл пуст')
        args = (source, incoming, staged, schema, schema_path, rights_path, canonical)
        if not deferred:
            return await run_in_threadpool(_import_staged, *args)
        await run_in_threadpool(_register_job, job_id, user.id, source)
        background_tasks.add_task(_run_import_job, job_id, args)
        queued = True
        response.status_code = 202
        return {'job_id': job_id, 'status': 'processing'}
    finally:
        if not queued:
            staged.unlink(missing_ok=True)
            if incoming != staged:
                incoming.unlink(missing_ok=True)
