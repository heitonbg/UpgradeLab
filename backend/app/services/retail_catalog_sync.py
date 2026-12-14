"""Import operator-provided price sheets from the persistent backend volume."""
import json
import logging
import os
import time
import uuid
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile, is_zipfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import price_time
from app.core.price_time import as_utc
from app.db.models import CatalogAccess, CatalogImport
from app.services.catalog_access import validated_rights
from app.core.stores import PARTNER_CATALOG_SOURCES
from app.schemas.catalog import CatalogRights
from app.services.catalog_files import CatalogError, MAX_BYTES, MAX_PARTNER_BYTES, NATIVE_PARTNER_ADAPTERS, unpack_single_sheet
from app.services.catalog_import import apply_import, digest, hardware_snapshot, import_receipt, load_schema, prepare_import, read_local

LOGGER = logging.getLogger(__name__)


def _default_pack(source):
    common = {
        'source': source,
        'version': 'owner-approved-native-v1',
        'source_utc_offset_minutes': 180,
        'columns': {
            'source_id': 'source_id', 'external_product_id': 'external_product_id',
            'sku': 'sku', 'title': 'title', 'category': 'category', 'price': 'price',
            'currency': 'currency', 'availability': 'availability', 'product_url': 'product_url',
            'source_updated_at': 'source_updated_at', 'description': 'description',
        },
        'attributes': {}, 'header_row': 1, 'encoding': 'utf-8-sig', 'delimiter': ';',
        'decimal_separator': '.', 'thousands_separator': ' ', 'currency': 'RUB',
        'categories': {name: name for name in
                       ('CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler')},
        'complete': False, 'fixture': False, 'price_basis': 'ordinary',
        'date_format': None,
    }
    if source == 'e2e4':
        return {**common, 'input_adapter': 'e2e4-native-v1', 'format': 'xlsx',
                'availability': {'склад': 'in_stock', 'приход/заказ': 'unknown'}}
    return {**common, 'input_adapter': 'kns-native-v1', 'format': 'xls', 'availability': {'unknown': 'unknown'}}


def ensure_partner_catalog_packs(directory: Path):
    """Create permissioned operator files once; never overwrite admin-managed files."""
    from app.core.price_time import iso_utc, utc_now

    root = Path(directory)
    for source in ('e2e4', 'kns'):
        folder = root / source
        folder.mkdir(parents=True, exist_ok=True)
        schema_path, rights_path = folder / 'schema.json', folder / 'rights.json'
        if not schema_path.exists():
            payload = json.dumps(_default_pack(source), ensure_ascii=False, indent=2) + '\n'
            temporary = folder / f'.schema-{uuid.uuid4().hex}.tmp'
            temporary.write_text(payload, encoding='utf-8')
            try:
                os.link(temporary, schema_path)
            except FileExistsError:
                pass
            finally:
                temporary.unlink(missing_ok=True)
        if not rights_path.exists():
            rights = {
                'source': source,
                'development': True,
                'public_display': True,
                'commercial': False,
                'automatic_download': False,
                'basis': 'Владелец UpgradeLab подтвердил право вручную загружать и публично показывать прайс в некоммерческом учебном проекте.',
                'owner_confirmed_by': 'UpgradeLab project owner',
                'confirmed_at': iso_utc(utc_now()),
            }
            temporary = folder / f'.rights-{uuid.uuid4().hex}.tmp'
            temporary.write_text(json.dumps(rights, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            try:
                os.link(temporary, rights_path)
            except FileExistsError:
                pass
            finally:
                temporary.unlink(missing_ok=True)


def import_price_pack(engine, directory: Path, source: str):
    if source not in PARTNER_CATALOG_SOURCES:
        raise CatalogError('unknown_partner_source')
    directory = directory / source
    schema_path = directory / 'schema.json'
    rights_path = directory / 'rights.json'
    if not schema_path.is_file() or not rights_path.is_file():
        return None

    schema = load_schema(schema_path)
    rights = CatalogRights.model_validate(json.loads(read_local(rights_path, 16384)))
    if schema.source != source or schema.fixture or rights.source != source:
        raise CatalogError('partner_pack_source_mismatch')
    if not rights.development:
        raise CatalogError('development_permission_required')
    if not rights.public_display:
        raise CatalogError('public_permission_required')
    path = directory / f'price.{schema.format}'
    if path.is_file():
        return _apply_partner_file(engine, path, schema_path, schema, rights)
    # Older/manual uploads may be stored on the mounted volume without a suffix.
    legacy = directory / 'price'
    if not legacy.is_file() or legacy.is_symlink():
        return None
    if legacy.stat().st_size > MAX_PARTNER_BYTES:
        raise CatalogError('file_too_large')
    with TemporaryDirectory(prefix='.restore-', dir=directory) as temporary:
        staged = Path(temporary) / path.name
        wrapped = False
        if schema.input_adapter in NATIVE_PARTNER_ADAPTERS and is_zipfile(legacy):
            with ZipFile(legacy) as archive:
                wrapped = '[Content_Types].xml' not in archive.namelist()
        if wrapped:
            unpack_single_sheet(legacy, staged, schema.format)
        else:
            copyfile(legacy, staged)
        result = _apply_partner_file(engine, staged, schema_path, schema, rights)
        os.replace(staged, path)
        return result

def _completed_partner_receipt(engine, path, schema, rights):
    """Reuse only the latest committed public import with the same inputs."""
    stamp = as_utc(rights.confirmed_at)
    if (not rights.development or not rights.public_display or rights.source != schema.source
            or schema.fixture or stamp is None or stamp > price_time.utc_now()):
        return None
    limit = MAX_PARTNER_BYTES if schema.input_adapter in NATIVE_PARTNER_ADAPTERS else MAX_BYTES
    file_hash = digest(read_local(path, limit))
    schema_hash = digest(schema.model_dump())
    with Session(engine) as db:
        access = db.get(CatalogAccess, schema.source)
        if not access or not access.public_enabled or access.fixture or validated_rights(access) != rights:
            return None
        receipt = db.scalar(select(CatalogImport).where(CatalogImport.source == schema.source)
                            .order_by(CatalogImport.created_at.desc(), CatalogImport.key.desc()).limit(1))
        if receipt is None:
            return None
        report = import_receipt(json.loads(receipt.report))
        if report.get('file_sha256') != file_hash or report.get('schema_sha256') != schema_hash:
            return None
        identity = [schema.source, file_hash, schema_hash, digest(hardware_snapshot(db)),
                    rights.model_dump(), 'public-noncommercial', False, False]
        if schema.input_adapter == 'e2e4-native-v1' and schema.complete:
            identity.append('update_only')
        expected = digest(identity)
        if receipt.key == expected:
            return {**report, 'idempotent': True}
    return None


def _apply_partner_file(engine, path, schema_path, schema, rights):
    receipt = _completed_partner_receipt(engine, path, schema, rights)
    if receipt is not None:
        return receipt
    plan = prepare_import(engine, path, schema_path)
    if not plan['report']['publishable'] and not plan['report'].get('preliminary_candidates'):
        from collections import Counter
        reasons = Counter(item['reason'] for item in plan['report']['errors'])
        for item in plan['report']['staged']:
            reasons.update(item['reasons'])
        LOGGER.warning('retail_catalog source=%s status=no_public_candidates read=%s accepted=%s rejected=%s reasons=%s',
                       schema.source, plan['report']['read'], plan['report']['accepted'],
                       plan['report']['rejected'], dict(reasons))
        date_errors = reasons.get('invalid_source_date', 0)
        if date_errors and (date_errors == plan['report']['read']
                            or (schema.input_adapter in NATIVE_PARTNER_ADAPTERS and not plan['report']['accepted'])):
            raise CatalogError('price_date_invalid_or_in_future')
        raise CatalogError('no_public_candidates')
    native_vendor_sheet = schema.input_adapter in ('e2e4-native-v1', 'kns-native-v1')
    return apply_import(engine, path, schema_path, plan, rights.model_dump(),
                        audience='public-noncommercial', allow_rejected=native_vendor_sheet,
                        update_only=schema.input_adapter == 'e2e4-native-v1', _reuse_prepared=True)


def import_price_packs(engine, directory: Path | None = None):
    from app.services.regard_sync import sync_lock
    if directory is None:
        db_path = engine.url.database
        if engine.url.get_backend_name() != 'sqlite' or not db_path or db_path == ':memory:':
            LOGGER.warning('retail_catalog status=skipped reason=persistent_sqlite_required')
            return
        directory = Path(db_path).resolve().parent / 'catalog-import'
    ensure_partner_catalog_packs(directory)
    for source in PARTNER_CATALOG_SOURCES:
        if not any(path.is_file() for path in (directory / source).glob('price*')):
            continue
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    with sync_lock(engine):
                        result = import_price_pack(engine, directory, source)
                    break
                except CatalogError as error:
                    if str(error) != 'sync_already_running' or time.monotonic() >= deadline:
                        raise
                    time.sleep(2)
            if result is not None:
                LOGGER.info('retail_catalog source=%s status=%s published=%s', source,
                            'unchanged' if result['idempotent'] else 'imported', result['published'])
        except Exception as error:
            code = str(error) if isinstance(error, CatalogError) else type(error).__name__
            LOGGER.warning('retail_catalog source=%s status=failed code=%s', source, code)
