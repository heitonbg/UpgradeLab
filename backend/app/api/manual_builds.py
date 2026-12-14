from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DBSession
from app.api.account import AuthUser, persist_build
from app.db.models import Hardware, StoreOffer
from app.services.adaptive_fps import predict_adaptive_fps
from app.services.assembly_policy import psu_requirement
from app.services.automatic_builds import attrs, cpu_board_matches, memory_configuration
from app.services.builds import board_socket
from app.services.catalog_access import filter_catalog
from app.services.catalog_freshness import observation_usable
from app.services.physical_fit import physical_fit
from app.services.platform_quality import board_profile
from app.services.technical_evidence import psu_status, storage_status
from app.services.steam_storage import with_requirements

router = APIRouter(prefix='/api/assemble', tags=['calculator'])
Category = Literal['CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler', 'other']
REQUIRED = ('CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler')


class ManualPart(BaseModel):
    category: Category
    name: str = Field(min_length=1, max_length=300)
    offer_id: int | None = Field(default=None, gt=0)
    price: int | None = Field(default=None, ge=0, le=10_000_000)
    quantity: int = Field(default=1, ge=1, le=16)


class InspectionRequest(BaseModel):
    parts: list[ManualPart] = Field(max_length=32)
    game: str = Field(default='', max_length=200)
    mode: Literal['1080p_low', '1080p_high', '1440p_high', '4k_high'] = '1080p_high'
    target_fps: int | None = Field(default=None, ge=1, le=1000)
    opposite_drive: bool | None = None


@router.post('/inspect')
@with_requirements
def inspect_manual_build(payload: InspectionRequest, db: DBSession):
    ids = {part.offer_id for part in payload.parts if part.offer_id is not None}
    offers = {
        row.id: row for row in filter_catalog(db, db.scalars(select(StoreOffer).where(StoreOffer.id.in_(ids))))
    } if ids else {}
    selected = {}
    prices = []
    issues = []

    for part in payload.parts:
        offer = offers.get(part.offer_id)
        if offer is not None and offer.category != part.category:
            offer = None
        row = offer if offer is not None else SimpleNamespace(
            name=part.name, category=part.category, condition='unknown', attributes='{}', hardware_id=None)
        selected.setdefault(part.category, []).append((row, part.quantity))
        if part.offer_id is None:
            price, source = part.price, 'manual' if part.price is not None else 'unknown'
        elif offer is not None and observation_usable(offer):
            price, source = offer.price_rub, 'observed'
        else:
            price, source = None, 'unavailable_offer'
        prices.append({'unit_price': price, 'source': source, 'total': price * part.quantity if price is not None else None})

    def add_check(check):
        if check['status'] != 'compatible':
            evidence = {key: check[key] for key in ('facts', 'provenance') if key in check}
            issues.extend({'status': check['status'], 'code': code, **evidence}
                          for code in check.get('missing', [check['reason']]))

    def issue(status, code):
        issues.append({'status': status, 'code': code})

    def first(category):
        return selected.get(category, [(None, 0)])[0][0]

    for category in ('CPU', 'GPU', 'motherboard', 'psu', 'case', 'cooler'):
        entries = selected.get(category, [])
        if sum(quantity for _, quantity in entries) > 1:
            issue('incompatible', 'duplicate_' + category)

    board, case, supply, cooler = (first(category) for category in ('motherboard', 'case', 'psu', 'cooler'))
    cpu, gpu = (resolve_hardware(db, first(category), category) for category in ('CPU', 'GPU'))
    if first('CPU') and board:
        socket = attrs(board).get('socket') or board_socket(board.name)
        if not cpu or not cpu.socket or not socket:
            issue('unknown', 'cpu_board_socket')
        elif cpu.socket != socket or not cpu_board_matches(cpu, board):
            issue('incompatible', 'cpu_board_socket')
        else:
            issue('unknown', 'board_bios')

    if board and selected.get('memory'):
        board_attrs = attrs(board)
        profile = board_profile(board.name) or {}
        ram_type = board_attrs.get('ram_type') or profile.get('ram_type')
        socket = board_attrs.get('socket') or board_socket(board.name)
        ram_type = ram_type or {'AM4': 'DDR4', 'AM5': 'DDR5', 'LGA1851': 'DDR5'}.get(socket)
        modules = capacity = 0
        for row, quantity in selected['memory']:
            config = memory_configuration(row) or {}
            part_type = config.get('ram_type')
            if not ram_type or not part_type:
                issue('unknown', 'memory_type')
            elif part_type != ram_type:
                issue('incompatible', 'memory_type')
            modules += quantity * (config.get('modules') or 0)
            capacity += quantity * (config.get('capacity_gb') or 0)
        for actual, key in ((modules, 'ram_slots'), (capacity, 'max_ram_gb')):
            limit = board_attrs.get(key, profile.get('dimm_slots' if key == 'ram_slots' else key))
            if type(limit) is not int or not actual:
                issue('unknown', key)
            elif actual > limit:
                issue('incompatible', key)

    if case:
        add_check(physical_fit(board, first('GPU'), case, supply, cooler, opposite_drive=payload.opposite_drive))
    if cooler and cpu:
        sockets = attrs(cooler).get('sockets')
        # https://www.idcooling.com/product/detail?id=390&name=SE-214-XT+BASIC
        if sockets is None and (cooler.name.casefold() == 'id-cooling se-214-xt basic'
                                or cooler.name.casefold().endswith('(se-214-xt basic)')):
            sockets = ('LGA1851', 'LGA1700', 'LGA1200', 'LGA1151', 'LGA1150', 'LGA1155', 'LGA1156', 'AM5', 'AM4')
        # https://www.arctic.de/en/Freezer-36-A-RGB-White/ACFRE00125A
        if sockets is None and cooler.name.upper().endswith('(ACFRE00125A)') and cpu.socket in ('LGA1700', 'LGA1851'):
            sockets = ('LGA1700', 'LGA1851')
        if not sockets or not cpu.socket:
            issue('unknown', 'cooler_mount')
        elif cpu.socket not in sockets:
            issue('incompatible', 'cooler_mount')
    power = None
    if supply:
        power = psu_status(supply, cpu, gpu, gpu_offer=first('GPU'))
        add_check(power)
    elif cpu and gpu:
        power = {'status': 'unknown', 'reason': 'psu_missing',
                 'required_watts': psu_requirement(cpu, gpu)}
    if board:
        for drive, _ in selected.get('storage', []):
            add_check(storage_status(board, drive))

    missing = [category for category in REQUIRED if category not in selected]
    status = ('incompatible' if any(item['status'] == 'incompatible' for item in issues)
              else 'unknown' if issues or missing else 'compatible')
    prediction = None
    if payload.game and cpu and gpu:
        resolution, preset = payload.mode.split('_')
        hardware = list(db.scalars(select(Hardware).where(Hardware.type.in_(('CPU', 'GPU')))))
        prediction = predict_adaptive_fps(cpu, gpu, payload.game, {'resolution': resolution, 'preset': preset},
            cpu_catalog=[item for item in hardware if item.type == 'CPU'],
            gpu_catalog=[item for item in hardware if item.type == 'GPU'])
    fps = (prediction or {}).get('average_fps')
    return {
        'prices': prices, 'known_total': sum(item['total'] or 0 for item in prices),
        'unknown_prices': sum(item['total'] is None for item in prices),
        'compatibility': status, 'missing': missing, 'issues': list({item['code']: item for item in reversed(issues)}.values()),
        # Manual prices and catalog observations provide no purchase verification.
        'power': power, 'prediction': prediction, 'purchase_ready': False,
        'target_reached': fps >= payload.target_fps
        if payload.target_fps is not None and fps is not None and prediction.get('can_evaluate_target') else None,
    }


@router.post('/manual-save', status_code=201)
def save_manual_build(payload: InspectionRequest, db: DBSession, user: AuthUser):
    if not payload.parts:
        raise HTTPException(422, 'Добавьте детали в сборку')
    inspection = inspect_manual_build(payload, db)
    if any(price['source'] == 'unavailable_offer' for price in inspection['prices']):
        raise HTTPException(409, 'Одно из выбранных предложений больше недоступно')
    if inspection['compatibility'] == 'incompatible':
        raise HTTPException(409, {'message': 'Устраните несовместимость перед сохранением.',
                                  'issues': [issue for issue in inspection['issues']
                                             if issue['status'] == 'incompatible']})
    parts = []
    for submitted, price in zip(payload.parts, inspection['prices'], strict=True):
        row = db.get(StoreOffer, submitted.offer_id) if submitted.offer_id else None
        parts.append({'type': submitted.category, 'name': row.name if row else submitted.name,
                      'quantity': submitted.quantity, 'price': price['total'],
                      'offer_id': row.id if row else None, 'price_url': row.url if row else None,
                      'price_observed_at': row.observed_at if row else None,
                      'price_basis': 'observed' if row else 'manual'})
    result = {'status': 'draft', 'parts': parts, 'total_price': inspection['known_total'],
              'unknown_prices': inspection['unknown_prices'], 'inspection': inspection,
              'fps': (inspection['prediction'] or {}).get('average_fps')}
    return persist_build(db, user, {'scenario': 'manual', 'game': payload.game, 'mode': payload.mode,
                                    'opposite_drive': payload.opposite_drive}, result)


def resolve_hardware(db, row, category):
    if row is None:
        return None
    if row.hardware_id is not None:
        item = db.get(Hardware, row.hardware_id)
        return item if item and item.type == category else None
    from sqlalchemy import func
    matches = list(db.scalars(select(Hardware).where(Hardware.type == category,
        func.lower(Hardware.name) == row.name.strip().casefold()).limit(2)))
    return matches[0] if len(matches) == 1 else None
