from app.services.steam_storage import with_requirements
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from app.api.deps import DBSession
from app.crud import hardware as hw_crud
from app.db.models import Hardware, HardwarePrice, StoreOffer
from app.schemas.calculate import CalculateRequest, CalculateResponse
from app.services import calculator
from app.services.performance import fps_outlook, CS2_CPU_SOURCE
from app.services.fps_engine_v4 import comparable_pair_measurements
from app.services.prices import public_price
from app.services.upgrade_prices import upgrade_price_map, internal_resale_estimates, refresh_upgrade_prices, upgrade_search_summary
from app.services.upgrade_platforms import nearby_budget_shortfall, platform_choices
from dataclasses import replace
from datetime import timedelta
from app.core.price_time import is_fresh

router = APIRouter(prefix="/api", tags=["calculator"])

from app.services.builds import BuildRequest, assemble, desktop_gpu


from typing import Literal
from pydantic import Field


class WorkUpgradeRequest(CalculateRequest):
    game: str = ""
    purpose: Literal["programming", "graphics", "editing"]
    task_description: str = Field(default="", max_length=1000)


@router.post("/calculate/work")
def calculate_work_upgrade(payload: WorkUpgradeRequest, db: DBSession):
    from app.services.offer_geography import offer_scope
    from app.services.prices import price_map

    cpu, gpu = (db.get(Hardware, item_id) for item_id in (payload.cpu_id, payload.gpu_id))
    if not cpu or cpu.type != 'CPU' or not gpu or gpu.type != 'GPU':
        raise HTTPException(400, 'Выберите процессор и видеокарту.')
    with offer_scope(payload):
        prices = price_map(db, payload.price_sources)
    available = {item_id: public_price(quote) for item_id, quote in prices.items()
                 if payload.budget is None or quote.price_rub <= payload.budget}
    options = []
    for current in (cpu, gpu):
        if current.raw_score <= 0:
            continue
        candidates = [item for item in db.scalars(select(Hardware).where(
            Hardware.type == current.type, Hardware.raw_score > current.raw_score))
            if item.id in available and available[item.id].get('is_purchase_quote')
            and (bool(cpu.socket) and item.socket == cpu.socket if current.type == 'CPU' else desktop_gpu(item.name))]
        if candidates:
            best = max(candidates, key=lambda item: (item.raw_score, -prices[item.id].price_rub))
            quote = available[best.id]
            options.append({'type': current.type, 'name': best.name, 'price': prices[best.id].price_rub,
                            'price_source': quote['price_source'],
                            'gain_percent': round(100 * (best.raw_score / current.raw_score - 1))})
    from app.services.workload_rules import detect_workloads

    detected = detect_workloads(payload.task_description)
    if payload.purpose in ('graphics', 'editing') or any(rule.gpu_priority for rule in detected):
        options.sort(key=lambda item: item['type'] != 'GPU')
    capacity = payload.ram_manual.capacity_gb if payload.ram_manual else None
    memory_floor = max((rule.ram_gb for rule in detected), default=0)
    memory_hint = None
    if capacity is not None and capacity < memory_floor:
        memory_hint = f'Для указанных задач стоит сравнить конфигурацию с {memory_floor} ГБ памяти.'
    return {'options': options, 'memory_hint': memory_hint,
            'detected_workloads': [rule.label for rule in detected]}


def _direct_calculation(operation, payload, db):
    from app.services.search_jobs import compute_slot

    if not compute_slot.acquire(blocking=False):
        raise HTTPException(429, 'Другой подбор уже рассчитывается. Повторите запрос позже.',
                            headers={'Retry-After': '5'})
    try:
        return operation(payload, db)
    finally:
        compute_slot.release()


@router.post("/assemble")
def post_assemble(payload: BuildRequest, db: DBSession):
    return _direct_calculation(assemble, payload, db)


@router.post("/calculate", response_model=CalculateResponse)
def calculate_direct(payload: CalculateRequest, db: DBSession):
    return _direct_calculation(post_calculate, payload, db)


def post_calculate(payload: CalculateRequest, db: DBSession):
    from app.services.offer_geography import offer_scope
    from app.services.internal_offers import sync_internal
    if sync_internal(db):db.commit()
    with offer_scope(payload):
        result = _post_calculate(payload,db)
        if payload.budget is None and not (payload.selected_upgrade_id or payload.selected_platform):
            _apply_unlimited_ranking(result)
        from app.services.recommendation_details import explain
        from app.services.partial_budget import local_planning_reserve
        from app.services.offer_geography import delivery_reference_scope
        from app.services.prices import price_map
        local_gaps = [
            variant for variant in result.alternatives
            if variant.get('kind') != 'platform'
            and not ((variant.get('upgrade_price') or variant.get('price_quote') or {}).get('is_purchase_quote'))
            and (not (variant.get('avg_price') or variant.get('price')) or variant.get('price_is_reference')
                 or (variant.get('upgrade_price') or {}).get('reference_only'))
        ] if payload.geo_mode == 'local' and payload.city_id is not None else []
        delivery_prices = {}
        if local_gaps:
            with delivery_reference_scope(payload):
                delivery_prices = price_map(db, payload.price_sources, observed=True)
        for variant in local_gaps:
            variant['no_local_offers'] = True
            quote = delivery_prices.get(variant.get('id'))
            reference_price = quote.price_rub if quote and quote.offer_id else None
            variant['delivery_reference_price_rub'] = reference_price
            ceiling = None if payload.budget is None else payload.budget + (variant.get('resale_value') or 0)
            variant['planning_reserve_rub'] = local_planning_reserve(
                reference_price, ceiling)
        if payload.budget is not None:
            _enforce_upgrade_budget(payload, result)
        result.local_search_empty = (
            payload.geo_mode == 'local' and payload.city_id is not None
            and result.target_reached is not True and not result.upgrade_name
            and all(item.get('no_local_offers') for item in result.alternatives)
        )
        for variant in result.alternatives:
            quote = variant.get('upgrade_price') or variant.get('price_quote') or {}
            parts = variant.get('parts') or [{'type':variant.get('component'), 'name':variant['name']}]
            estimate = variant.get('fps_result') or {}
            budget = payload.budget
            if budget is not None and variant.get('kind') == 'platform':
                budget += payload.expected_platform_sale_price or 0
            elif budget is not None:
                budget += variant.get('resale_value') or 0
            variant['recommendation_details'] = explain(
                parts, estimate.get('after') or estimate,
                total=variant.get('price') or quote.get('avg_price'), budget=budget,
                compatibility=variant.get('compatibility_status'),
                retained=variant.get('retained_parts') or [])
            variant['recommendation_details']['platform'] = {
                'socket': variant.get('socket'), 'ram_type': variant.get('ram_type'),
                'ram_capacity_gb': variant.get('ram_capacity_gb')}
            variant['recommendation_details']['checks'] = variant.get('compatibility_notes') or []
        matched = next((item for item in result.alternatives if item.get('id') == result.upgrade_id
                        and item.get('kind') == result.upgrade_kind
                        and (item.get('kind') != 'platform' or item.get('parts') == result.upgrade_parts)), None)
        result.recommendation_details = (matched or {}).get('recommendation_details')
        return result


def _clear_upgrade_recommendation(result, current):
    result.upgrade_name = result.upgrade_id = result.upgrade_kind = result.upgrade_component = None
    result.upgrade_price = result.net_upgrade_cost = None
    result.upgrade_parts = []
    result.avg_price = 0
    result.within_budget = False
    result.upgraded_fps = None
    result.upgraded_fps_outlook = None
    result.target_reached = None
    result.compatibility_notes = []
    result.limiting_explanation = None
    result.fps_result = {'current': current, 'after': None}
    if result.fps_v4_evidence:
        result.fps_v4_evidence.update(after=None, gain_fps=None, gpu_oriented_gain_fps=None, cpu_adequacy_change=None)
    if result.fps_v3_evidence:
        result.fps_v3_evidence['after'] = None


def _enforce_upgrade_budget(payload, result):
    def ceiling(kind, resale):
        if kind == 'platform':
            return payload.budget + (payload.expected_platform_sale_price or 0)
        if payload.sell_mode == 'budget_plus_sell':
            return payload.budget + (resale or 0)
        return payload.budget

    def fits(item):
        quote = item.get('upgrade_price') or item.get('price_quote') or {}
        kind = item.get('kind')
        total = item.get('price') or quote.get('avg_price') or item.get('avg_price')
        limit = ceiling(kind, item.get('resale_value'))
        if item.get('no_local_offers'):
            reference = item.get('delivery_reference_price_rub')
            if reference and 0 < reference <= limit:
                item['selection_allowed'] = False
                return True
            return False
        if item.get('selection_allowed') is False and not item.get('price_is_reference'):
            return False
        return bool(total and 0 < total <= limit)

    had_recommendation = result.upgrade_id is not None
    result.alternatives = [item for item in result.alternatives if fits(item)]
    if not any(item.get('kind') == 'platform' for item in result.alternatives):
        result.platform_upgrade_note = None
    if had_recommendation:
        purchase_quote = (result.upgrade_price or {}).get('is_purchase_quote')
        priced = result.upgrade_kind == 'platform' or purchase_quote
        if priced and 0 < result.avg_price <= ceiling(result.upgrade_kind, result.current_component_price):
            result.within_budget = True
            return
        if payload.selected_upgrade_id or payload.selected_platform:
            raise HTTPException(400, 'Выбранный апгрейд не укладывается в бюджет по доступным ценам.')
        _clear_upgrade_recommendation(result, (result.fps_result or {}).get('current') or {})
    if result.target_reached is not True and not any(
            item.get('selection_allowed') is not False for item in result.alternatives):
        result.recommendation = 'Подходящий апгрейд с подтверждённой для расчёта ценой в пределах бюджета не найден.'


def _apply_unlimited_ranking(result):
    current = (result.fps_result or {}).get('current') or {}
    if result.target_reached is True and not result.alternatives:
        return
    result.alternatives, choice = calculator.rank_unlimited_upgrades(
        result.alternatives, current.get('average_fps'))
    if choice is None:
        _clear_upgrade_recommendation(result, current)
        result.recommendation = ('Показаны ориентиры для сравнения; готовая рекомендация требует цены и заметного прироста FPS.'
                                 if result.alternatives else 'Подходящая замена с заметным приростом FPS не найдена.')
        return
    comparison = choice['fps_result']
    after = comparison['after']
    platform = choice.get('kind') == 'platform'
    result.upgrade_name = choice['name']
    result.upgrade_id = choice['id']
    result.is_maxed_out = False
    result.upgrade_kind = 'platform' if platform else 'single'
    result.upgrade_component = 'Смена платформы' if platform else choice.get('component')
    result.upgrade_parts = choice.get('parts', [])
    result.upgrade_price = choice.get('upgrade_price') or choice.get('price_quote')
    result.avg_price = choice.get('price') or choice.get('avg_price') or (result.upgrade_price or {}).get('avg_price') or 0
    result.net_upgrade_cost = choice.get('net_cost')
    result.upgraded_fps = round(after['average_fps'])
    result.upgraded_fps_outlook = choice.get('fps_outlook')
    result.fps_result = comparison
    result.target_reached = after['average_fps'] >= result.target_fps
    result.compatibility_notes = choice.get('compatibility_notes') or [
        'Перед покупкой проверьте совместимость с установленными комплектующими.']
    result.recommendation = 'Рекомендован вариант с самым высоким прогнозом FPS среди найденных замен с ценой.'
    result.limiting_explanation = None
    if result.fps_v4_evidence:
        result.fps_v4_evidence.update(after=after.get('technical_details'), gain_fps=comparison.get('gain_fps'),
                                      gpu_oriented_gain_fps=comparison.get('gpu_oriented_gain_fps'), cpu_adequacy_change=None)
    if result.fps_v3_evidence:
        result.fps_v3_evidence['after'] = None


@with_requirements
def _post_calculate(payload: CalculateRequest, db: DBSession):
    if payload.selected_upgrade_id and payload.selected_platform:
        raise HTTPException(422, 'Выберите один вариант: замену детали или смену платформы.')
    cpu = hw_crud.get_by_id(db, payload.cpu_id)
    gpu = hw_crud.get_by_id(db, payload.gpu_id)

    if cpu is None or cpu.type != "CPU":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "CPU не найдена")
    if gpu is None or gpu.type != "GPU":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "GPU не найдена")

    if cpu.raw_score<=0 or gpu.raw_score<=0:
        raise HTTPException(400,'Недостаточно достоверных аппаратных показателей для оценки FPS.')

    if payload.installed_models:
        from app.services.offer_geography import offer_scope
        from app.schemas.geography import GeoQuery
        from app.services.offers import available_offers
        # Installed equipment has no delivery constraint.
        from app.core.stores import PUBLIC_CATALOG_SOURCES
        with offer_scope(GeoQuery(catalog_only=payload.catalog_only)):
            sources = PUBLIC_CATALOG_SOURCES if payload.catalog_only else ('regard', 'upgradelab')
            rows = available_offers(db, sources, browse=True)
        normalize = lambda name: ' '.join(name.casefold().split())
        matches = {}
        for category, name in payload.installed_models.items():
            field = f'current_{category}_offer_id'
            if getattr(payload, field) is None:
                match = next((row for row in rows if row.category == category
                              and normalize(row.name) == normalize(name)), None)
                if match:
                    matches[field] = match.id
        payload = payload.model_copy(update=matches)

    ram_type, ram_channels = None, None
    ram_capacity_gb = None
    if payload.ram_id:
        ram = db.get(Hardware, payload.ram_id)
        if not ram or ram.type != 'RAM':
            raise HTTPException(status.HTTP_400_BAD_REQUEST, 'RAM не найдена')
        ram_type, ram_channels = ram.ram_type, ram.ram_channels
        ram_capacity_gb = ram.ram_capacity_gb
    elif payload.ram_manual:
        ram_type, ram_channels = payload.ram_manual.type, payload.ram_manual.channels
        ram_capacity_gb = payload.ram_manual.capacity_gb

    installed_psu = db.get(StoreOffer, payload.current_psu_offer_id) if payload.current_psu_offer_id else None
    if installed_psu and installed_psu.category != 'psu':
        raise HTTPException(400, 'Выбранный блок питания не соответствует категории')
    installed_case = db.get(StoreOffer, payload.current_case_offer_id) if payload.current_case_offer_id else None
    if installed_case and installed_case.category != 'case':
        raise HTTPException(400, 'Выбранный корпус не соответствует категории')
    from app.services.technical_evidence import psu_status
    from app.services.physical_fit import physical_fit

    single_price_quotes = None

    def single_replacement_error(candidate):
        nonlocal single_price_quotes
        if candidate.type == 'GPU' and not desktop_gpu(candidate.name):
            return 'Для игрового апгрейда требуется настольная видеокарта.'
        next_cpu = candidate if candidate.type == 'CPU' else cpu
        next_gpu = candidate if candidate.type == 'GPU' else gpu
        if installed_psu and psu_status(installed_psu, next_cpu, next_gpu)['status'] == 'incompatible':
            return 'Для этой детали нужно заменить блок питания. Выберите полный комплект апгрейда.'
        if installed_case and candidate.type == 'GPU':
            if single_price_quotes is None:
                single_price_quotes = upgrade_price_map(db, payload.price_sources)
            offer_id = getattr(single_price_quotes.get(candidate.id), 'offer_id', None)
            offer = db.get(StoreOffer, offer_id) if offer_id else None
            if physical_fit(None, offer, installed_case, None, None)['status'] == 'incompatible':
                return 'Видеокарта не помещается в указанный корпус. Выберите другую модель.'
        return None

    def single_replacement_fits(candidate):
        return single_replacement_error(candidate) is None

    if payload.selected_upgrade_id:
        selected = db.get(Hardware, payload.selected_upgrade_id)
        if selected and selected.type in {'CPU', 'GPU'}:
            reason = single_replacement_error(selected)
            if reason:
                raise HTTPException(400, reason)

    # The current optimizer has calibrated recommendation logic only for its
    # legacy profiles. Let every catalog game reach the API, but abstain from
    # upgrades when that title has no defensible workload model.
    from app.core.constants import GAME_PROFILES
    from app.services.adaptive_fps import predict_adaptive_fps, compare_adaptive_results
    if not payload.selected_upgrade_id and not payload.selected_platform:
        resolution, preset = payload.mode.value.rsplit('_', 1)
        cpu_rows = list(db.scalars(select(Hardware).where(Hardware.type == 'CPU', Hardware.raw_score > 0)))
        gpu_rows = list(db.scalars(select(Hardware).where(Hardware.type == 'GPU', Hardware.raw_score > 0)))
        initial = predict_adaptive_fps(cpu, gpu, payload.game.value if hasattr(payload.game, 'value') else payload.game,
            {'resolution': '4K' if resolution == '4k' else resolution, 'preset': preset,
             'ram_type': ram_type, 'ram_channels': ram_channels, 'ram_capacity_gb': ram_capacity_gb},
            cpu_catalog=cpu_rows, gpu_catalog=gpu_rows)
        current = initial.get('average_fps')
        if current is not None and current >= payload.target_fps:
            return CalculateResponse(current_fps=round(current), avg_price=0,
                cash_budget=payload.budget, total_budget=payload.budget,
                target_fps=payload.target_fps, target_reached=True,
                bottleneck=initial.get('limiting_component'),
                recommendation=f'По расчётной модели текущая система уже достигает цели {payload.target_fps} FPS. Для этой цели апгрейд не требуется.',
                fps_result={'current':initial,'after':None,**compare_adaptive_results(initial,None)},
                fps_v4_evidence={'current':initial.get('technical_details'), 'after':None,
                    'gain_fps':None, 'gpu_oriented_gain_fps':None},
                alternatives=[])
    if payload.game not in GAME_PROFILES:
        resolution, preset = payload.mode.value.rsplit('_', 1)
        if resolution == '4k':
            resolution = '4K'
        cpu_catalog = list(db.scalars(select(Hardware).where(Hardware.type == "CPU", Hardware.raw_score > 0)))
        gpu_catalog = list(db.scalars(select(Hardware).where(Hardware.type == "GPU", Hardware.raw_score > 0)))
        adaptive_settings = {"resolution": resolution, "preset": preset,
                             "ram_type": ram_type, "ram_channels": ram_channels,
                             "ram_capacity_gb": ram_capacity_gb}
        current_adaptive = predict_adaptive_fps(cpu, gpu, payload.game, adaptive_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
        evidence = current_adaptive["technical_details"]
        after_adaptive = None
        after_evidence = None
        candidate = None
        if payload.selected_upgrade_id:
            candidate = db.get(Hardware, payload.selected_upgrade_id)
            if candidate is None or candidate.type not in {"CPU", "GPU"}:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Вариант апгрейда не найден")
            if candidate.type == 'CPU' and (not cpu.socket or candidate.socket != cpu.socket):
                raise HTTPException(400, 'Для другого сокета выберите полный комплект смены платформы.')
            next_cpu = candidate if candidate.type == "CPU" else cpu
            next_gpu = candidate if candidate.type == "GPU" else gpu
            after_adaptive = predict_adaptive_fps(next_cpu, next_gpu, payload.game,
                                                  adaptive_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
            after_evidence = after_adaptive["technical_details"]
        universal_options = []
        quotes = single_price_quotes if single_price_quotes is not None else upgrade_price_map(db, payload.price_sources)
        if candidate is None and current_adaptive.get("average_fps") is not None:
            # CPU replacement stays on the current platform; unknown sockets cannot be assumed compatible.
            eligible = [h for h in [*cpu_catalog, *gpu_catalog]
                        if h.id not in (cpu.id, gpu.id) and single_replacement_fits(h) and (
                            h.type == "GPU" and desktop_gpu(h.name) and h.raw_score >= gpu.raw_score * 1.10 or
                            h.type == "CPU" and cpu.socket and h.socket == cpu.socket
                            and h.raw_score > cpu.raw_score)]
            eligible = [h for h in eligible if payload.budget is None or
                        h.id not in quotes or quotes[h.id].price_rub <= payload.budget]
            shortlist = {}
            for kind in ("CPU", "GPU"):
                candidates = [h for h in eligible if h.type == kind]
                priced = sorted((h for h in candidates if h.id in quotes),
                                key=lambda h: (quotes[h.id].price_rub, -h.raw_score, h.id))
                fastest = sorted((h for h in candidates if h.id in quotes), key=lambda h: (-h.raw_score, h.id))
                unknown = sorted((h for h in candidates if h.id not in quotes), key=lambda h: (-h.raw_score, h.id))
                shortlist.update((h.id, h) for h in [*priced[:10], *fastest[:10], *unknown[:3]])
            eligible = shortlist.values()
            scored = []
            for h in eligible:
                quote = quotes.get(h.id)
                if quote and payload.budget is not None and quote.price_rub > payload.budget:
                    continue
                predicted = predict_adaptive_fps(h if h.type == "CPU" else cpu,
                    h if h.type == "GPU" else gpu, payload.game, adaptive_settings,
                    cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
                value = predicted.get("average_fps")
                if value is None or not calculator.meaningful_upgrade(current_adaptive["average_fps"], value):
                    continue
                scored.append((h, predicted, quote))
            priced = [item for item in scored if item[2] is not None
                      and public_price(item[2]).get('is_purchase_quote')]
            from app.services.performance_frontier import performance_frontier
            priced = performance_frontier(priced, cost=lambda item: item[2].price_rub,
                                           fps=lambda item: item[1]['average_fps'])
            reached = [item for item in priced if item[1]['average_fps'] >= payload.target_fps]
            if reached:
                primary = max(priced, key=lambda item: (item[1]['average_fps'], -item[2].price_rub, -item[0].id))
            else:
                primary = max(priced or (scored if payload.budget is None else []), key=lambda item: (
                    item[1]['average_fps'], -(item[2].price_rub if item[2] else float('inf')),
                    -item[0].id), default=None)
            remaining = sorted(priced, key=lambda item: (
                -(item[1]['average_fps'] - current_adaptive['average_fps']) / item[2].price_rub,
                item[2].price_rub, item[0].id))
            unknown = sorted((item for item in scored if item[2] is None),
                             key=lambda item: (-item[1]['average_fps'], item[0].id))
            scored = list({item[0].id:item for item in
                           ([primary] if primary else []) + remaining + unknown}.values())
            if payload.budget is None:
                scored.sort(key=lambda item: (-item[1]['average_fps'], item[0].id))
            for h, predicted, quote in scored[:8 if payload.budget is None else 3]:
                universal_options.append({"id": h.id, "name": h.name, "type": h.type, "kind": "single",
                    "fps": round(predicted["average_fps"]),
                    "gain_fps": round(predicted["average_fps"] - current_adaptive["average_fps"], 2),
                    "avg_price": quote.price_rub if quote else None,
                    "within_budget": bool(quote and (payload.budget is None or quote.price_rub <= payload.budget)),
                    "upgrade_price": public_price(quote), "component": h.type, "fps_result": {"current": current_adaptive, "after": predicted,
                        **compare_adaptive_results(current_adaptive, predicted)}})
            chosen_single = (scored[0] if scored else None) if payload.budget is None else primary
            if chosen_single:
                candidate, after_adaptive, selected_quote = chosen_single
                after_evidence = after_adaptive["technical_details"]
        if candidate is None and current_adaptive.get("average_fps") is None:
            technical_gpus = [
                h for h in gpu_catalog if desktop_gpu(h.name) and single_replacement_fits(h)
                and h.raw_score > gpu.raw_score * 1.10
                and (payload.budget is None or h.id not in quotes
                     or quotes[h.id].price_rub <= payload.budget)
            ]
            technical_gpus.sort(key=lambda h: (-h.raw_score, h.id))
            for h in technical_gpus[:3]:
                quote = quotes.get(h.id)
                universal_options.append({
                    "id": h.id, "name": h.name, "kind": "single", "component": "GPU",
                    "avg_price": quote.price_rub if quote else None,
                    "upgrade_price": public_price(quote),
                    "technical_only": True,
                    "compatibility_notes": [
                        "Отбор по аппаратному баллу видеокарты. Игровой прирост не рассчитан.",
                        "Проверьте мощность и разъёмы БП, размеры корпуса и совместимость платы.",
                    ],
                })
        # Platform proceeds are available only when selling the old CPU/board/RAM,
        # never to a single-component replacement which still needs those parts.
        platform_sale = payload.expected_platform_sale_price or 0
        platform_budget = (payload.budget + platform_sale) if payload.budget is not None else None
        platforms = []
        chosen_platform = None
        if current_adaptive.get("average_fps") is not None:
            platforms = platform_choices(payload, db, cpu_catalog + gpu_catalog, quotes, cpu, gpu,
                current_adaptive["average_fps"], platform_budget,
                predictor=lambda new_cpu: predict_adaptive_fps(new_cpu, gpu, payload.game,
                    adaptive_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog))
            if payload.expected_platform_sale_price is None and not payload.selected_platform:
                platforms = [item for item in platforms if not item.get("platform_only")]
            for option in platforms:
                option["fps_result"] = {"current": current_adaptive, "after": option["prediction"],
                    **compare_adaptive_results(current_adaptive, option["prediction"])}
            universal_options.extend(platforms)
            if payload.budget is not None and platforms and len(universal_options) > 3:
                universal_options = universal_options[:2] + [platforms[0]]
            if payload.selected_platform:
                chosen_platform = next((item for item in platforms if item["selection_allowed"]), None)
                if chosen_platform is None:
                    raise HTTPException(400, "Комплект платформы недоступен, несовместим или превышает бюджет. Повторите расчёт.")
                candidate = db.get(Hardware, chosen_platform["id"])
                after_adaptive = chosen_platform["fps_result"]["after"]
                after_evidence = after_adaptive["technical_details"]
        comparison = compare_adaptive_results(current_adaptive, after_adaptive)
        fps_value = current_adaptive.get('average_fps')
        after_fps_value = (after_adaptive or {}).get('average_fps')
        comparable_system = comparison.get('gain_type') is not None
        system_gain = comparison.get('gain_fps')
        gpu_oriented_fps = current_adaptive.get('gpu_oriented_fps')
        gpu_oriented_gain = comparison.get('gpu_oriented_gain_fps')
        def requirement_index(item):
            adequacy = item.get('cpu_adequacy') or {}
            comparison = adequacy.get('recommended') or adequacy.get('minimum') or {}
            return comparison.get('index_vs_reference_percent')
        cpu_adequacy_change = None
        if after_evidence and payload.selected_upgrade_id and candidate.type == "CPU":
            before_index = requirement_index(evidence)
            after_index = requirement_index(after_evidence)
            if before_index is not None and after_index is not None:
                cpu_adequacy_change = {"before_index": before_index, "after_index": after_index,
                                       "change_points": round(after_index - before_index, 1)}
        if gpu_oriented_fps is not None and fps_value is None:
            recommendation = ('Есть только приблизительная оценка видеокарты для 1080p High. Это не FPS всей системы; '
                              'CPU может ограничить результат. Подбор апгрейда и прирост не рассчитаны.')
            compatibility_note = ('Внешний GPU-ориентир: около %s FPS для 1080p High; полный FPS и CPU-ограничение неизвестны.'
                                  % gpu_oriented_fps)
        elif fps_value is not None:
            recommendation = 'Для этой игры найдена опора FPS, но алгоритм апгрейда не калиброван для неё; автоматическую замену не предлагаю.'
            compatibility_note = 'Доступна опора FPS; автоматический подбор апгрейда для этой игры не калиброван.'
        else:
            recommendation = 'Для этой игры пока нет игровой опоры. FPS всей системы и узкое место не рассчитаны; каталог PassMark сам по себе игровой FPS не определяет.'
            compatibility_note = 'Для выбранной игры и настроек пока нет численной FPS-опоры; каталог PassMark сам по себе игровой FPS не определяет.'
        if fps_value is not None:
            recommendation = ("Расчёт выполнен. Сравните FPS текущей системы и выбранного апгрейда."
                              if candidate else "Расчёт выполнен. Подходящая замена с приростом FPS не найдена.")
            compatibility_note = ("Для замены CPU сохранён сокет текущей платформы; поддержку BIOS проверьте отдельно."
                                  if candidate and candidate.type == "CPU" else
                                  "Для замены видеокарты проверьте питание и размеры корпуса.")
        if fps_value is None and universal_options:
            recommendation = 'Найдены видеокарты с более высоким аппаратным баллом. Для оценки прироста FPS нужны игровые данные.'
        return CalculateResponse(
            bottleneck=current_adaptive.get("limiting_component"),
            upgrade_id=candidate.id if candidate else None,
            upgrade_name=candidate.name if candidate else None,
            current_fps=round(fps_value) if fps_value is not None else None,
            upgraded_fps=round(after_fps_value) if comparable_system and after_fps_value is not None else None,
            recommendation=recommendation,
            upgrade_price={"avg_price":chosen_platform["price"],"price_origin":"platform_total","price_source":"Сумма комплектующих"} if chosen_platform else public_price(quotes.get(candidate.id)) if candidate else None,
            avg_price=chosen_platform["price"] if chosen_platform else quotes[candidate.id].price_rub if candidate and candidate.id in quotes else 0,
            upgrade_kind="platform" if chosen_platform else "single" if candidate else None,
            upgrade_parts=chosen_platform["parts"] if chosen_platform else [],
            platform_upgrade_note="Комплект CPU, платы, RAM и кулера; видеокарта сохраняется. Выручка от комплекта учитывается только для смены платформы.",
            cash_budget=payload.budget,
            total_budget=platform_budget if chosen_platform else payload.budget,
            current_component_price=platform_sale if chosen_platform else 0,
            mode=payload.sell_mode,
            within_budget=bool(chosen_platform and chosen_platform['selection_allowed']) or bool(candidate and not chosen_platform and candidate.id in quotes
                               and public_price(quotes[candidate.id]).get("is_purchase_quote")
                               and (payload.budget is None or quotes[candidate.id].price_rub <= payload.budget)),
            is_maxed_out=False,
            target_fps=payload.target_fps,
            target_reached=(after_fps_value >= payload.target_fps) if comparable_system and after_fps_value is not None else None,
            fps_result={'current': current_adaptive, 'after': after_adaptive, **comparison},
            fps_v4_evidence={'current': evidence, 'after': after_evidence, 'gain_fps': system_gain,
                             'gpu_oriented_gain_fps': gpu_oriented_gain,
                             'cpu_adequacy_change': cpu_adequacy_change,
                             'note': 'Апгрейд не ранжируется без калиброванной нагрузки. GPU-ориентированная разница не является FPS всей системы; CPU Adequacy — ориентир требований, не прогноз игрового прироста.'},
            compatibility_notes=[compatibility_note],
            alternatives=universal_options,
        )

    # Получаем все CPU и GPU для поиска апгрейда в рамках бюджета
    all_hw = [h for h in db.scalars(select(Hardware)) if h.type not in ("CPU","GPU") or h.raw_score>0]
    cpu_catalog = [h for h in all_hw if h.type == "CPU" and h.raw_score > 0]
    gpu_catalog = [h for h in all_hw if h.type == "GPU" and h.raw_score > 0]
    from app.core.price_time import db_now
    search_started = db_now()
    statuses = []
    if payload.refresh_avito_prices:
        import time
        from app.services.offers import search_offers
        single_offer_fallback = False
        statuses = refresh_upgrade_prices(
            db, all_hw, cpu, gpu, time.monotonic() + 45, search_offers,
            payload.price_sources, payload.game, payload.mode, resale_fallback=single_offer_fallback,
            target_fps=payload.target_fps, ram_type=ram_type, ram_channels=ram_channels, focus_id=payload.price_lookup_id)
    prices = (single_price_quotes if single_price_quotes is not None and not payload.refresh_avito_prices
              else upgrade_price_map(db, payload.price_sources))
    single_price_quotes = prices
    market_resale_quotes = internal_resale_estimates(db)
    resale_quotes = market_resale_quotes if payload.sell_mode == 'budget_plus_sell' else {}
    def sale_value(hardware_id):
        if payload.sell_mode != 'budget_plus_sell':
            return 0
        if payload.expected_sale_price is not None:
            return payload.expected_sale_price
        return resale_quotes[hardware_id].price_rub if hardware_id in resale_quotes else 0
    all_cpus = [
        {"id": h.id, "name": h.name, "raw_score": h.raw_score, "avg_price": prices[h.id].price_rub if h.id in prices else None,
         "price_is_reference": h.id in prices and getattr(prices[h.id], 'reference_only', False), "socket": h.socket}
        for h in all_hw if h.type == "CPU" and h.raw_score>0 and not h.name.casefold().startswith('apple m') and (h.id == cpu.id or single_replacement_fits(h))
    ]
    all_gpus = [
        {"id": h.id, "name": h.name, "raw_score": h.raw_score, "avg_price": prices[h.id].price_rub if h.id in prices else None,
         "price_is_reference": h.id in prices and getattr(prices[h.id], 'reference_only', False), "vram": h.vram}
        for h in all_hw if h.type == "GPU" and h.raw_score>0 and (h.id == gpu.id or single_replacement_fits(h))
    ]
    all_rams = [
        {"id": h.id, "name": h.name, "raw_score": h.raw_score, "ram_type": h.ram_type, "ram_capacity_gb": h.ram_capacity_gb, "ram_channels": h.ram_channels}
        for h in all_hw if h.type == "RAM"
    ]

    # Получаем VRAM и сокет текущей GPU/CPU
    gpu_vram = gpu.vram
    cpu_socket = cpu.socket
    
    result = calculator.calculate(
        cpu_raw=cpu.raw_score,
        gpu_raw=gpu.raw_score,
        game=payload.game,
        mode=payload.mode,
        budget=payload.budget,
        cpu_price=sale_value(cpu.id),
        gpu_price=sale_value(gpu.id),
        cpu_socket=cpu_socket,
        cpu_name=cpu.name,
        gpu_name=gpu.name,
        gpu_vram=gpu_vram,
        ram_type=ram_type,
        ram_channels=ram_channels,
        all_cpus=all_cpus,
        all_gpus=all_gpus,
        all_rams=all_rams,
        ai_mode=payload.ai_mode,
        sell_mode=payload.sell_mode,
        target_fps=payload.target_fps,
        selected_upgrade_id=payload.selected_upgrade_id,
    )

    resale_hardware = cpu if result.bottleneck.value == 'CPU' else gpu
    resale_status = ('disabled' if payload.sell_mode != 'budget_plus_sell' else
                     'manual' if payload.expected_sale_price is not None else
                     'estimated' if resale_hardware.id in resale_quotes else 'unavailable')
    resale_notice = None
    if resale_status == 'unavailable' and payload.expected_platform_sale_price is None:
        resale_notice = (f'Для {resale_hardware.name} пока нет трёх свежих объявлений той же модели на бирже UpgradeLab. '
                         f'{payload.budget or 0:,} ₽ — ваши деньги; выручка от продажи пока неизвестна. '
                         'Укажите свою ожидаемую цену продажи в форме, если хотите учесть её в бюджете.')
        result = replace(result, recommendation=result.recommendation.replace(
            'после учёта продажи доступно', 'без оценки продажи доступно'))

    platforms, chosen_platform, platform_note = [], None, None
    legacy = cpu.socket not in ('AM4', 'AM5', 'LGA1200', 'LGA1700')
    platform_predictions = {}
    if not payload.selected_upgrade_id or payload.selected_platform:
        if payload.expected_platform_sale_price is not None:
            platform_budget = (payload.budget + payload.expected_platform_sale_price) if payload.budget is not None else None
        else:
            platform_budget = result.total_budget
        platform_resolution,platform_preset=payload.mode.value.rsplit('_',1)
        platform_settings={'resolution':'4K' if platform_resolution=='4k' else platform_resolution,'preset':platform_preset}
        def platform_predict(candidate):
            if candidate.id not in platform_predictions:
                platform_predictions[candidate.id]=predict_adaptive_fps(candidate,gpu,payload.game.value,
                    platform_settings,cpu_catalog=cpu_catalog,gpu_catalog=gpu_catalog)
            return platform_predictions[candidate.id]
        platform_current=platform_predict(cpu).get('average_fps')
        platforms = platform_choices(payload, db, all_hw, prices, cpu, gpu,
            platform_current if platform_current is not None else result.current_fps, platform_budget,
            predictor=platform_predict)
        selected_gpu_id = payload.selected_platform.gpu_id if payload.selected_platform else None
        gpu_candidates = [g for g in gpu_catalog if g.raw_score >= gpu.raw_score * 1.10
                          and desktop_gpu(g.name) and g.id in prices
                          and public_price(prices[g.id]).get('is_purchase_quote')]
        if selected_gpu_id is not None:
            gpu_candidates = [g for g in gpu_candidates if g.id == selected_gpu_id]
        elif payload.selected_platform or payload.selected_upgrade_id:
            gpu_candidates = []
        else:
            if payload.budget is not None:
                gpu_candidates = [g for g in gpu_candidates
                                  if prices[g.id].price_rub <= platform_budget or nearby_budget_shortfall(
                                      platform_budget, prices[g.id].price_rub - platform_budget)]
            cheapest_gpus = sorted(gpu_candidates, key=lambda g: (prices[g.id].price_rub, -g.raw_score, g.id))
            fastest_gpus = sorted(gpu_candidates, key=lambda g: (-g.raw_score, g.id))
            gpu_candidates = list({g.id:g for g in cheapest_gpus[:2] + fastest_gpus[:2]}.values())
        package_cpus = [item for item in cpu_catalog if item.id in prices]
        cheap_cpus = sorted(package_cpus, key=lambda item: (prices[item.id].price_rub, -item.raw_score, item.id))
        fast_cpus = sorted(package_cpus, key=lambda item: (-item.raw_score, item.id))
        if payload.selected_platform:
            shortlisted_cpus = [item for item in package_cpus if item.id == payload.selected_platform.cpu_id]
        else:
            shortlisted_cpus = list({item.id:item for item in cheap_cpus[:12] + fast_cpus[:12]}.values())
        for replacement_gpu in gpu_candidates:
            platforms.extend(platform_choices(payload, db, shortlisted_cpus, prices, cpu, gpu,
                platform_current if platform_current is not None else result.current_fps, platform_budget,
                predictor=lambda candidate: predict_adaptive_fps(candidate, replacement_gpu, payload.game.value,
                    platform_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog),
                replacement_gpu=replacement_gpu))
        if payload.expected_platform_sale_price is None and not payload.selected_platform:
            platforms = [item for item in platforms if not item.get('platform_only')]
        from app.services.upgrade_platforms import rational_platform_options
        affordable = ([item for item in platforms if item['selection_allowed']]
                      if payload.selected_platform else rational_platform_options(platforms, payload.target_fps))
        if not payload.selected_platform:
            platforms = [*affordable, *[item for item in platforms
                                        if item.get('platform_only') or not item['selection_allowed']]]
        if payload.selected_platform:
            if not affordable:
                if resale_status == 'unavailable' and payload.expected_platform_sale_price is None:
                    raise HTTPException(400, 'Цена продажи старого CPU не получена: бюджет для этого комплекта пока не подтверждён. Повторите поиск или укажите ожидаемую цену продажи.')
                raise HTTPException(400, 'Выбранный комплект платформы устарел, несовместим или больше не помещается в бюджет. Повторите расчёт.')
            chosen_platform = affordable[0]
        elif affordable and not payload.selected_upgrade_id and result.current_fps < payload.target_fps:
            reached = [item for item in affordable if item['target_reached']]
            candidate = min(reached, key=lambda item: item['price']) if reached else max(affordable, key=lambda item: (item['fps'], -item['price']))
            if (not result.upgrade_id or candidate['target_reached'] and not result.upgraded_fps >= payload.target_fps
                    or candidate['target_reached'] and candidate['price'] < result.avg_price
                    or not result.upgraded_fps >= payload.target_fps and candidate['fps'] > result.upgraded_fps):
                chosen_platform = candidate
        if platforms:
            cheapest = min(platforms, key=lambda item: item['price'])
            platform_note = ('Проверены комплекты смены платформы: CPU, материнская плата и RAM, кулер сохраняется при совместимости или включается в список покупок. '
                             'Состав замены указан в карточке. Ожидаемую выручку за старые CPU, плату и RAM можно указать отдельно; она действует только для смены платформы.')
            if not affordable:
                if resale_status == 'unavailable':
                    platform_note += f" Минимальный найденный комплект — {cheapest['price']:,} ₽. Его доступность по бюджету зависит от ещё неизвестной цены продажи старого CPU."
                else:
                    platform_note += f" Минимальный найденный комплект — {cheapest['price']:,} ₽; сверх общего бюджета нужно ещё {cheapest['budget_shortfall']:,} ₽."
        elif legacy:
            platform_note = ('Для старой платформы стоит сравнить замену CPU вместе с платой, RAM и кулером. '
                             'Полный совместимый комплект с известными ценами пока не найден; стоимость недостающих деталей не подставляется.')
    elif payload.selected_platform:
        raise HTTPException(400, 'Смена CPU-платформы не соответствует текущему сценарию ограничения производительности.')

    if chosen_platform:
        if payload.expected_platform_sale_price is not None:
            result = replace(result, total_budget=platform_budget, current_component_price=payload.expected_platform_sale_price)
            resale_status = 'manual'
        choice = chosen_platform
        explanation = (f"Рассмотрен комплект модернизации {cpu.socket} → {choice['socket']}: {choice['name']}, плата и RAM, кулер сохраняется при совместимости или включается в список покупок. "
                       f"Сумма комплекта {choice['price']:,} ₽; прогноз {choice['fps']} FPS вместо {result.current_fps} FPS. ")
        explanation += (f'Цель {payload.target_fps} FPS достигнута по модели.' if choice['target_reached'] else
                        f'Цель {payload.target_fps} FPS не достигнута; прогноз не достигает запрошенного значения.')
        result = replace(result, upgraded_fps=choice['fps'], recommendation=explanation,
                         avg_price=choice['price'], upgrade_id=choice['id'], upgrade_name=choice['name'],
                         upgrade_component=f"Смена платформы: {choice['name']} + плата + RAM + кулер",
                         within_budget=payload.budget is not None or payload.sell_mode == 'budget_plus_sell', is_maxed_out=False)

    def outlook(fps, gpu_name):
        data = fps_outlook(fps, gpu_name, payload.game, payload.mode)
        data.update(target_basis='central_estimate', central_estimate=fps)
        if payload.game.value == 'CS2':
            data['context_sources'].append({'title': 'ComputerBase: сравнение CPU в CS2, 720p, RTX 4090 (2023)', 'url': CS2_CPU_SOURCE})
            data['note'] += ' Для части CPU используются относительные результаты отдельного теста CS2; похожие и отсутствующие CPU оцениваются моделью. Это не измерение вашей связки.'
        return data

    # Keep the proven legacy estimate as production baseline. The measured-data
    # candidate is an additional evidence panel and abstains outside its coverage.
    from app.services.benchmark_model_v2 import predict_pair
    resolution, preset = payload.mode.value.rsplit('_', 1)
    if resolution == '4k':
        resolution = '4K'
    fps_v2_evidence = predict_pair(cpu.name, gpu.name, payload.game.value,
        resolution, preset, ram_type=ram_type, ram_channels=ram_channels,
        ram_capacity_gb=ram_capacity_gb)

    # v3 remains available as an abstaining diagnostic until workload anchors are calibrated.
    from app.services.adaptive_fps import predict_adaptive_fps, compare_adaptive_results
    current_v3 = {'average_fps': None, 'cpu_frame_time_ms': None, 'gpu_frame_time_ms': None,
        'bottleneck': None, 'method': 'abstain', 'model_version': '3.0',
        'confidence': 'insufficient_data',
        'missing_data': ['No calibrated per-game CPU/GPU workload anchors.']}
    adaptive_settings = {"resolution": resolution, "preset": preset,
                         "ram_type": ram_type, "ram_channels": ram_channels,
                         "ram_capacity_gb": ram_capacity_gb}
    current_adaptive = predict_adaptive_fps(cpu, gpu, payload.game.value,
                                            adaptive_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
    current_v4 = current_adaptive["technical_details"]
    after_adaptive = None
    after_v4 = None
    after_v3 = None
    delta_percent = gain_per_ruble = None
    replacement = db.get(Hardware, result.upgrade_id) if result.upgrade_id else None
    if replacement and chosen_platform:
        selected_gpu_id = chosen_platform['platform_selection'].get('gpu_id')
        next_cpu = replacement
        next_gpu = db.get(Hardware, selected_gpu_id) if selected_gpu_id else gpu
        platform_fps_settings = {**adaptive_settings,
            "ram_type": chosen_platform.get("ram_type", ram_type),
            "ram_channels": 2,
            "ram_capacity_gb": chosen_platform.get("ram_capacity_gb", ram_capacity_gb)}
        after_adaptive = predict_adaptive_fps(next_cpu, next_gpu, payload.game.value,
                                              platform_fps_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
        after_v4 = after_adaptive["technical_details"]
    elif replacement:
        next_cpu = replacement if result.bottleneck.value == 'CPU' else cpu
        next_gpu = replacement if result.bottleneck.value == 'GPU' else gpu
        after_adaptive = predict_adaptive_fps(next_cpu, next_gpu, payload.game.value,
                                              adaptive_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
        after_v4 = after_adaptive["technical_details"]
        after_v3 = {'average_fps': None, 'cpu_frame_time_ms': None, 'gpu_frame_time_ms': None,
            'bottleneck': None, 'method': 'abstain', 'model_version': '3.0',
            'confidence': 'insufficient_data',
            'missing_data': ['No calibrated per-game CPU/GPU workload anchors.']}
    delta_percent = gain_per_ruble = None
    fps_v3_evidence = {'current': current_v3, 'after': after_v3,
        'gain_percent': None, 'gain_fps_per_ruble': None,
        'method': 'abstain', 'confidence': 'insufficient_data',
        'note': 'FPS Engine v3 has no calibrated game-specific CPU/GPU workload anchors; component frame times and upgrade gain are unavailable.'}
    adaptive_comparison = compare_adaptive_results(current_adaptive, after_adaptive)
    gpu_oriented_gain = adaptive_comparison.get('gpu_oriented_gain_fps')
    adequacy_before = current_v4.get('cpu_adequacy') or {}
    adequacy_after = (after_v4 or {}).get('cpu_adequacy') or {}
    def adequacy_index(item):
        comparison = item.get('recommended') or item.get('minimum') or {}
        return comparison.get('index_vs_reference_percent')
    before_index, after_index = adequacy_index(adequacy_before), adequacy_index(adequacy_after)
    fps_v4_evidence = {'current': current_v4, 'after': after_v4,
        'gain_fps': (round(after_v4['average_fps'] - current_v4['average_fps'], 2)
                     if comparable_pair_measurements(current_v4, after_v4)
                     and current_v4.get('average_fps') is not None and after_v4.get('average_fps') is not None else None),
        'gpu_oriented_gain_fps': gpu_oriented_gain,
        'cpu_adequacy_change': ({'before_index': before_index, 'after_index': after_index,
                                 'change_points': round(after_index - before_index, 1)}
                                if before_index is not None and after_index is not None
                                and replacement is not None and replacement.type == 'CPU' else None),
        'note': 'Единый v4 использует точные измерения, если они есть. GPU-ориентированный прирост не является FPS всей системы; CPU Adequacy — ориентир требований по суммарному PassMark CPU Mark, не FPS.'}

    def attach_adaptive_result(item):
        candidate_row = db.get(Hardware, item.get('id')) if item.get('id') else None
        if candidate_row is None or candidate_row.type not in {'CPU', 'GPU'}:
            return
        next_cpu = candidate_row if candidate_row.type == 'CPU' else cpu
        next_gpu = candidate_row if candidate_row.type == 'GPU' else gpu
        if item.get('platform_selection', {}).get('gpu_id'):
            next_gpu = db.get(Hardware, item['platform_selection']['gpu_id'])
        candidate_settings = adaptive_settings
        if item.get('kind') == 'platform':
            candidate_settings = {**adaptive_settings,
                "ram_type": item.get('ram_type', ram_type),
                "ram_channels": 2,
                "ram_capacity_gb": item.get('ram_capacity_gb', ram_capacity_gb)}
        after_result = predict_adaptive_fps(next_cpu, next_gpu, payload.game.value,
                                            candidate_settings, cpu_catalog=cpu_catalog, gpu_catalog=gpu_catalog)
        comparison = compare_adaptive_results(current_adaptive, after_result)
        item['fps_result'] = {'current': current_adaptive, 'after': after_result, **comparison}
        if after_result.get('average_fps') is not None:
            item['fps'] = round(after_result['average_fps'])
            if comparison.get('gain_fps') is not None:
                item['gain'] = round(comparison['gain_fps'])

    alternatives = []
    for variant in result.alternatives:
        if legacy and not variant.get('price'):
            continue
        item = dict(variant)
        item.update(kind='single', key=f"single:{item['id']}")
        item['price_quote'] = public_price(prices.get(item['id']))
        item['fps_outlook'] = outlook(item['fps'], item['name'] if item['component'] == 'GPU' else gpu.name)
        attach_adaptive_result(item)
        if current_adaptive.get('average_fps') is None:
            item.update(fps=None, gain=None, fps_outlook=None, technical_only=True,
                        compatibility_notes=['Игровой прирост не рассчитан. Проверьте совместимость перед покупкой.'])
        alternatives.append(item)
    for item in platforms:
        item['resale_value'] = result.current_component_price
        item['net_cost'] = max(0, item['price']-result.current_component_price)
        item['price_quote'] = {'avg_price': item['price'], 'price_source': 'Сумма комплектующих', 'price_origin': 'platform_total'}
        item['fps_outlook'] = outlook(item['fps'], gpu.name)
        attach_adaptive_result(item)
    if platforms:
        combined = [*platforms, *alternatives] if chosen_platform or legacy else [*alternatives, *platforms]
        if chosen_platform:
            combined.sort(key=lambda item: item['key'] != chosen_platform['key'])
        alternatives = combined
    alternatives = list({item['key']:dict(item) for item in alternatives}.values())
    manual_platform_fallback = None
    if payload.budget is not None:
        viable = [item for item in alternatives if item.get('selection_allowed')]
        stretches = sorted((item for item in alternatives if item.get('price')
                           and item.get('budget_shortfall') and nearby_budget_shortfall(
                               item['price'] - item['budget_shortfall'], item['budget_shortfall'])),
                           key=lambda item: item['budget_shortfall'])
        references = [item for item in alternatives if item.get('price_is_reference')
                      and item.get('price') and item['price'] <= result.total_budget]
        alternatives = [*viable, *(stretches[:1] or references[:1])]
        # A manual platform-sale estimate is specifically used to compare a
        # full CPU/board/RAM migration. Keep the closest priced migration
        # visible even when sale proceeds plus cash still fall short; the UI
        # marks it non-selectable and shows the exact top-up required.
        manual_platform_fallback = None
        if payload.expected_platform_sale_price is not None and not payload.selected_platform:
            has_affordable_platform = any(
                item.get('kind') == 'platform' and item.get('selection_allowed')
                for item in platforms
            )
            manual_platform_fallback = min(
                (item for item in platforms
                 if item.get('kind') == 'platform' and not item.get('selection_allowed')
                 and (item.get('budget_shortfall') or 0) > 0),
                key=lambda item: (item['budget_shortfall'], -((item.get('fps') or 0)), item['price']),
                default=None,
            ) if not has_affordable_platform else None
            if manual_platform_fallback and all(item.get('key') != manual_platform_fallback.get('key') for item in alternatives):
                alternatives.insert(0, manual_platform_fallback)
        if chosen_platform and not any(item['key'] == chosen_platform['key'] for item in alternatives):
            alternatives.insert(0, chosen_platform)
    platform_update = next((item for item in alternatives if item.get('platform_only')), None)
    if payload.budget is not None or payload.selected_upgrade_id or payload.selected_platform:
        alternatives = alternatives[:3]
    if (manual_platform_fallback is not None
            and not any(item.get('key') == manual_platform_fallback.get('key') for item in alternatives)):
        alternatives[-1] = manual_platform_fallback
    if (platform_update is not None and platform_update not in alternatives
            and manual_platform_fallback is None):
        alternatives[-1] = platform_update
    for item in alternatives:
        if item.get('kind') == 'platform' and payload.expected_platform_sale_price is not None:
            item['resale_status'] = 'manual'
            item['resale_value'] = payload.expected_platform_sale_price
            item['net_cost'] = max(0, item['price'] - payload.expected_platform_sale_price)
            if (item.get('budget_shortfall') or 0) > 0:
                item['cash_shortfall'] = item['budget_shortfall']
            continue
        item['resale_status'] = resale_status
        if resale_status == 'unavailable':
            item['resale_value'] = None
            item['net_cost'] = None
            if (item.get('budget_shortfall') or 0) > 0:
                item['cash_shortfall'] = item['budget_shortfall']
                item['budget_shortfall'] = None
                item['selection_block_reason'] = 'resale_price_unavailable'
    resale_price = None
    if payload.sell_mode == 'budget_plus_sell':
        if payload.expected_sale_price is not None:
            resale_price = {'avg_price': payload.expected_sale_price, 'price_source': 'Ожидаемая цена пользователя',
                            'price_origin': 'manual', 'price_date': None, 'price_url': None}
        else:
            resale_price = public_price(resale_quotes.get(cpu.id if result.bottleneck.value == 'CPU' else gpu.id))
    else:
        resale_price = public_price(market_resale_quotes.get(resale_hardware.id))
        if resale_price.get('avg_price') is None:
            snapshot = db.get(HardwarePrice, (resale_hardware.id, 'avito_snapshot'))
            resale_price = (public_price(snapshot) if snapshot and snapshot.market == 'used_ru'
                            and snapshot.price_rub > 0 and (snapshot.sample_count or 0) >= 3
                            and is_fresh(snapshot.observed_at, timedelta(days=30), inclusive=True)
                            else None)
            if resale_price:
                resale_price.update(price_origin='resale_snapshot', is_purchase_quote=False)
    
    current_average = current_adaptive.get('average_fps')
    upgraded_average = (after_adaptive or {}).get('average_fps')
    current_display = round(current_average) if current_average is not None else None
    upgraded_display = round(upgraded_average) if upgraded_average is not None else None
    explanation = result.limiting_explanation
    if current_display != result.current_fps or upgraded_display != result.upgraded_fps:
        if adaptive_comparison.get('gain_fps') is not None and current_display and upgraded_display is not None:
            gain = upgraded_display - current_display
            explanation = (f'{result.upgrade_name}: {current_display} → {upgraded_display} FPS, '
                           f'изменение {gain:+} FPS ({gain / current_display * 100:+.1f}%) по модели.')
        else:
            explanation = 'Сопоставимый прирост FPS для выбранной замены не определён.'
    return CalculateResponse(
        bottleneck=result.bottleneck,
        current_fps=current_display,
        upgraded_fps=upgraded_display,
        recommendation=result.recommendation,
        avg_price=result.avg_price,
        within_budget=result.within_budget,
        upgrade_component=result.upgrade_component,
        ai_warning=result.ai_warning,
        current_component_price=result.current_component_price,
        total_budget=result.total_budget,
        mode=result.mode,
        is_maxed_out=result.is_maxed_out,
        upgrade_price=({'avg_price':result.avg_price, 'price_source':'Сумма комплектующих', 'price_origin':'platform_total'}
                       if chosen_platform else public_price(prices.get(result.upgrade_id))),
        upgrade_name=result.upgrade_name,
        upgrade_id=result.upgrade_id,
        target_fps=payload.target_fps,
        current_fps_outlook=outlook(current_display, gpu.name) if current_display is not None else None,
        upgraded_fps_outlook=outlook(upgraded_display, result.upgrade_name if result.upgrade_id and result.bottleneck.value == 'GPU' else gpu.name) if upgraded_display is not None else None,
        fps_v2_evidence=fps_v2_evidence,
        fps_v3_evidence=fps_v3_evidence,
        fps_v4_evidence=fps_v4_evidence,
        fps_result={'current': current_adaptive, 'after': after_adaptive, **adaptive_comparison},
        target_reached=(after_adaptive.get('average_fps') >= payload.target_fps
                        if after_adaptive and after_adaptive.get('average_fps') is not None else None),
        compatibility_notes=chosen_platform['compatibility_notes'] if chosen_platform else (
            ["Совпадение сокета проверено. Поддержку CPU, BIOS, тип RAM и питание проверьте по модели материнской платы."]
            if result.upgrade_id and result.bottleneck.value == "CPU" else
            ["Проверьте мощность и разъёмы БП, длину видеокарты и свободное место в корпусе."]
            if result.upgrade_id else []
        ),
        alternatives=alternatives,
        limiting_explanation=explanation,
        price_search_status=statuses,
        price_search_summary=upgrade_search_summary(statuses, prices, resale_quotes,
            payload.price_sources, search_started, {h.id: h.name for h in all_hw}) if payload.refresh_avito_prices else [],
        resale_price=resale_price,
        cash_budget=payload.budget,
        net_upgrade_cost=max(0, result.avg_price-result.current_component_price) if result.avg_price and resale_status != 'unavailable' else None,
        upgrade_kind='platform' if chosen_platform else 'single' if result.upgrade_id else None,
        upgrade_parts=chosen_platform['parts'] if chosen_platform else [],
        platform_upgrade_note=platform_note,
        resale_status=resale_status,
        resale_notice=resale_notice,
    )
