"""Idempotent additive SQLite migration; user-owned rows are never rewritten."""
import json
from datetime import datetime, timezone
from sqlalchemy import inspect, select, text, update

LISTING_COLUMNS = {
    'listing_type': "VARCHAR(20) NOT NULL DEFAULT 'sale'",
    'exchange_for': 'VARCHAR(500)', 'photo_url': 'TEXT',
    'city_id': 'VARCHAR(100)', 'category': 'VARCHAR(20)', 'hardware_id': 'INTEGER',
    'contact_type': 'VARCHAR(20)', 'publication_status': "VARCHAR(20) NOT NULL DEFAULT 'active'",
    'updated_at': 'DATETIME', 'availability_confirmed_at': 'DATETIME',
}

def migrate_listings(engine):
    columns={column['name'] for column in inspect(engine).get_columns('listings')}
    with engine.begin() as connection:
        for name,definition in LISTING_COLUMNS.items():
            if name not in columns:
                connection.execute(text(f'ALTER TABLE listings ADD COLUMN {name} {definition}'))
        connection.execute(text('CREATE INDEX IF NOT EXISTS ix_listings_public_recent ON listings (publication_status, created_at DESC, id DESC)'))
        connection.execute(text('CREATE INDEX IF NOT EXISTS ix_listings_city_recent ON listings (publication_status, city_id, created_at DESC, id DESC)'))


def migrate_benchmarks(engine):
    """Create only the new benchmark tables; existing user tables are untouched."""
    from app.db.models import BenchmarkMeasurement, BenchmarkSource
    BenchmarkSource.__table__.create(bind=engine, checkfirst=True)
    BenchmarkMeasurement.__table__.create(bind=engine, checkfirst=True)


def migrate_rtx_2000_ada(engine):
    """Add the desktop model and repair affected store references in place."""
    from sqlalchemy import func, or_
    from sqlalchemy.orm import Session
    from app.db.models import CatalogProduct, Hardware, StoreOffer
    from app.services.gpu_specs import RTX_2000_ADA, RTX_2000_ADA_G3D, RTX_2000_ADA_SKU, RTX_2000_ADA_VRAM
    from app.services.offers import consistent_hardware_title, model_signatures
    from app.services.search_projection import maintain_projection
    from scripts.init_db import _normalize

    with Session(engine) as db, db.begin():
        desktop = db.scalar(select(Hardware).where(Hardware.type == 'GPU', Hardware.name == RTX_2000_ADA))
        if desktop is None:
            low, high = db.execute(select(func.min(Hardware.raw_score), func.max(Hardware.raw_score))
                                   .where(Hardware.type == 'GPU')).one()
            desktop = Hardware(type='GPU', name=RTX_2000_ADA, raw_score=RTX_2000_ADA_G3D, vram=RTX_2000_ADA_VRAM,
                               normalized_score=_normalize(RTX_2000_ADA_G3D, low or 1, high or RTX_2000_ADA_G3D))
            db.add(desktop)
            db.flush()
        old_ids = select(Hardware.id).where(Hardware.type == 'GPU', Hardware.name.in_(
            (RTX_2000_ADA, 'RTX 2000E Ada Generation', 'RTX 2000 Ada Generation Embedded GPU')))
        rows = db.execute(select(StoreOffer, CatalogProduct).outerjoin(CatalogProduct, CatalogProduct.offer_id == StoreOffer.id)
                          .where(StoreOffer.category == 'GPU', StoreOffer.source != 'upgradelab',
                                 or_(StoreOffer.hardware_id.in_(old_ids), StoreOffer.hardware_id.is_(None)),
                                 or_(StoreOffer.name.ilike('%2000%ada%'), StoreOffer.name.ilike(f'%{RTX_2000_ADA_SKU}%'),
                                     StoreOffer.attributes.ilike(f'%{RTX_2000_ADA_SKU}%'))))
        for offer, product in rows:
            metadata = json.loads(offer.attributes or '{}').get('catalog_product') or {}
            identity = (model_signatures(offer.name, 'GPU') | model_signatures(metadata.get('vendor_code') or '', 'GPU')
                        | model_signatures(metadata.get('sku') or '', 'GPU'))
            if identity != {'rtx2000'} or not consistent_hardware_title(offer.name, desktop, 'GPU'):
                maintain_projection(None, db.connection(), offer)
                continue
            if offer.hardware_id == desktop.id:
                maintain_projection(None, db.connection(), offer)
                continue
            offer.hardware_id = desktop.id
            if product:
                payload = json.loads(product.payload)
                payload['hardware_id'] = desktop.id
                product.payload = json.dumps(payload, ensure_ascii=False, sort_keys=True)


def migrate_hardware_specifications(engine):
    """Apply the source-carrying, versioned GPU-memory catalog idempotently."""
    from pathlib import Path
    from app.db.models import Hardware, HardwareSpecification
    from app.services.gpu_specs import unverified_seed_gpu_names
    HardwareSpecification.__table__.create(bind=engine, checkfirst=True)
    catalog_path = Path(__file__).resolve().parents[1] / 'data' / 'gpu_memory_catalog_v1.json'
    catalog = json.loads(catalog_path.read_text(encoding='utf-8')) if catalog_path.is_file() else None
    with engine.begin() as connection:
        if catalog:
            spec_table = HardwareSpecification.__table__
            revision = catalog.get('catalog_revision')
            verified_at = (datetime.fromisoformat(revision)
                           if revision else datetime.now(timezone.utc).replace(tzinfo=None))
            for record in catalog.get('records', []):
                name = record.get('source_name')
                if not name:
                    continue
                row = connection.execute(select(Hardware.id, Hardware.vram).where(
                    Hardware.type == 'GPU', Hardware.name == name)).first()
                if row is None:
                    continue
                memory = record.get('memory') or {}
                vram = memory.get('dedicated_vram_gb', {}).get('value')
                if row.vram != vram:
                    connection.execute(update(Hardware).where(Hardware.id == row.id).values(vram=vram))
                existing = connection.execute(select(spec_table).where(
                    spec_table.c.hardware_id == row.id)).mappings().first()
                specs = json.loads(existing['specs_json']) if existing else {}
                provenance = json.loads(existing['provenance_json']) if existing else {}
                gpu_memory = {
                    'schema_version': catalog.get('schema_version'),
                    'catalog_revision': revision,
                    'device_type': record.get('device_type'),
                    'manufacturer': record.get('manufacturer'),
                    'memory': memory,
                }
                specs_changed = specs.get('gpu_memory') != gpu_memory
                specs['gpu_memory'] = gpu_memory
                new_provenance = dict(provenance)
                for field, evidence in record.get('provenance', {}).items():
                    new_provenance[f'gpu_memory.{field}'] = {
                        'url': evidence['url'], 'status': evidence['status'],
                        'checked_at': evidence['checked_at'],
                    }
                provenance_changed = provenance != new_provenance
                if not specs_changed and not provenance_changed:
                    continue
                values = {
                    'normalized_name': record.get('normalized_name') or name.casefold(),
                    'specs_json': json.dumps(specs, ensure_ascii=False, sort_keys=True),
                    'provenance_json': json.dumps(new_provenance, ensure_ascii=False, sort_keys=True),
                    'verified_at': verified_at if record.get('provenance') else None,
                }
                if existing:
                    connection.execute(update(spec_table).where(
                        spec_table.c.hardware_id == row.id).values(**values))
                else:
                    connection.execute(spec_table.insert().values(hardware_id=row.id, **values))
        else:
            # Compatibility fallback for deployments created before the
            # versioned dataset was packaged.
            connection.execute(update(Hardware).where(
                Hardware.type == 'GPU', Hardware.name.in_(unverified_seed_gpu_names()),
                Hardware.vram.is_not(None)
            ).values(vram=None))


# These are exact legacy values produced by normalize_cpu's former X3D uplift.
# CPU Mark is a multi-thread PassMark measure; it must not contain a separate
# gaming cache multiplier. The 5600X3D row is set to the dated public source
# value used in the seed because its old integer could be inverted two ways.
LEGACY_X3D_CPU_MARKS = {
    'AMD Ryzen 9 9950X3D': (80624, 70108),
    'AMD Ryzen 9 7950X3D': (71643, 62299),
    'AMD Ryzen 9 PRO 9965X3D': (70827, 61589),
    'AMD Ryzen 9 9900X3D': (64445, 56040),
    'AMD Ryzen 9 7900X3D': (57724, 50195),
    'AMD Ryzen 7 9850X3D': (47484, 41291),
    'AMD Ryzen 7 PRO 9755X3D': (46134, 40117),
    'AMD Ryzen 7 9800X3D': (45899, 39913),
    'AMD Ryzen 7 7800X3D': (39419, 34282),
    'AMD Ryzen 7 7700X3D': (37664, 32752),
    'AMD Ryzen 7 5800X3D': (32528, 28292),
    'AMD Ryzen 7 5700X3D': (30255, 26307),
    'AMD Ryzen 5 7600X3D': (29747, 25867),
    'AMD Ryzen 5 7500X3D': (28753, 25003),
    'AMD Ryzen 5 5600X3D': (26320, 22003),
    'AMD Ryzen 5 5500X3D': (24396, 20330),
}


def migrate_hardware_cpu_marks(engine):
    """Repair exact legacy X3D scores and verified Intel CPU core counts."""
    from app.db.models import Hardware, HardwareSpecification
    from app.services.cpu_specs import AMD_DESKTOP_CPU_LAYOUTS, VERIFIED_AM5_MODELS, cpu_model_key, intel_processor_layout

    HardwareSpecification.__table__.create(bind=engine, checkfirst=True)
    score_changed = False
    with engine.begin() as connection:
        connection.execute(update(Hardware).where(
            Hardware.type == 'CPU', Hardware.name.in_(VERIFIED_AM5_MODELS),
            Hardware.socket.is_(None),
        ).values(socket='AM5'))
        for name, (legacy, source_score) in LEGACY_X3D_CPU_MARKS.items():
            result = connection.execute(update(Hardware).where(
                Hardware.type == 'CPU', Hardware.name == name,
                Hardware.raw_score == legacy,
            ).values(raw_score=source_score))
            score_changed = score_changed or result.rowcount > 0

        catalog_rows = connection.execute(select(
            Hardware.id, Hardware.name, Hardware.cores, Hardware.socket
        ).where(Hardware.type == 'CPU').order_by(Hardware.id)).all()
        spec_table = HardwareSpecification.__table__
        for row in catalog_rows:
            layout = intel_processor_layout(row.name)
            amd = AMD_DESKTOP_CPU_LAYOUTS.get(cpu_model_key(row.name))
            if layout is None and amd is None:
                continue
            if amd is not None:
                total, threads, source_url = amd
                core_spec = {'total': total, 'threads': threads}
                vendor = 'AMD'
                socket = 'AM5'
            else:
                total, source_url = layout['total'], layout['source_url']
                core_spec = {'total': total, 'performance': layout['performance'],
                             'efficient': layout['efficient']}
                vendor = 'Intel'
                socket = ('LGA1700' if cpu_model_key(row.name) in
                          {'corei314100', 'corei314100f', 'corei314100t'} else row.socket)
            if (row.cores, row.socket) != (total, socket):
                connection.execute(update(Hardware).where(
                    Hardware.id == row.id).values(cores=total, socket=socket))
            if total is None or not source_url:
                continue

            existing = connection.execute(select(spec_table).where(
                spec_table.c.hardware_id == row.id)).mappings().first()
            specs = json.loads(existing['specs_json']) if existing else {}
            provenance = json.loads(existing['provenance_json']) if existing else {}
            core_source = {'source': f'{vendor} official desktop processor specifications',
                           'url': source_url,
                           'checked_at': datetime.now(timezone.utc).isoformat()}
            if specs.get('cpu_cores') == core_spec and provenance.get('cpu_cores', {}).get('url') == source_url:
                continue
            specs['cpu_cores'] = core_spec
            provenance['cpu_cores'] = core_source
            values = {'normalized_name': row.name.casefold(),
                      'specs_json': json.dumps(specs, ensure_ascii=False, sort_keys=True),
                      'provenance_json': json.dumps(provenance, ensure_ascii=False, sort_keys=True),
                      'verified_at': datetime.now(timezone.utc).replace(tzinfo=None)}
            if existing:
                connection.execute(update(spec_table).where(
                    spec_table.c.hardware_id == row.id).values(**values))
            else:
                connection.execute(spec_table.insert().values(hardware_id=row.id, **values))

        if not score_changed:
            return

        # normalized_score is a derived 10..100 display/index field. Rebuild
        # it with the same linear formula used by scripts.init_db.
        rows = connection.execute(select(Hardware.id, Hardware.raw_score).where(
            Hardware.type == 'CPU').order_by(Hardware.id)).all()
        if not rows:
            return
        low = min(row.raw_score for row in rows)
        high = max(row.raw_score for row in rows)
        for row in rows:
            value = (55 if high == low else
                     max(10, min(100, round(10 + (row.raw_score - low) * 90 / (high - low)))))
            connection.execute(update(Hardware).where(Hardware.id == row.id).values(
                normalized_score=value))


def migrate_steam_requirements(engine):
    """Verified online SQLite backup, then only the three new Steam tables."""
    from app.services.steam_storage import ensure_schema
    return ensure_schema(engine)



def migrate_search_jobs(engine):
    with engine.begin() as connection:
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        columns = {column['name'] for column in inspect(connection).get_columns('search_jobs')}
        if 'owner_key' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN owner_key VARCHAR(64)'))
        if 'started_at' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN started_at DATETIME'))
        if 'finished_at' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN finished_at DATETIME'))
        if 'equivalence_key' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN equivalence_key VARCHAR(64)'))
        connection.execute(text('CREATE INDEX IF NOT EXISTS ix_search_jobs_owner_status ON search_jobs (owner_key, status)'))
        connection.execute(text('CREATE INDEX IF NOT EXISTS ix_search_jobs_equivalence_status ON search_jobs (equivalence_key, status)'))
