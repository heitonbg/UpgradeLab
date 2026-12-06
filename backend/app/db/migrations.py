"""Idempotent additive SQLite migration; no user rows are rewritten or removed."""
from sqlalchemy import inspect, text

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


def migrate_benchmarks(engine):
    """Create only the new benchmark tables; existing user tables are untouched."""
    from app.db.models import BenchmarkMeasurement, BenchmarkSource
    BenchmarkSource.__table__.create(bind=engine, checkfirst=True)
    BenchmarkMeasurement.__table__.create(bind=engine, checkfirst=True)


def migrate_hardware_specifications(engine):
    """Add the optional one-to-one technical-spec table; preserve catalog rows."""
    from app.db.models import HardwareSpecification
    HardwareSpecification.__table__.create(bind=engine, checkfirst=True)


def migrate_steam_requirements(engine):
    """Verified online SQLite backup, then only the three new Steam tables."""
    from app.services.steam_storage import ensure_schema
    return ensure_schema(engine)



def migrate_search_jobs(engine):
    with engine.begin() as connection:
        columns = {column['name'] for column in inspect(connection).get_columns('search_jobs')}
        if 'owner_key' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN owner_key VARCHAR(64)'))
        if 'started_at' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN started_at DATETIME'))
        if 'finished_at' not in columns:
            connection.execute(text('ALTER TABLE search_jobs ADD COLUMN finished_at DATETIME'))
        connection.execute(text('CREATE INDEX IF NOT EXISTS ix_search_jobs_owner_status ON search_jobs (owner_key, status)'))
