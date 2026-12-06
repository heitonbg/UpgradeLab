"""Catalog observations may support estimates, never purchase verification."""
from datetime import timedelta
from app.core.config import settings
from app.core.price_time import is_fresh, OFFER_TTL, OBSERVATION_SKEW, iso_utc

def catalog_price_state(value):
    fresh = is_fresh(value, OFFER_TTL, inclusive=True, future_tolerance=OBSERVATION_SKEW)
    usable = is_fresh(value, timedelta(hours=settings.catalog_preliminary_hours), inclusive=True, future_tolerance=OBSERVATION_SKEW)
    return {'source_price_at': iso_utc(value), 'price_freshness': 'fresh' if fresh else 'stale' if usable else 'historical',
            'optimizer_eligibility': usable, 'purchase_ready': False}

def observation_usable(row):
    if row.origin == 'catalog_import':
        return catalog_price_state(row.observed_at)['optimizer_eligibility']
    return is_fresh(row.observed_at, OFFER_TTL, inclusive=True, future_tolerance=OBSERVATION_SKEW)


def catalog_source_state(db, source, *, details=False):
    """Summarize only public, usable records from the current source snapshot."""
    from sqlalchemy import case, func, select
    from app.core.price_time import db_now
    from app.db.models import CatalogAccess, CatalogImport, CatalogProduct, StoreOffer
    from app.services.catalog_access import validated_rights

    empty = {'source': source, 'offers': 0, 'usable_offers': 0,
             'historical_offers': 0, 'latest_source_price_at': None}
    access = db.get(CatalogAccess, source, populate_existing=True)
    if access is None:
        return {**empty, 'status': 'not_imported'}
    rights = validated_rights(access)
    if access.fixture or not access.public_enabled or not rights or not rights.public_display or rights.source != source:
        return {**empty, 'status': 'not_authorized'}
    payload = case((func.json_valid(CatalogProduct.payload) == 1, CatalogProduct.payload), else_='{}')
    predicate = (
        CatalogProduct.source == source,
        StoreOffer.source == source,
        func.coalesce(func.json_extract(payload, '$.missing_from_feed'), 0) == 0,
        func.coalesce(func.json_extract(payload, '$.availability'), 'unknown') != 'out_of_stock',
        (func.json_extract(payload, '$.eligible') == 1) | (func.json_extract(payload, '$.preliminary_eligible') == 1),
    )
    now = db_now()
    earliest = now - timedelta(hours=settings.catalog_preliminary_hours)
    latest = now + OBSERVATION_SKEW
    eligible = StoreOffer.observed_at.between(earliest, latest)
    source_rows = select(StoreOffer.category, StoreOffer.observed_at).join(
        CatalogProduct, CatalogProduct.offer_id == StoreOffer.id).where(*predicate)
    if not details:
        newest = db.scalar(source_rows.with_only_columns(func.max(StoreOffer.observed_at)).where(StoreOffer.observed_at <= latest))
        status = 'ready' if newest and newest >= earliest else 'historical' if newest else 'empty'
        return {**empty, 'status': status}
    total, usable, historical, newest = db.execute(source_rows.with_only_columns(
        func.count(), func.sum(case((eligible, 1), else_=0)),
        func.sum(case((StoreOffer.observed_at < earliest, 1), else_=0)),
        func.max(case((StoreOffer.observed_at <= latest, StoreOffer.observed_at))),
    )).one()
    categories = sorted(db.scalars(source_rows.with_only_columns(StoreOffer.category).where(
        eligible).distinct()).all())
    last_import = db.scalar(select(func.max(CatalogImport.created_at)).where(CatalogImport.source == source))
    return {'source': source, 'status': 'ready' if usable else 'historical' if historical else 'empty',
            'offers': total, 'usable_offers': usable or 0, 'historical_offers': historical or 0,
            'latest_source_price_at': iso_utc(newest), 'last_import_at': iso_utc(last_import),
            'age_hours': round((now - newest).total_seconds() / 3600, 1) if newest else None,
            'usable_categories': categories}
