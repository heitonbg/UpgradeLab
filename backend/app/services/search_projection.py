"""SQLite search projection for retailer offers.

Marketplace rows are checked live before joining the SQL result.
"""
import json
import re
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import column, event, or_, select, table
from sqlalchemy.orm import object_session

from app.core.price_time import db_now, OFFER_TTL, OBSERVATION_SKEW
from app.core.config import settings
from app.core.stores import PARTNER_CATALOG_SOURCES
from app.db.models import CatalogAccess, Hardware, StoreOffer
from app.services.offer_safety import HIGH_PRICE_RATIO, price_variant


def projection_values(row, hardware=None):
    from app.services.catalog_facets import catalog_specs
    from app.services.offer_safety import safe_offers
    from app.services.offers import component_listing, signature

    try:
        attrs = json.loads(row.attributes)
    except (ValueError, TypeError):
        return None
    if not isinstance(attrs, dict):
        return None
    plain = (-1 if any(key in attrs for key in ('_costed_goods_price', '_costed_delivery'))
             else int('geography' not in attrs and 'price_verification' not in attrs))
    try:
        safe = bool(safe_offers([row], {row.hardware_id: hardware} if hardware else {}))
        specs = catalog_specs(row, hardware if row.category == 'CPU' else None)
    except (TypeError, ValueError, AttributeError):
        return None
    if row.category in ('CPU', 'GPU'):
        safe = safe and component_listing(row.name)
    return (
        row.id, row.source, row.category, row.hardware_id, signature(row.name, row.category)
        if row.category in ('CPU', 'GPU') else None, row.name.lower(),
        row.name.casefold(), json.dumps(specs, ensure_ascii=False),
        safe, plain, price_variant(row.name, row.category), json.dumps(re.findall(r'\b(\d+)\s*(?:gb|гб)\b', row.name, re.I)),
    )


INSERT_PROJECTION = "INSERT OR REPLACE INTO offer_search_projection_v2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"


def installed(connection):
    return connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='offer_search_projection_v2'"
    ).scalar()


@event.listens_for(StoreOffer, 'after_insert')
def maintain_projection(_mapper, connection, row):
    if connection.dialect.name != 'sqlite':
        return
    transaction = connection.get_transaction()
    state = connection.info.get('offer_search_projection_installed')
    if state is None or state[0] is not transaction:
        state = transaction, installed(connection)
        connection.info['offer_search_projection_installed'] = state
    if state[1]:
        values = projection_values(row, load_hardware(connection, row.hardware_id))
        if values is not None:
            connection.exec_driver_sql(INSERT_PROJECTION, values)


@event.listens_for(StoreOffer, 'after_update')
def maintain_changed_projection(mapper, connection, row):
    if object_session(row).is_modified(row, include_collections=False):
        maintain_projection(mapper, connection, row)


def load_hardware(connection, hardware_id):
    if hardware_id is None:
        return None
    return connection.execute(select(
        Hardware.name, Hardware.raw_score, Hardware.vram, Hardware.socket, Hardware.cores
    ).where(Hardware.id == hardware_id)).first()


def rebuild(connection):
    """Install invalidation triggers and fill missing projection rows atomically."""
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    connection.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS offer_search_projection_v2 (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, category TEXT NOT NULL,
            hardware_id INTEGER, signature TEXT, normalized TEXT NOT NULL, sort_name TEXT NOT NULL,
            specs TEXT NOT NULL, safe INTEGER NOT NULL, plain INTEGER NOT NULL,
            price_variant TEXT NOT NULL, gpu_memory TEXT NOT NULL
        )
    """)
    connection.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_offer_projection_model_v2
        ON offer_search_projection_v2(source, category, signature)
    """)
    connection.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_store_offer_reference_title_v1
        ON store_offers(category, name)
    """)
    for operation, entry in (('INSERT', 'NEW'), ('UPDATE', 'OLD'), ('DELETE', 'OLD')):
        connection.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS offer_projection_{operation.lower()}_v2
            AFTER {operation} ON store_offers BEGIN
                DELETE FROM offer_search_projection_v2 WHERE id={entry}.id;
            END
        """)
    connection.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_offer_projection_hardware_v2
        ON offer_search_projection_v2(hardware_id)
    """)
    for operation, entry in (('INSERT', 'NEW'), ('UPDATE', 'OLD'), ('DELETE', 'OLD')):
        changed = ("WHEN " + " OR ".join(f"OLD.{column} IS NOT NEW.{column}"
                    for column in ('id', 'name', 'raw_score', 'vram', 'socket', 'cores'))
                   if operation == 'UPDATE' else "")
        connection.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS offer_projection_hardware_{operation.lower()}_v2
            AFTER {operation} ON hardware {changed} BEGIN
                DELETE FROM offer_search_projection_v2 WHERE hardware_id={entry}.id;
            END
        """)
    models = {row.id: row for row in connection.execute(select(
        Hardware.id, Hardware.name, Hardware.raw_score, Hardware.vram, Hardware.socket, Hardware.cores
    ))}
    table = StoreOffer.__table__
    result = connection.execute(select(table).where(
        table.c.id.not_in(select_projection_ids())))
    count = 0
    for batch in result.mappings().partitions(500):
        values = [value for fields in batch if (value := projection_values(SimpleNamespace(**fields), models.get(fields['hardware_id']))) is not None]
        if values:
            connection.exec_driver_sql(INSERT_PROJECTION, values)
        count += len(values)
    return count


def select_projection_ids():
    projection = table('offer_search_projection_v2', column('id'), column('plain'))
    return select(projection.c.id).where(projection.c.plain >= 0)


def catalog_visible(raw, public, private):
    data = json.loads(raw)
    return bool(not data.get('missing_from_feed') and data.get('availability') != 'out_of_stock'
                and (public and (data.get('eligible') or data.get('preliminary_eligible'))
                     or private and data.get('analysis_eligible')))


def ready_product(raw):
    from app.services.catalog_freshness import catalog_price_state

    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return False
    return (not data.get('missing_from_feed')
            and bool(data.get('eligible') or data.get('preliminary_eligible'))
            and data.get('availability') != 'out_of_stock'
            and catalog_price_state(data.get('source_updated_at'))['optimizer_eligibility'])


def regard_search_status(db):
    """The search response only needs readiness status, not the full report."""
    from app.services.catalog_access import validated_rights

    access = db.get(CatalogAccess, 'regard', populate_existing=True)
    if access is None:
        return 'not_imported'
    rights = validated_rights(access)
    if not access.public_enabled or access.fixture or not rights or not rights.public_display:
        return 'not_authorized'
    conn = db.connection()
    conn.connection.driver_connection.create_function('upgradelab_ready_product', 1, ready_product)
    found = conn.exec_driver_sql("""
        SELECT 1 FROM catalog_products c JOIN store_offers o ON o.id=c.offer_id
        WHERE c.source='regard' AND upgradelab_ready_product(c.payload) LIMIT 1
    """).scalar()
    return 'ready' if found else 'empty_or_historical'


def runtime_fee(attributes, source, city_id, mode):
    """Return known delivery fee, -1 for filtered geography, NULL for unavailable."""
    from app.schemas.geography import GeoQuery
    from app.services.offer_geography import geo_details
    from app.services.offers import usable_offer_attributes

    if not usable_offer_attributes(attributes):
        return None
    query = GeoQuery.model_construct(city_id=city_id, geo_mode=mode)
    geography = geo_details(SimpleNamespace(source=source, attributes=attributes), query)
    if geography['availability_status'] == 'unavailable':
        return None
    if mode == 'local' and not geography['local_match']:
        return -1
    if mode == 'delivery':
        if not (geography['local_match'] or geography['delivery_match']):
            return -1
        return geography['delivery_cost_rub'] or 0
    return 0


def cohort_safe(name, category, condition, source, url, attributes, price, hardware_id, model_name, score, vram):
    from app.services.offer_safety import safe_offers

    row = SimpleNamespace(id=None, name=name, category=category, condition=condition, source=source,
                          url=url, attributes=attributes, price_rub=price, hardware_id=hardware_id)
    model = SimpleNamespace(name=model_name, raw_score=score, vram=vram) if model_name is not None else None
    return bool(safe_offers([row], {hardware_id: model} if model else {}, check_anomalies=False))


def median_rejection(band, excludes, threshold, ratio, operator='<'):
    # The median after removing one observation uses at most the three
    # positions around the middle of the original sorted cohort.
    n, low, mid, high = (f"{band}.{key}" for key in ('n', 'low', 'mid', 'high'))
    return f"""CASE WHEN {n}-({excludes}) >= {threshold} THEN
        raw.goods_price {operator} {ratio} * (
            CASE WHEN NOT ({excludes}) THEN (CASE WHEN {n}%2=0 THEN {low}+{mid} ELSE 2*{mid} END)
                 ELSE (CASE WHEN raw.goods_price<={low} THEN {mid} ELSE {low} END)
                    + (CASE WHEN {n}%2=0
                        THEN CASE WHEN raw.goods_price<={low} THEN {mid} ELSE {low} END
                        ELSE CASE WHEN raw.goods_price<={mid} THEN {high} ELSE {mid} END END)
            END) / 2.0
        ELSE 0 END"""


def search_page(db, payload):
    """Return a SQL page plus full-selection aggregates, or defer to legacy."""
    from app.services.catalog_access import CLOSED_ANALYSIS_SOURCES, _fixture, analysis_enabled, validated_rights
    from app.services.offers import available_offers, signature
    from app.services.planning_prices import scoped_inventory

    if (not settings.offers_sql_projection_enabled or not payload.catalog_only
            or scoped_inventory() is not None
            or set(payload.sources) == {'upgradelab'}
            or sqlite3.sqlite_version_info < (3, 35, 0)
            or db.get_bind().dialect.name != 'sqlite'):
        return None
    conn = db.connection()
    if not installed(conn):
        return None
    raw_connection = conn.connection.driver_connection
    if not raw_connection.in_transaction:
        conn.exec_driver_sql("BEGIN")
    raw_connection.create_function('upgradelab_visible_product', 3, catalog_visible, deterministic=True)
    raw_connection.create_function('upgradelab_offer_fee', 4, runtime_fee)
    raw_connection.create_function('upgradelab_cohort_safe', 11, cohort_safe)
    raw_connection.create_function('upgradelab_price_variant', 2, price_variant, deterministic=True)
    now = db_now()
    stamp = lambda value: value.strftime('%Y-%m-%d %H:%M:%S.%f')
    params = dict(sources=json.dumps(payload.sources), category=payload.category,
                  recent=stamp(now-OFFER_TTL), preliminary=stamp(now-timedelta(hours=settings.catalog_preliminary_hours)),
                  future=stamp(now+OBSERVATION_SKEW), hardware=payload.hardware_id,
                  maximum=payload.max_price, minimum=payload.min_price, geo_mode=payload.geo_mode, city_id=payload.city_id,
                  offset=payload.offset, limit=payload.limit)
    category_filter = "AND o.category=:category" if payload.category is not None else ""
    hardware_filter = "AND o.hardware_id=:hardware" if payload.hardware_id is not None else ""
    base = f"""
        o.source IN (SELECT value FROM json_each(:sources))
        {category_filter} {hardware_filter}
        AND (o.source='upgradelab' OR o.observed_at >= :recent
             OR (o.origin='catalog_import' AND o.observed_at >= :preliminary))
        AND o.observed_at <= :future
    """
    has_dynamic = conn.exec_driver_sql(f"""
        SELECT 1 FROM store_offers o LEFT JOIN offer_search_projection_v2 p ON p.id=o.id
        WHERE {base}
            AND (p.id IS NULL OR p.plain < 0 OR o.source='upgradelab')
        LIMIT 1
    """, params).scalar()

    public, private = [], []
    for access in db.scalars(select(CatalogAccess)):
        rights = validated_rights(access)
        if not rights or rights.source != access.source or access.source == 'avito':
            continue
        if (access.public_enabled and rights.public_display and not access.fixture) or (access.fixture and _fixture.get()):
            public.append(access.source)
        if access.source in CLOSED_ANALYSIS_SOURCES and not access.fixture and analysis_enabled(db):
            private.append(access.source)
    normalized = re.sub(r'(?i)\b(rtx|gtx|rx|arc|ryzen)[\s-]*(?=\d)', r'\1 ', payload.query)
    memory = re.search(r'\b(\d+)\s*(?:gb|гб)\b', payload.query, re.I)
    dynamic = []
    if has_dynamic:
        from app.services.catalog_facets import catalog_entries
        from app.services.offer_geography import offer_scope

        exceptional = or_(StoreOffer.source == 'upgradelab',
                          StoreOffer.id.not_in(select_projection_ids()))
        relaxed = payload.model_copy(update={'geo_mode':'all', 'city_id':None, 'max_price':None})
        with offer_scope(relaxed):
            rows = available_offers(db, payload.sources, payload.category,
                                    include_ineligible=True, browse=True, internal_synced=True,
                                    search_payload=payload, selection_filter=exceptional, check_anomalies=False)
        dynamic = [[row.id, row.source, row.price_rub, stamp(row.observed_at), row.name.casefold(), specs,
                    row.hardware_id, row.category, row.condition,
                    runtime_fee(row.attributes, row.source, payload.city_id, payload.geo_mode),
                    price_variant(row.name, row.category)]
                   for row, specs in catalog_entries(db, rows)]
    params.update(public=json.dumps(public), private=json.dumps(private),
                  partners=json.dumps(list(PARTNER_CATALOG_SOURCES)),
                  cpu=signature(normalized, 'CPU'), gpu=signature(normalized, 'GPU'),
                  vram=memory[1] if memory else None,
                  words=json.dumps(re.findall(r'[a-zа-я0-9]+', payload.query.lower())),
                  dynamic=json.dumps(dynamic, ensure_ascii=False),
                  filters=json.dumps({key: values for key, values in payload.facets.items() if values}))
    order = {'price':'price_rub,id', 'expensive':'price_rub DESC,id',
             'name':'sort_name,id', 'newest':'observed_at DESC,id DESC'}[payload.sort]
    exact = {'CPU': 'cpu', 'GPU': 'gpu'}.get(payload.category)
    indexed = payload.hardware_id is None and exact is not None and params[exact] is not None
    index_filter = f"AND p.category=:category AND p.signature=:{exact}" if indexed else ""
    projection_join = ("offer_search_projection_v2 p INDEXED BY ix_offer_projection_model_v2 "
                       "CROSS JOIN store_offers o ON p.id=o.id" if indexed else
                       "store_offers o JOIN offer_search_projection_v2 p ON p.id=o.id")
    retail_rejected = median_rejection('retail', "(raw.condition='new' AND raw.source!='avito')", 2, .2)
    used_rejected = median_rejection('used', "(raw.condition='used')", 3, .35)
    retail_high = median_rejection('retail', "(raw.condition='new' AND raw.source!='avito')", 2, HIGH_PRICE_RATIO, '>')
    used_high = median_rejection('used', "(raw.condition='used')", 3, HIGH_PRICE_RATIO, '>')
    cte = f"""
        WITH raw AS MATERIALIZED (
            SELECT o.id,o.source,o.price_rub,o.observed_at,p.sort_name,p.specs,o.price_rub AS goods_price,
                CASE WHEN p.plain=1 THEN CASE WHEN :geo_mode='all'
                    OR (:geo_mode='delivery' AND o.source='regard') THEN 0 ELSE -1 END
                    ELSE upgradelab_offer_fee(o.attributes,o.source,:city_id,:geo_mode) END AS fee,
                o.hardware_id,o.category,o.condition,p.price_variant
            FROM {projection_join}
            LEFT JOIN catalog_products c ON c.offer_id=o.id
            WHERE {base} AND o.source!='upgradelab' AND p.plain>=0
                AND p.source IN (SELECT value FROM json_each(:sources)) {index_filter} AND p.safe AND CASE
                WHEN :hardware IS NOT NULL THEN 1
                WHEN o.category='CPU' AND :cpu IS NOT NULL THEN p.signature=:cpu
                WHEN o.category='GPU' AND :gpu IS NOT NULL THEN p.signature=:gpu
                    AND (:vram IS NULL OR :vram IN (SELECT value FROM json_each(p.gpu_memory)))
                ELSE NOT EXISTS (SELECT 1 FROM json_each(:words) w WHERE instr(p.normalized,w.value)=0)
            END AND CASE WHEN c.offer_id IS NULL THEN o.origin!='catalog_import'
                    AND o.source NOT IN (SELECT value FROM json_each(:partners))
                ELSE upgradelab_visible_product(c.payload,
                    c.source IN (SELECT value FROM json_each(:public)),
                    c.source IN (SELECT value FROM json_each(:private)))
            END
            UNION ALL
            SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]'),json_extract(value,'$[2]'),
                json_extract(value,'$[3]'),json_extract(value,'$[4]'),json_extract(value,'$[5]'),
                json_extract(value,'$[2]'),json_extract(value,'$[9]'),
                json_extract(value,'$[6]'),json_extract(value,'$[7]'),json_extract(value,'$[8]'),
                json_extract(value,'$[10]')
            FROM json_each(:dynamic)
        ),
        model_ids AS MATERIALIZED (
            SELECT DISTINCT hardware_id,price_variant FROM raw WHERE hardware_id>0 AND category IN ('CPU','GPU')
        ),
        ranks AS (
            SELECT o.hardware_id,m.price_variant,o.condition,o.price_rub,
                row_number() OVER (PARTITION BY o.hardware_id,m.price_variant,o.condition ORDER BY o.price_rub,o.id) AS pos,
                count(*) OVER (PARTITION BY o.hardware_id,m.price_variant,o.condition) AS n
            FROM model_ids m JOIN store_offers o ON o.hardware_id=m.hardware_id
            LEFT JOIN offer_search_projection_v2 p ON p.id=o.id
            LEFT JOIN hardware h ON h.id=o.hardware_id AND p.id IS NULL
            WHERE 1=1 {category_filter}
                AND (o.source='upgradelab' OR o.observed_at >= :recent
                     OR (o.origin='catalog_import' AND o.observed_at >= :preliminary))
                AND o.observed_at <= :future
                AND m.price_variant=coalesce(p.price_variant,upgradelab_price_variant(o.name,o.category))
                AND (o.condition='used' OR (o.condition='new' AND o.source!='avito'))
                AND CASE WHEN p.id IS NOT NULL THEN p.safe ELSE upgradelab_cohort_safe(
                    o.name,o.category,o.condition,o.source,o.url,o.attributes,o.price_rub,o.hardware_id,
                    h.name,h.raw_score,h.vram) END
        ),
        centres AS MATERIALIZED (
            SELECT hardware_id,price_variant,condition,n,
                max(CASE WHEN pos=n/2 THEN price_rub END) low,
                max(CASE WHEN pos=n/2+1 THEN price_rub END) mid,
                max(CASE WHEN pos=n/2+2 THEN price_rub END) high
            FROM ranks GROUP BY hardware_id,price_variant,condition,n
        ),
        accepted AS MATERIALIZED (
            SELECT raw.* FROM raw
            LEFT JOIN centres retail ON retail.hardware_id=raw.hardware_id AND retail.price_variant=raw.price_variant AND retail.condition='new'
            LEFT JOIN centres used ON used.hardware_id=raw.hardware_id AND used.price_variant=raw.price_variant AND used.condition='used'
            WHERE raw.category NOT IN ('CPU','GPU') OR NOT (
                ({retail_rejected}) OR ({used_rejected}) OR ({retail_high}) OR (raw.condition='used' AND ({used_high})))
        ),
        rated AS MATERIALIZED (
            SELECT id,source,price_rub+fee AS price_rub,observed_at,sort_name,specs,
                (SELECT json_group_array(f.key) FROM json_each(:filters) f
                WHERE NOT EXISTS (
                    SELECT 1 FROM json_each(f.value) wanted
                    JOIN json_each(raw.specs, '$.' || f.key) actual ON actual.value=wanted.value
                )) as misses
            FROM accepted raw WHERE fee>=0 AND (:minimum IS NULL OR goods_price >= :minimum)
                AND (:maximum IS NULL OR goods_price <= :maximum)
        )
    """
    def run(sql):
        return conn.exec_driver_sql(cte + sql, params)

    from collections import Counter
    counts = Counter()
    facets = {}
    page = []
    before = 0
    for kind, key, value, count in run(f"""
        , facet_counts AS (
            SELECT f.key facet,v.value value,count(*) count,
                min(printf('%020d:%020d:%06d',r.price_rub,r.id,v.key)) first_seen
            FROM rated r JOIN json_each(r.specs) f JOIN json_each(f.value) v
            WHERE r.misses='[]' OR (json_array_length(r.misses)=1 AND json_extract(r.misses,'$[0]')=f.key)
            GROUP BY f.key,v.value
        ), page_rows AS (
            SELECT id,specs,price_rub,observed_at,sort_name
            FROM rated WHERE misses='[]' ORDER BY {order} LIMIT :limit OFFSET :offset
        ), page AS (
            SELECT id,specs,row_number() OVER (ORDER BY {order}) AS page_order FROM page_rows
        )
        SELECT kind,key,value,count FROM (
            SELECT 0 kind,source key,NULL value,count(*) count,'' seq FROM rated WHERE misses='[]' GROUP BY source
            UNION ALL SELECT 1,facet,value,count,first_seen FROM facet_counts
            UNION ALL SELECT 2,id,specs,page_order,'' FROM page
            UNION ALL SELECT 3,NULL,NULL,count(*),'' FROM accepted WHERE fee IS NOT NULL
        ) ORDER BY kind,CASE WHEN kind=1 THEN key END,
            CASE WHEN kind=1 THEN -count ELSE count END,seq
    """):
        if kind == 0:
            counts[key] = count
        elif kind == 1:
            facets.setdefault(key, {})[value] = count
        elif kind == 2:
            page.append((key, value))
        else:
            before = count
    ids = [ident for ident, _ in page]
    loaded = {row.id: row for row in db.scalars(select(StoreOffer).where(StoreOffer.id.in_(ids)))} if ids else {}
    from app.services.offer_geography import costed
    return [costed(loaded[ident]) for ident in ids if ident in loaded], counts, facets, {
        ident: json.loads(specs) for ident, specs in page
    }, 0 if counts else before
