import hashlib
import json
import logging
import re
import time
import requests
from pydantic import ValidationError
from app.services.network_policy import NetworkPolicyError
from app.services.source_outcomes import SourceFailure, diagnose_source, http_outcome, outcome_code, public_outcome, public_runtime_message
from urllib.parse import unquote, urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from app.core.price_time import as_utc, db_now, iso_utc, is_fresh, current_verification, OFFER_TTL, SEARCH_TTL, OBSERVATION_SKEW
from pathlib import Path
from functools import lru_cache
from types import SimpleNamespace
from sqlalchemy import select, or_, and_
from app.core.config import settings, BACKEND_DIR
from app.core.stores import PARTNER_CATALOG_SOURCES, STORES
from app.db.models import CatalogAccess, Hardware, StoreOffer, OfferSearch
from app.schemas.offers import OfferInput, LABELS
from app.services.hardware_matching import match_model
from app.services.search_projection import search_page
from app.services.store_providers import fetch, search_public, search_url
from app.services.selection_cache import read_offer_attributes
from app.services.gpu_specs import RTX_2000_ADA_SKU


def fresh(offer):
    return is_fresh(offer.observed_at, OFFER_TTL, inclusive=True, future_tolerance=OBSERVATION_SKEW)


@lru_cache(maxsize=32768)
def model_signatures(name, kind):
    text = name.lower()
    if kind == "CPU":
        pattern = (r"(\bcore\s*ultra\s*[3579]\s*[- ]?\d{3,4}[a-z0-9]*(?:\s+plus)?|"
                   r"\bcore\s*[3579](?:\s+|\s*-\s*)\d{3}[a-z0-9]*|"
                   r"\bryzen\s*[3579]\s*(?:pro\s+)?\d{4,5}[a-z0-9]*|"
                   r"\bryzen\s+threadripper\s+(?:pro\s+)?\d{4,5}[a-z0-9]*|"
                   r"i[3579][-\s]*\d{4,5}[a-z0-9]*(?:\s+cpt\b)?|fx[-\s]*\d{4}[a-z0-9]*)")
    else:
        pattern = (r"\b(rtx[\s-]*2000(?:e\b|(?:[\s-]+ada\b(?:[\s-]+generation\b)?"
                   r"(?:[\s-]+(?:embedded|laptop|mobile)\b)?)?)\b|"
                   r"rtx[\s-]*(?:4090|5090)[\s-]*d(?:[\s-]*v2)?\b|rx[\s-]*\d{4}[\s-]*gre\b|"
                   r"rx[\s-]*5[0-9]{2}x\b|"
                   r"(?:rtx|gtx|gts|gt|rx)[\s-]*\d{3,4}(?!\d)(?:[\s-]*(?:ti[\s-]*super|ti|super|xtx|xt)\b)?|"
                   r"(?:rx[\s-]*)?vega[\s-]*(?:56|64)\b|arc[\s-]*[ab]\d{3}\b)")
    signatures = {re.sub(r"[^a-z0-9]", "", match).replace('rxvega', 'vega')
                  for match in re.findall(pattern, text)}
    if kind == 'GPU':
        signatures = {re.sub(r'^rtx2000adageneration', 'rtx2000ada', value) for value in signatures}
        if 'rtx2000ada' in signatures:
            signatures.remove('rtx2000ada')
            signatures.add('rtx2000')
        if re.search(rf'(?<![\w-]){RTX_2000_ADA_SKU}(?![\w-])', text):
            signatures.add('rtx2000')
    return frozenset(signatures)


def signature(name, kind):
    signatures = model_signatures(name, kind)
    return next(iter(signatures)) if len(signatures) == 1 else None


def consistent_hardware_title(title, model, kind):
    stated = model_signatures(title, kind)
    canonical = model_signatures(getattr(model, 'name', ''), kind)
    if len(stated) > 1 or stated and canonical and stated != canonical:
        return False
    if kind == 'GPU':
        embedded_title = bool(re.search(r'\bembedded\b', title, re.I))
        embedded_model = bool(re.search(r'\bembedded\b', getattr(model, 'name', ''), re.I))
        if embedded_title != embedded_model:
            return False
        capacities = {int(value) for value in re.findall(r'\b(\d+)\s*(?:GB|ГБ)\b', title, re.I)}
        vram = getattr(model, 'vram', None)
        if len(capacities) > 1 or capacities and vram and capacities != {vram}:
            return False
    return True


def offer_model_signatures(row):
    path = re.sub(r'[_-]', ' ', unquote(urlsplit(getattr(row, 'url', '')).path))
    return model_signatures(row.name, row.category) | model_signatures(path, row.category)


@lru_cache(maxsize=8192)
def component_listing(name):
    # Store search often returns entire PCs, notebooks and accessories alongside
    # a GPU. Those must not acquire the GPU's performance score or price.
    if re.match(r'^\s*процессор\s+', name, re.I):
        name = re.sub(r'\(\s*без\s+кулера\s*\)\s*$', '', name, flags=re.I)
    return not re.search(r"компьютер|системный блок|пэвм|ноутбук|моноблок|комплект|материнск|кулер|вентилятор|водоблок|радиатор|кабель|крепление|\bbundle\b|\bwaterblock\b|\blaptop\b|\bnotebook\b|\bssd\s*\d|\bwindows\b|\bfreedos\b|\bloq\b|\bkbd\b", name, re.I)


def match_offer(hardware, row):
    if not component_listing(row.name) or len(offer_model_signatures(row)) > 1:
        return None
    candidates = [h for h in hardware if h.type == row.category]
    if row.model_name:
        sig_title, sig_model = signature(row.name, row.category), signature(row.model_name, row.category)
        if sig_title and sig_model and sig_title != sig_model:
            return None
        match = match_model(candidates, row.model_name)
        memory = re.search(r"\b(\d+)\s*(?:gb|гб)\b", row.name, re.I)
        if match and row.category == "GPU" and memory and match.vram != int(memory.group(1)):
            return None
        return match if match and consistent_hardware_title(row.name, match, row.category) else None
    exact = match_model(candidates, row.name)
    if exact:
        return exact if consistent_hardware_title(row.name, exact, row.category) else None
    sig = signature(row.name, row.category)
    if not sig:
        return None
    if row.category == "GPU" and re.search(r"laptop|mobile|max-q|ноутбук", row.name, re.I):
        return None
    matches = [h for h in candidates if signature(h.name, row.category) == sig]
    memory = re.search(r"\b(\d+)\s*(?:gb|гб)\b", row.name, re.I)
    if memory and row.category == "GPU":
        matches = [h for h in matches if h.vram == int(memory.group(1))]
    return matches[0] if len(matches) == 1 and consistent_hardware_title(row.name, matches[0], row.category) else None


@lru_cache(maxsize=16384)
def title_category(name):
    """Explicit product titles keep related goods out of the requested category."""
    patterns = (
        ('motherboard', r'^\s*(?:материнская\s+плата|motherboard)\b'),
        ('memory', r'^\s*(?:оперативная\s+память|модуль\s+памяти|память\s+(?:DIMM|DDR))\b'),
        ('storage', r'^\s*(?:накопитель|SSD\b|твердотельный\s+накопитель)'),
        ('psu', r'^\s*блок\s+питания\b'), ('case', r'^\s*(?:игровой\s+)?корпус\b'),
        ('cooler', r'^\s*(?:кулер|охлаждение\s+процессора)\b'),
        ('CPU', r'^\s*процессор\b'), ('GPU', r'^\s*видеокарта\b'),
    )
    for category, pattern in patterns:
        if re.search(pattern, name, re.I):
            return category
    cpu, gpu = model_signatures(name, 'CPU'), model_signatures(name, 'GPU')
    return 'CPU' if cpu and not gpu else 'GPU' if gpu and not cpu else None


def upsert(db, rows, origin, commit=True):
    hardware = list(db.scalars(select(Hardware)))
    count = 0
    for row in rows:
        if not isinstance(row, OfferInput):
            row = OfferInput.model_validate(row)
        category = title_category(row.name)
        if category and category != row.category:
            continue
        existing = db.scalar(select(StoreOffer).where(StoreOffer.url == row.url))
        if (existing and is_fresh(existing.observed_at, timedelta.max, inclusive=True, future_tolerance=OBSERVATION_SKEW)
                and as_utc(existing.observed_at) > as_utc(row.observed_at)):
            continue
        repairing = bool(existing and existing.category != row.category and category == row.category
            and title_category(existing.name) == row.category and existing.origin in ('public_page', 'browser_page'))
        if existing and (existing.source != row.source or existing.category != row.category and not repairing):
            continue
        if not row.available:
            if existing:
                db.delete(existing)
            continue
        incoming_page_check = origin in ('product_page', 'browser_page') and current_verification(row.attributes.get('price_verification', {})) is not None
        if existing and origin != 'feed' and not incoming_page_check and not repairing:
            from app.services.price_verification import recent_check
            verification = json.loads(existing.attributes).get('price_verification', {})
            if recent_check(verification):
                continue  # A search snippet must not overwrite a recent page check.
        matched = match_offer(hardware, row) if row.category in ("CPU", "GPU") else None
        offer = existing or StoreOffer(url=row.url)
        for key in ("source", "name", "category", "price_rub", "condition", "observed_at"):
            setattr(offer, key, getattr(row, key))
        offer.hardware_id = matched.id if matched else None
        offer.origin = origin
        offer.attributes = json.dumps(row.attributes, ensure_ascii=False)
        db.add(offer)
        count += 1
    if commit:
        db.commit()
    else:
        db.flush()
    return count


def load_offer_file(db, filename=None):
    filename = filename or settings.offers_feed_file
    if not filename:
        return 0
    path = Path(filename)
    if not path.is_absolute():
        path = BACKEND_DIR / path
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = [OfferInput.model_validate(row) for row in data["offers"]]
    return upsert(db, rows, "feed")


def offer_evidence(row):
    from app.services.offer_geography import geo_details
    from app.services.catalog_freshness import catalog_price_state
    catalog = catalog_price_state(row.observed_at) if row.origin == 'catalog_import' else {}
    return {**catalog, 'seller_type':'private' if row.source=='upgradelab' else 'store',
        'offer_type':'seller' if row.source=='upgradelab' else 'catalog' if row.origin=='catalog_import' else 'store',
        'price_trust':'seller_declared' if row.source=='upgradelab' else 'catalog_import' if row.origin=='catalog_import' else 'verified' if current_verification(json.loads(row.attributes).get('price_verification',{})) and fresh(row) else 'unconfirmed',
        'geography':geo_details(row),'technical_assessment':json.loads(row.attributes).get('technical_assessment'),
        'optimizer_eligible':json.loads(row.attributes).get('optimizer_eligible',True),'listing_fingerprint':json.loads(row.attributes).get('listing_fingerprint')}


def public_offer(row):
    verification = json.loads(row.attributes).get('price_verification', {})
    checked = current_verification(verification) if fresh(row) and row.source!='upgradelab' else None
    return {"id": row.id, "catalog_product_id": json.loads(row.attributes).get("catalog_import",{}).get("product_key"), "source": row.source, "source_label": "Справочная оценка" if row.source=="reference" else LABELS[row.source], "name": row.name,
            "category": row.category, "price_rub": json.loads(row.attributes).get("_costed_goods_price",row.price_rub),
            "total_known_cost_rub":row.price_rub, **offer_evidence(row), "url": row.url, "condition": row.condition,
            "observed_at": as_utc(row.observed_at), "origin": row.origin,
            "hardware_id": row.hardware_id, "attributes": json.loads(row.attributes),
            "availability": json.loads(row.attributes).get("catalog_import", {}).get("availability", "unknown") if row.origin == "catalog_import" else "unknown",
            "availability_warning": json.loads(row.attributes).get("catalog_import", {}).get("availability_warning") if row.origin == "catalog_import" else None,
            "price_verified_at": checked,
            "price_status": "seller_declared" if row.source=="upgradelab" else "catalog_import" if row.origin == "catalog_import" else None,
            "price_note": "Цена по прайс-листу; актуальность страницы не подтверждена" if row.origin == "catalog_import" else None}


def usable_offer_attributes(attributes, include_unavailable=False):
    from app.services.price_verification import recent_check

    verification = read_offer_attributes(attributes).get('price_verification', {})
    message = str(verification.get('message', ''))
    if re.search(r'не соответствует выбранной|модель.*не соответствует|outofstock|soldout|нет в наличии', message, re.I):
        return False
    return (include_unavailable or verification.get('status') != 'unavailable'
            or not recent_check(verification, 10))


_local_snapshot = ContextVar('local_assembly_offers', default=None)


@contextmanager
def local_assembly_snapshot(db):
    """Keep local catalog reads consistent within one selection request."""
    from app.services.internal_offers import sync_internal

    if sync_internal(db):
        db.commit()
    token = _local_snapshot.set((db, {}))
    try:
        yield
    finally:
        _local_snapshot.reset(token)


def has_local_assembly_snapshot(db):
    state = _local_snapshot.get()
    return state is not None and state[0] is db


def selection_offer(db, offer_id):
    """Resolve the original goods record from the request snapshot."""
    if not offer_id:
        return None
    state = _local_snapshot.get()
    if state is not None and state[0] is db:
        row = state[1].get('offer_ids', {}).get(offer_id)
        if row is not None:
            return row
    return db.get(StoreOffer, offer_id)


def assembly_hardware(db):
    """Share the hardware catalog with the local inventory across both budgets."""
    state = _local_snapshot.get()
    if state is None or state[0] is not db:
        return tuple(db.scalars(select(Hardware)))
    cache = state[1]
    if 'hardware' not in cache:
        cache['hardware'] = tuple(db.scalars(select(Hardware)))
    return cache['hardware']


def available_offers(db, sources=None, category=None, include_unavailable=False,include_ineligible=False, *, browse=False, internal_synced=False, search_payload=None, selection_filter=None, check_anomalies=True):
    from app.services.planning_prices import scoped_inventory
    inventory=scoped_inventory()
    if inventory is not None:
        rows = [r for r in inventory if (category is None or r.category==category) and (r.source=='reference' or sources is None or r.source in sources)]
        return _matching_search_rows(rows, search_payload) if search_payload is not None else rows
    state = _local_snapshot.get()
    if (state is not None and state[0] is db and sources is not None and category is None
            and not browse and not include_ineligible and search_payload is None
            and selection_filter is None and check_anomalies):
        from app.services.offer_geography import query_scope

        scope = query_scope()
        key = (tuple(sorted(set(sources))), *(getattr(scope, field, None) for field in
                ('condition', 'geo_mode', 'city_id', 'max_price', 'catalog_only')))
        cache = state[1]
        if key not in cache:
            observed = _load_available_offers(db, sources, None, True, False, internal_synced=True, snapshot=True)
            verified = tuple(row for row in observed if usable_offer_attributes(row.attributes))
            cache[key] = (tuple(observed), verified)
        return list(cache[key][0 if include_unavailable else 1])
    return _load_available_offers(db, sources, category, include_unavailable, include_ineligible,
                                  browse=browse, internal_synced=internal_synced, search_payload=search_payload,
                                  selection_filter=selection_filter, check_anomalies=check_anomalies)


def _load_available_offers(db, sources, category, include_unavailable, include_ineligible, *,
                           browse=False, internal_synced=False, search_payload=None,
                           selection_filter=None, check_anomalies=True, snapshot=False):
    from app.services.internal_offers import sync_internal
    if not internal_synced:
        sync_internal(db, browse=browse)
    now = db_now()
    query = select(StoreOffer).where(or_(StoreOffer.source == "upgradelab" if browse else False,
                                         StoreOffer.observed_at >= now - OFFER_TTL,
                                         and_(StoreOffer.origin == "catalog_import",
                                              StoreOffer.observed_at >= now - timedelta(hours=settings.catalog_preliminary_hours))),
                                     StoreOffer.observed_at <= now + OBSERVATION_SKEW)
    if category:
        query = query.where(StoreOffer.category == category)
    if search_payload is not None and search_payload.hardware_id is not None:
        # Safety peers share this same hardware ID, including other sources.
        query = query.where(StoreOffer.hardware_id == search_payload.hardware_id)
    selected_query = query if sources is None else query.where(StoreOffer.source.in_(sources))
    if selection_filter is not None:
        selected_query = selected_query.where(selection_filter)
    def load(statement):
        if snapshot:
            columns = statement.with_only_columns(*StoreOffer.__table__.c)
            return (SimpleNamespace(**row) for row in db.execute(columns).mappings())
        return db.scalars(statement)

    rows = list(load(selected_query.order_by(StoreOffer.price_rub, StoreOffer.id)))
    if not rows:
        return []
    if sources is not None and check_anomalies:
        # Safety compares linked CPU/GPU prices against other stores as well.
        if any(row.hardware_id is not None and row.category in ('CPU', 'GPU') for row in rows):
            peer_ids = selected_query.with_only_columns(StoreOffer.hardware_id).where(
                StoreOffer.category.in_(('CPU', 'GPU')), StoreOffer.hardware_id.is_not(None))
            rows.extend(load(query.where(StoreOffer.source.not_in(sources),
                                               StoreOffer.hardware_id.in_(peer_ids))))
    from app.services.offer_safety import safe_offers
    hardware_ids = sorted({row.hardware_id for row in rows if row.hardware_id is not None})
    hardware = {}
    for start in range(0, len(hardware_ids), 500):
        batch = hardware_ids[start:start + 500]
        hardware.update((h.id, h) for h in db.scalars(select(Hardware).where(Hardware.id.in_(batch))))
    rows = safe_offers(rows, hardware, check_anomalies=check_anomalies)
    if sources is not None:
        rows = [row for row in rows if row.source in sources]
    # Model matching is independent of price, permissions and shipping. Keep
    # cross-store safety above it so the peer set used for anomaly checks stays intact.
    if search_payload is not None:
        rows = _matching_search_rows(rows, search_payload)
    rows = [row for row in rows if usable_offer_attributes(row.attributes, include_unavailable)]
    from app.services.catalog_access import filter_catalog
    from app.services.offer_geography import filter_geography,costed
    selected=filter_catalog(db, rows, browse=browse)
    if not include_ineligible:selected=[row for row in selected if read_offer_attributes(row.attributes).get('optimizer_eligible',True)]
    selected = filter_geography(selected)
    if snapshot:
        _local_snapshot.get()[1].setdefault('offer_ids', {}).update((row.id, row) for row in selected)
    return sorted((costed(row) for row in selected),key=lambda row:(row.price_rub,row.id))


def public_catalog_lookup(payload):
    return payload.catalog_only or payload._catalog_only or (payload.method == 'http' and set(payload.sources) <= {'regard', 'upgradelab'})


def search_key(payload, *, catalog_only=None):
    if catalog_only is None:
        catalog_only = public_catalog_lookup(payload)
    return hashlib.sha256(json.dumps(['public-v4', catalog_only, payload.query.lower(), payload.category,
        sorted(payload.sources), payload.method, settings.offers_browser_search_engine,payload.city_id,payload.geo_mode,payload.max_price,payload.limit]).encode()).hexdigest()


@diagnose_source
def collect_source(source, payload, deadline, feeds, tokens):
    """Network work only; worker threads must never share a database session."""
    if source=='upgradelab':
        return source, [], 'internal', 'Объявления биржи получены из локальной базы', {'attempted':False,'outcome':'not_tested'}
    if source=='avito':
        return source, [], 'disabled', 'Автоматический сбор Avito отключён после отказа в доступе', {
            'attempted':False,'outcome':'access_not_permitted'}
    if payload.catalog_only or (source in STORES and 'search' not in STORES[source]):
        return source, [], 'catalog_import', 'Используются импортированные цены', {
            'attempted':False,'outcome':'not_tested'}
    from app.services.source_permissions import network_allowed
    if not network_allowed(source):
        return source, [], 'disabled', 'Сетевой доступ к источнику не разрешён владельцем проекта', {'attempted':False,'outcome':'access_not_permitted'}
    if payload._catalog_only or source in payload._catalog_sources:
        return source, [], 'catalog_import', 'Используются цены по импортированному прайс-листу; онлайн-сверка не выполнялась', {
            'attempted':False,'outcome':'not_tested'}
    if time.monotonic() >= deadline:
        return source, [], 'timeout', 'Источник не проверен: общий лимит времени поиска исчерпан', {'attempted': False}
    try:
        from app.services.search_time import remaining
        remaining(deadline, 5)
        if payload.method == 'web':
            from app.services.public_discovery import discover_public_offers
            rows, details = discover_public_offers(source, payload.query, payload.category, deadline)
            return source, rows, 'product_page' if rows else 'unavailable', (
                f"HTTP-поиск: подтверждено цен {len(rows)}" if rows else details['error']), details
        if payload.method != 'http':
            from app.services.browser_offers import search_browser
            rows, details = search_browser(source, payload.query, payload.category,
                payload.method == 'discovery', deadline=deadline)
            message = details.get('error') or (f"Браузер: найдено предложений {details.get('found', len(rows))}; "
                f"подтверждено {details['verified']}; найдено ссылок {details['discovered']}")
            return source, rows, 'browser_page' if rows else 'unavailable', message, details
        if source in feeds:
            body = json.loads(fetch(feeds[source], {'query': payload.query, 'category': payload.category},
                                    tokens.get(source), deadline=deadline))
            rows = [OfferInput.model_validate(row) for row in body['offers']]
            rows = [row for row in rows if row.source == source and row.category == payload.category]
            return source, rows, 'feed', 'Выгрузка источника получена', {}
        if settings.offers_live_search:
            return source, search_public(source, payload.query, payload.category, deadline=deadline), 'public_page', 'Публичная страница получена', {}
        return source, [], 'disabled', 'Прямой поиск отключён; используются сохранённые предложения', {'attempted':False}
    except SourceFailure as error:
        return source, [], 'unavailable', str(error), {'outcome':error.outcome,
            'http_status':error.http_status,'attempted':error.attempted}
    except (json.JSONDecodeError, ValidationError, KeyError, TypeError):
        return source, [], 'unavailable', 'Источник отдал данные неверного формата; предложения не добавлены', {'outcome':'parse_error'}
    except (TimeoutError, requests.Timeout):
        return source, [], 'timeout', 'Площадка не ответила за отведённое время', {'outcome':'timeout'}
    except requests.HTTPError as error:
        code = error.response.status_code if error.response is not None else 'unknown'
        return source, [], 'unavailable', f'Площадка вернула HTTP {code}', {'outcome':http_outcome(code),'http_status':code if isinstance(code,int) else None}
    except (requests.ConnectionError, OSError):
        return source, [], 'unavailable', 'Не удалось установить соединение с источником', {'outcome':'network_error'}
    except NetworkPolicyError as error:
        return source, [], 'unavailable', str(error)[:300], {'outcome':getattr(error,'outcome','network_error')}
    except RuntimeError as error:
        return source, [], 'unavailable', public_runtime_message(error), {}
    except Exception:
        return source, [], 'unavailable', 'Источник не отдал читаемые предложения: ограничение доступа, ошибка или изменившаяся разметка', {}


def persist_search(db, payload, responses, commit=True, *, key=None):
    statuses = []
    checked = db_now()
    for source, rows, origin, message, details in responses:
        if rows:
            upsert(db, rows, origin, commit=False)
        statuses.append({'source': source, 'label': LABELS[source], 'status': origin,
            'attempted': details.get('attempted', True),
            'method': payload.method, 'message': message, 'checked_at': iso_utc(checked),
            'outcome': details.get('outcome') or outcome_code(origin,result_count=len(rows)),
            'elapsed_ms': details.get('elapsed_ms'), 'result_count':len(rows),
            'http_status': details.get('http_status'),
            'search_url': search_url(source, payload.query), 'discovered_urls': details.get('links', []),
            'search_engines': details.get('search_engines', [])})
    key = key or search_key(payload)
    previous = db.get(OfferSearch, key) or OfferSearch(key=key)
    previous.checked_at = checked
    if any(item['status'] == 'timeout' for item in statuses):
        previous.checked_at -= timedelta(minutes=9, seconds=30)
    previous.statuses = json.dumps(statuses, ensure_ascii=False)
    db.add(previous)
    if commit:
        db.commit()
    else:
        db.flush()
    return previous, statuses


def internal_outcomes(db,payload,statuses):
    if not any(item['source']=='upgradelab' for item in statuses):return statuses
    from app.services.offer_geography import offer_scope
    with offer_scope(payload):rows=available_offers(db,['upgradelab'],payload.category)
    if payload.hardware_id:rows=[r for r in rows if r.hardware_id==payload.hardware_id]
    else:
        sig=signature(payload.query,payload.category) if payload.category in ('CPU','GPU') else None
        if sig:rows=[r for r in rows if signature(r.name,payload.category)==sig]
        else:rows=[r for r in rows if all(w in r.name.casefold() for w in re.findall(r'[a-zа-я0-9]+',payload.query.casefold()))]
    for item in statuses:
        if item['source']=='upgradelab':item.update(result_count=len(rows),attempted=False,outcome='success' if rows else 'no_results')
    return statuses


def batch_search_offers(db, payloads, source_first=False, priority_queries=()):
    """Cover missing PC categories concurrently; persist all results serially."""
    feeds, tokens = json.loads(settings.offers_feed_urls), json.loads(settings.offers_feed_tokens)
    from app.services.catalog_access import restricted_catalog_sources
    restricted = restricted_catalog_sources(db)
    pending, results, jobs = {}, [], []
    for payload in payloads:
        payload._catalog_sources = restricted
        if payload.method != 'http':
            raise ValueError('Пакетный поиск поддерживает только публичные HTTP-страницы')
        key = search_key(payload, catalog_only=payload._catalog_only)
        if key in pending:
            continue
        previous = db.get(OfferSearch, key)
        if previous and is_fresh(previous.checked_at, SEARCH_TTL, inclusive=True):
            cached_statuses=internal_outcomes(db,payload,json.loads(previous.statuses))
            results.append({'category': payload.category, 'query': payload.query, 'sources': cached_statuses,
                            'source_outcomes':[public_outcome(item,cached=True) for item in cached_statuses]})
            continue
        pending[key] = (payload, [])
        jobs.extend((key, source, payload) for source in dict.fromkeys(payload.sources))
    if source_first:
        # Cover every model on the priority stores before slower fallback stores.
        jobs.sort(key=lambda job: (job[2].query not in priority_queries, job[2].sources.index(job[1])))
    def collect(job):
        key, source, payload = job
        deadline = payload._deadline or time.monotonic()+30
        if payload._source_timeout:
            deadline = min(deadline, time.monotonic()+payload._source_timeout)
        return key, collect_source(source, payload, deadline, feeds, tokens)
    with ThreadPoolExecutor(max_workers=settings.offers_http_workers) as pool:
        for key, response in pool.map(collect, jobs):
            pending[key][1].append(response)
    for key, (payload, responses) in pending.items():
        _, statuses = persist_search(db, payload, responses, commit=False, key=key)
        statuses=internal_outcomes(db,payload,statuses)
        results.append({'category': payload.category, 'query': payload.query, 'sources': statuses,
                        'source_outcomes':[public_outcome(item) for item in statuses]})
    if pending:
        db.commit()
    return results


def search_offers(db, payload):
    from app.services.offer_geography import offer_scope
    from app.services.internal_offers import sync_internal
    # Public two-source search uses local rows. collect_source still checks network
    # permissions, and available_offers applies catalog display rights to every row.
    started = time.perf_counter()
    payload._catalog_only = public_catalog_lookup(payload)
    if sync_internal(db, browse=True):
        db.commit()
    with offer_scope(payload):
        result = _search_offers(db, payload)
    elapsed = (time.perf_counter() - started) * 1000
    if settings.offers_search_slow_ms and elapsed >= settings.offers_search_slow_ms:
        logging.getLogger(__name__).info(
            'offer_search duration_ms=%.1f source_count=%d matched=%d page_size=%d catalog_only=%s',
            elapsed, len(payload.sources), result['diagnostics']['matched'], len(result['offers']),
            payload.catalog_only)
    return result


def _matching_search_rows(rows, payload):
    if payload.category is None:
        grouped = {}
        for row in rows:
            grouped.setdefault(row.category, []).append(row)
        matching_ids = {row.id for category, group in grouped.items()
                        for row in _matching_search_rows(group, payload.model_copy(update={'category': category}))}
        return [row for row in rows if row.id in matching_ids]
    if payload.category in ("CPU", "GPU"):
        rows = [row for row in rows if component_listing(row.name)]
    if payload.hardware_id:
        rows = [r for r in rows if r.hardware_id == payload.hardware_id]
    else:
        query = re.sub(r'(?i)\b(rtx|gtx|rx|arc|ryzen)[\s-]*(?=\d)', r'\1 ', payload.query)
        query_signature = signature(query, payload.category) if payload.category in ("CPU", "GPU") else None
        if query_signature:
            rows = [row for row in rows if signature(row.name, payload.category) == query_signature]
            memory=re.search(r'\b(\d+)\s*(?:gb|гб)\b',payload.query,re.I)
            if memory and payload.category=='GPU':
                rows=[row for row in rows if re.search(r'\b'+memory[1]+r'\s*(?:gb|гб)\b',row.name,re.I)]
        else:
            words = re.findall(r"[a-zа-я0-9]+", payload.query.lower())
            rows = [r for r in rows if all(word in r.name.lower() for word in words)]
    return rows


def _search_offers(db, payload):
    from app.services.catalog_access import restricted_catalog_sources, validated_rights
    payload._catalog_sources = restricted_catalog_sources(db)
    search_cached = False
    checked_at = db_now()
    if payload.catalog_only:
        statuses = [{'source': source, 'label': LABELS[source], 'status': 'catalog_import',
                     'message': 'Используются локальные предложения', 'attempted': False,
                     'outcome': 'not_tested'} for source in dict.fromkeys(payload.sources)]
    else:
        deadline = payload._deadline or time.monotonic() + 45
        feeds, tokens = json.loads(settings.offers_feed_urls), json.loads(settings.offers_feed_tokens)
        previous = db.get(OfferSearch, search_key(payload))
        statuses = json.loads(previous.statuses) if previous else []
        search_cached = previous is not None and is_fresh(previous.checked_at, SEARCH_TTL, inclusive=True)
        if not search_cached:
            with ThreadPoolExecutor(max_workers=settings.offers_http_workers) as pool:
                responses = list(pool.map(lambda source: collect_source(source, payload, deadline, feeds, tokens),
                                          dict.fromkeys(payload.sources)))
            previous, statuses = persist_search(db, payload, responses)
        checked_at = previous.checked_at
    projected = search_page(db, payload)
    if projected is None:
        page, source_counts, facets, specs_by_id, filtered_matches = legacy_search_page(db, payload)
    else:
        page, source_counts, facets, specs_by_id, filtered_matches = projected
    for status in statuses:
        if status['source']=='upgradelab':
            count=source_counts['upgradelab']
            status.update(result_count=count,outcome='success' if count else 'no_results',attempted=False)
    candidates = [{"source": status["source"], "source_label": status["label"], "name": payload.query, "url": url}
                  for status in statuses for url in status.get("discovered_urls", [])]
    unavailable = [item['source'] for item in statuses if item['status'] in ('unavailable', 'timeout', 'disabled')]
    offers = [public_offer(row) for row in page]
    if payload.catalog_only:
        for offer in offers:
            offer['catalog_specs'] = specs_by_id[offer['id']]
    confirmed_prices = sum(offer['price_trust'] == 'verified' for offer in offers)
    from app.services.catalog_freshness import catalog_source_state
    catalog_states = set()
    for status in statuses:
        source = status['source']
        count = source_counts[source]
        status['matched_count'] = count
        if source == 'regard' or payload.catalog_only and source in PARTNER_CATALOG_SOURCES:
            if count:
                status['catalog_result'] = 'matches'
                continue
            state = catalog_source_state(db, source)['status']
            status['catalog_result'] = {
                'not_imported': 'catalog_empty', 'empty': 'catalog_empty',
                'not_authorized': 'catalog_restricted', 'historical': 'catalog_historical',
            }.get(state, 'no_matches')
            catalog_states.add(status['catalog_result'])
    reason = ('matches' if offers else 'filtered' if filtered_matches else
              'no_matches' if 'no_matches' in catalog_states else
              'catalog_historical' if 'catalog_historical' in catalog_states else
              'catalog_restricted' if 'catalog_restricted' in catalog_states else
              'catalog_empty' if 'catalog_empty' in catalog_states else
              'source_unavailable' if unavailable else 'no_matches')
    return {"offers": offers, "sources": statuses, "candidates": candidates, "facets": facets,
            "diagnostics": {"reason": reason, "matched": sum(source_counts.values()), "excluded_by_filters": filtered_matches,
                            "confirmed_prices_shown": confirmed_prices},
            "source_outcomes": [public_outcome(item,cached=search_cached) for item in statuses],
            "search_cached": search_cached, "unavailable_sources": unavailable,
            "partial_result": bool(source_counts and unavailable),
            "checked_at": as_utc(checked_at),
            "note": "Предложения для подбора хранятся до 24 часов с даты наблюдения; это не гарантия актуальности цены. Подтверждение страницы действительно менее 15 минут. Обмен, выкуп, неисправные товары и подозрительно низкие цены исключаются эвристическим фильтром; он не гарантирует добросовестность продавца. Условия доставки, регион и скидки проверьте на площадке."}


def legacy_search_page(db, payload):
    from collections import Counter
    rows = available_offers(db, payload.sources, payload.category,include_ineligible=True,browse=True,
                            internal_synced=True,search_payload=payload)
    facets, specs_by_id = {}, {}
    before_facets = len(rows)
    if payload.catalog_only:
        from app.services.catalog_facets import catalog_entries, filter_catalog_entries
        entries = catalog_entries(db, rows)
        rows, facets = filter_catalog_entries(entries, payload.facets, payload.min_price)
        specs_by_id = {row.id: specs for row, specs in entries}
    filtered_matches = 0
    if not rows and (payload.geo_mode != 'all' or payload.max_price is not None):
        from app.services.offer_geography import offer_scope
        relaxed = payload.model_copy(update={'geo_mode':'all','city_id':None,'max_price':None})
        with offer_scope(relaxed):
            unfiltered = available_offers(db, payload.sources, payload.category, include_ineligible=True, browse=True,
                                          internal_synced=True, search_payload=payload)
        filtered_matches = len(unfiltered)
    if not rows:
        filtered_matches = max(filtered_matches, before_facets)
    if payload.sort == 'newest':
        rows.sort(key=lambda row: (row.observed_at, row.id), reverse=True)
    elif payload.sort == 'expensive':
        rows.sort(key=lambda row: (-row.price_rub, row.id))
    elif payload.sort == 'name':
        rows.sort(key=lambda row: (row.name.casefold(), row.id))
    elif payload.catalog_only:
        rows.sort(key=lambda row: (getattr(row, 'total_known_cost_rub', None) or row.price_rub, row.id))
    return (rows[payload.offset:payload.offset + payload.limit],
            Counter(row.source for row in rows), facets, specs_by_id, filtered_matches)
