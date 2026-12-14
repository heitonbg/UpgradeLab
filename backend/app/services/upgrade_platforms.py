"""Price a platform change as a complete CPU/board/RAM/cooler package."""
from types import SimpleNamespace
from datetime import timedelta
from app.core.price_time import is_fresh
import json
import re

from app.services.automatic_builds import (board_matches, memory_matches, memory_configuration, memory_candidates,
                                          memory_speed_rank, cpu_board_matches, part)
from app.services.assembly_policy import cooling_requirement, cpu_turbo_power
from app.services.platform_quality import board_priority, board_profile, case_profile, platform_priority
from app.services.component_quality import quality_check
from app.services.calculator import meaningful_upgrade
from app.services.performance import estimate_fps, fps_outlook
from app.services.prices import public_price
from app.services.upgrade_prices import upgrade_market_rows
from app.db.models import StoreOffer
from app.services.physical_fit import physical_fit
from app.services.search_budget import checkpoint


def nearby_budget_shortfall(budget, shortfall):
    # A small stretch can be actionable after a sale. Far more expensive
    # hardware must not appear as the only result of a strict-budget search.
    return budget is not None and budget > 0 and 0 < shortfall <= max(5000, round(budget * .10))


def platform_choices(payload, db, hardware, prices, current_cpu, gpu, current_fps, total_budget, predictor=None,
                     *, replacement_gpu=None, market_rows=None):
    from app.services.technical_evidence import psu_status
    selected = payload.selected_platform.model_dump() if payload.selected_platform else None
    selected_gpu_id = selected.get('gpu_id') if selected else None
    if selected and selected_gpu_id != getattr(replacement_gpu, 'id', None):
        return []
    gpu_quote = prices.get(replacement_gpu.id) if replacement_gpu else None
    if replacement_gpu and (gpu_quote is None or not public_price(gpu_quote).get('is_purchase_quote')):
        return []
    rows = upgrade_market_rows(db, payload.price_sources) if market_rows is None else market_rows
    installed_case = db.get(StoreOffer, payload.current_case_offer_id) if payload.current_case_offer_id else None
    if installed_case is None and (case_name := payload.installed_models.get('case')):
        installed_case = SimpleNamespace(name=case_name, attributes='{}', category='case')
    gpu_offer_id = getattr(gpu_quote, 'offer_id', None)
    replacement_gpu_offer = db.get(StoreOffer, gpu_offer_id) if gpu_offer_id else None
    fitted_gpu = replacement_gpu_offer or SimpleNamespace(name=(replacement_gpu or gpu).name, attributes='{}')
    installed_psu = db.get(StoreOffer, payload.current_psu_offer_id) if payload.current_psu_offer_id else None
    if installed_psu is None and (psu_name := payload.installed_models.get('psu')):
        installed_psu = SimpleNamespace(name=psu_name, attributes='{}', category='psu', condition='new')
    board_rows = [row for row in rows if row.category == 'motherboard']
    memory_rows = memory_candidates([row for row in rows if row.category == 'memory'])
    cooler_rows = [row for row in rows if row.category == 'cooler']
    case_rows = sorted((row for row in rows if row.category == 'case' and
                        (row.id == selected['case_offer_id'] if selected else bool(case_profile(row.name)))),
                       key=lambda row: (row.price_rub, row.id))
    if selected and selected['case_offer_id'] and not case_rows:
        return []
    installed_board = db.get(StoreOffer, payload.current_motherboard_offer_id) if payload.current_motherboard_offer_id else None
    installed_memory = db.get(StoreOffer, payload.current_memory_offer_id) if payload.current_memory_offer_id else None
    installed_cooler = db.get(StoreOffer, payload.current_cooler_offer_id) if payload.current_cooler_offer_id else None
    memory_cache = {}
    cooler_cache = {}
    board_cache = {}
    capacity = payload.ram_manual.capacity_gb if payload.ram_manual else None
    if payload.ram_id:
        ram = next((item for item in hardware if item.id == payload.ram_id), None)
        capacity = ram.ram_capacity_gb if ram else None
    capacity = max(16, capacity or 16)
    profiles = {'AM4': ('DDR4',), 'LGA1200': ('DDR4',), 'LGA1700': ('DDR4', 'DDR5'),
                'AM5': ('DDR5',), 'LGA1851': ('DDR5',)}
    results = []
    if replacement_gpu:
        power_conflict = installed_psu and psu_status(installed_psu, current_cpu, replacement_gpu)['status'] == 'incompatible'
        case_conflict = installed_case and physical_fit(installed_board, fitted_gpu, installed_case,
                                                       installed_psu, installed_cooler)['status'] == 'incompatible'
        if power_conflict or case_conflict:
            bundle = gpu_support_package(payload, current_cpu, replacement_gpu, gpu_quote, fitted_gpu, installed_case,
                                         installed_board, installed_cooler, installed_psu, rows, case_rows,
                                         selected, current_fps, predictor, replace_supply=bool(power_conflict))
            if bundle:
                results.append(bundle)
    for cpu, memory_type in ((item, kind) for item in hardware if item.type == 'CPU'
                             for kind in profiles.get(item.socket, ())):
        checkpoint()
        if cpu.id == current_cpu.id or cpu.id not in prices:
            continue
        if cpu.socket == 'AM4' and not re.search(r'Ryzen\s+[3579]\s+[3-9]\d{3}',cpu.name,re.I):
            continue
        if not selected and re.search(r'\b(?:3200G|3400G)\b', cpu.name, re.I):
            continue
        if selected and cpu.id != selected['cpu_id']:
            continue
        # Every included price must be observed; no synthetic supporting costs.
        quote = prices[cpu.id]
        if quote.market == 'retail_us_converted' or not is_fresh(quote.observed_at, timedelta(days=7), inclusive=True):
            continue
        profile = SimpleNamespace(socket=cpu.socket, ram_type=memory_type, ram_capacity_gb=capacity)
        retained_board = None
        if not selected or selected['motherboard_offer_id'] is None:
            if (installed_board and installed_board.category == 'motherboard'
                    and board_matches(installed_board, profile)
                    and cpu_board_matches(cpu, installed_board, for_new_pair=True)):
                retained_board = installed_board
        if selected and selected['motherboard_offer_id'] is None and retained_board is None:
            continue
        if cpu.socket == current_cpu.socket and cpu.raw_score <= current_cpu.raw_score:
            continue
        board_key=(profile.socket,profile.ram_type)
        if board_key not in board_cache:
            board_cache[board_key]=[row for row in board_rows if board_matches(row,profile)]
        boards = [row for row in board_cache[board_key] if
                  cpu_board_matches(cpu, row, for_new_pair=True) and (not selected or row.id == selected['motherboard_offer_id'])]
        memory_key=(profile.ram_type,profile.ram_capacity_gb)
        if memory_key not in memory_cache:
            memory_cache[memory_key]=[candidate for candidate in memory_rows if memory_matches(candidate,profile)]
        memories = [candidate for candidate in memory_cache[memory_key]
                    if (not selected or candidate.id == selected['memory_offer_id']
                         or getattr(candidate, 'bundle_offer_ids', [candidate.id])[0] == selected['memory_offer_id'])]
        cooler_key=(cpu.socket,cooling_requirement(cpu))
        if cooler_key not in cooler_cache:
            cooler_cache[cooler_key]=[row for row in cooler_rows
                if (quality := quality_check(row,cpu.socket)[0]) and quality['cooling_class'] >= cooler_key[1]]
        coolers = [row for row in cooler_cache[cooler_key]
                   if not selected or row.id == selected['cooler_offer_id']]
        retained_memory = None
        if payload.current_memory_offer_id and (not selected or selected['memory_offer_id'] is None):
            if installed_memory and installed_memory.category == 'memory' and memory_matches(installed_memory, profile):
                retained_memory = installed_memory
        manual_ram = payload.ram_manual
        retain_manual_memory = (
            retained_memory is None and not payload.current_memory_offer_id
            and bool(manual_ram) and manual_ram.type == profile.ram_type
            and manual_ram.capacity_gb >= capacity
            and (not selected or selected['memory_offer_id'] is None)
        )
        if selected and selected['memory_offer_id'] is None and retained_memory is None and not retain_manual_memory:
            continue
        retained_cooler = None
        if payload.current_cooler_offer_id and (not selected or selected['cooler_offer_id'] is None):
            installed = installed_cooler
            quality = quality_check(installed, cpu.socket)[0] if installed and installed.category == 'cooler' else None
            if quality and quality['cooling_class'] >= cooling_requirement(cpu):
                retained_cooler = installed
        if selected and selected['cooler_offer_id'] is None and retained_cooler is None:
            continue
        if (not boards and retained_board is None) or (not memories and retained_memory is None and not retain_manual_memory) or (not coolers and retained_cooler is None):
            continue
        def historical(row):
            data = json.loads(row.attributes)
            return row.origin in ('feed','product_page') or bool(data.get('last_verified_price')) or data.get('price_verification',{}).get('status') == 'verified'
        # A cheap raw search price must not replace known page observations of
        # complete coolers (the earlier 846-ruble search mismatch, for example).
        reliable_coolers = [row for row in coolers if historical(row)]
        if reliable_coolers:
            coolers = reliable_coolers
        if installed_case and not (selected and selected['case_offer_id']):
            fitted_boards = [row for row in boards
                             if physical_fit(row, fitted_gpu, installed_case, None, None)['status'] != 'incompatible']
            fitted_coolers = [row for row in coolers
                              if physical_fit(None, None, installed_case, None, row)['status'] != 'incompatible']
            boards = fitted_boards or (boards if case_rows else [])
            coolers = fitted_coolers or (coolers if case_rows else [])
            if (not case_rows and retained_cooler
                    and physical_fit(None, None, installed_case, None, retained_cooler)['status'] == 'incompatible'):
                retained_cooler = None
            if (not boards and retained_board is None) or (not coolers and retained_cooler is None):
                continue
        board = retained_board or min(boards, key=lambda row: (row.price_rub, row.id))
        memory = None if retain_manual_memory else retained_memory or min(memories, key=lambda row: (row.price_rub, row.id))
        cooler = retained_cooler or min(coolers, key=lambda row: (row.price_rub, row.id))
        if not selected:
            baseline = quote.price_rub + getattr(memory, 'price_rub', 0) * (retained_memory is None)
            baseline += (board.price_rub if retained_board is None else 0) + (cooler.price_rub if retained_cooler is None else 0)
            baseline += gpu_quote.price_rub if gpu_quote else 0
            allowance = round(baseline * .08)
            if total_budget is not None:
                allowance = min(allowance, max(0, total_budget - baseline))
            sustained = (cpu_turbo_power(cpu) or 0) >= 150 or cooling_requirement(cpu) >= 3
            if retained_board is None:
                chosen = min((row for row in boards if row.price_rub <= board.price_rub + allowance),
                             key=lambda row: (-board_priority(board_profile(row.name), sustained), row.price_rub, row.id))
                allowance -= chosen.price_rub - board.price_rub
                board = chosen
            if retained_cooler is None and sustained:
                chosen = min((row for row in coolers if row.price_rub <= cooler.price_rub + allowance),
                             key=lambda row: (-quality_check(row, cpu.socket)[0]['cooling_class'], row.price_rub, row.id))
                allowance -= chosen.price_rub - cooler.price_rub
                cooler = chosen
            if memory and retained_memory is None:
                memory = min((row for row in memories if row.price_rub <= memory.price_rub + allowance),
                             key=lambda row: (-memory_speed_rank(memory_configuration(row)), row.price_rub, row.id))
        memory_info = {'capacity_gb':manual_ram.capacity_gb} if retain_manual_memory else memory_configuration(memory)
        # RAM selection affects compatibility and price, never the FPS estimate.
        prediction = predictor(cpu) if predictor else None
        fps = prediction.get('average_fps') if predictor else estimate_fps(cpu.raw_score, gpu.raw_score, gpu.name, payload.game, payload.mode, 1.0, cpu.name)
        if fps is None:
            continue
        fps_improves = meaningful_upgrade(current_fps, fps)
        # With the same GPU, a platform migration can still be useful when the estimate is GPU-bound.
        # Ignore up to 5% model noise; this option does not claim an FPS gain.
        platform_only = (not replacement_gpu and cpu.socket != current_cpu.socket
                         and cpu.raw_score >= current_cpu.raw_score * 1.20
                         and fps >= current_fps * 0.95 and not fps_improves)
        if not platform_only and not fps_improves:
            continue
        cpu_part = {'type': 'CPU', 'name': cpu.name, 'price': quote.price_rub,
                    **{key: value for key, value in public_price(quote).items() if key != 'avg_price'}}
        parts = [cpu_part]
        if retained_board is None:
            parts.append(part(board))
        if retained_memory is None and not retain_manual_memory:
            parts.append(part(memory))
        if retained_cooler is None:
            parts.append(part(cooler))
        for item in parts:
            item['price_verified_at'] = None
            item['price_status'] = 'unconfirmed'
        if replacement_gpu:
            parts.append({'type': 'GPU', 'name': replacement_gpu.name, 'price': gpu_quote.price_rub,
                          **{k: v for k, v in public_price(gpu_quote).items() if k != 'avg_price'}})
        selected_psu_id = selected.get('psu_offer_id') if selected else None
        selected_psu = None
        current_psu = None
        current_power = {'status':'unknown','reason':'current_psu_not_provided'}
        if selected_psu_id is not None:
            selected_psu = next((row for row in rows if row.category == 'psu' and row.id == selected_psu_id), None)
            if selected_psu is None or psu_status(selected_psu, cpu, replacement_gpu or gpu)['status'] != 'compatible':
                continue
            parts.append(part(selected_psu))
        if installed_psu and selected_psu is None:
            current_psu = installed_psu
            if current_psu.category != 'psu':
                continue
            current_power = psu_status(current_psu, cpu, replacement_gpu or gpu)
            if current_power['status'] == 'incompatible':
                supplies = [row for row in rows if row.category == 'psu'
                            and psu_status(row, cpu, replacement_gpu or gpu)['status'] == 'compatible'
                            and (case_rows or physical_fit(None, None, installed_case, row, None)['status'] != 'incompatible')]
                if not supplies:
                    continue
                selected_psu = min(supplies, key=lambda row: (row.price_rub, row.id))
                parts.append(part(selected_psu))
        power_evidence = psu_status(selected_psu, cpu, replacement_gpu or gpu) if selected_psu else current_power
        physical = physical_fit(board, fitted_gpu, installed_case, selected_psu or current_psu, cooler)
        replacement_case = None
        if physical['status'] == 'incompatible' or selected and selected['case_offer_id']:
            for candidate in case_rows:
                physical = physical_fit(board, fitted_gpu, candidate, selected_psu or current_psu, cooler)
                if physical['status'] != 'incompatible':
                    replacement_case = candidate
                    parts.append(part(candidate, case_profile(candidate.name)))
                    break
            if replacement_case is None:
                continue
        retained = []
        if retained_board:
            retained.append({'type':'motherboard','name':retained_board.name})
        if retained_memory:
            retained.append({'type':'memory','name':retained_memory.name})
        if retain_manual_memory:
            retained.append({'type':'memory','name':payload.installed_models.get('memory') or f'{manual_ram.type}, {manual_ram.capacity_gb} ГБ',
                             'verification':{'status':'unknown','reason':'memory_specs_user_provided'}})
        if retained_cooler:
            retained.append({'type':'cooler','name':retained_cooler.name})
        if not replacement_gpu:
            retained.append({'type':'GPU','name':gpu.name})
        if not selected_psu:
            retained.append({'type':'psu','name':'Текущий блок питания',
                             'verification':power_evidence})
        retained.append({'type':'storage','name':'Текущий накопитель'})
        if replacement_case is None:
            retained.append({'type':'case','name':installed_case.name if installed_case else 'Текущий корпус'})
        price = sum(item['price'] for item in parts)
        memory_offer_id = getattr(memory, 'bundle_offer_ids', [memory.id])[0] if memory else None
        selection = {'cpu_id': cpu.id, 'motherboard_offer_id': None if retained_board else board.id,
                     'memory_offer_id': None if retained_memory or retain_manual_memory else memory_offer_id, 'cooler_offer_id': None if retained_cooler else cooler.id}
        if replacement_gpu:
            selection['gpu_id'] = replacement_gpu.id
        key = 'platform:' + ':'.join(str(value) for value in selection.values())
        selection.setdefault('gpu_id', None)
        selection['psu_offer_id'] = selected_psu.id if selected_psu else None
        if selected_psu:
            key += ':' + str(selected_psu.id)
        selection['case_offer_id'] = replacement_case.id if replacement_case else None
        if replacement_case:
            key += ':case:' + str(replacement_case.id)
        shortfall = max(0, price-total_budget) if payload.budget is not None else 0
        # A user-entered platform resale estimate explicitly asks us to compare
        # full platform packages against cash + sale proceeds. Keep the closest
        # complete package visible even when it still needs a larger top-up;
        # it remains non-selectable until the cash budget actually covers it.
        manual_platform_sale = payload.expected_platform_sale_price is not None
        if not selected and shortfall and not manual_platform_sale and (
                platform_only or not nearby_budget_shortfall(total_budget, shortfall)):
            continue
        results.append({'key': key, 'id': cpu.id, 'kind': 'platform', 'component': 'CPU',
                        'platform_only': platform_only,
                        'name': cpu.name, 'price': price, 'fps': fps, 'gain': fps-current_fps,
                        'target_reached': fps >= payload.target_fps,
                        'prediction': prediction,
                        'fps_outlook': None if predictor else fps_outlook(fps, gpu.name, payload.game, payload.mode),
                        'parts': parts, 'platform_selection': selection,
                        'retained_parts': retained,
                        'compatibility_status': 'unknown',
                        'compatibility_checks': {
                            'power': power_evidence,
                            'bios': {'status':'unknown','reason':'bios_version_not_provided'},
                            'physical': physical,
                        },
                        'socket': cpu.socket, 'ram_type': profile.ram_type,
                        'platform_quality': (platform_priority(cpu.socket, memory_type, total_budget or price)
                                             + board_priority(board_profile(board.name), cooling_requirement(cpu) >= 3)),
                        'ram_capacity_gb': memory_info['capacity_gb'],
                        'budget_shortfall': shortfall, 'selection_allowed': shortfall == 0,
                        'compatibility_notes': [
                            f'Переход с {current_cpu.socket or "неизвестного сокета"} на {cpu.socket}: покупаемые и сохраняемые детали указаны в составе комплекта.',
                            (f'Видеокарта заменяется на {replacement_gpu.name}. Перед покупкой проверьте БП, разъёмы и размеры корпуса.'
                             if replacement_gpu else f'Видеокарта {gpu.name} сохраняется. Проверьте БП и размеры корпуса.'),
                            ('Память сохранена по указанным типу и объёму. Проверьте поддержку модулей платой, BIOS и габариты.' if retain_manual_memory else
                             'Сокет, тип и объём RAM, поколение CPU и крепление кулера проверены по доступным данным. Версию BIOS и габариты проверьте перед покупкой.'),
                            'Цены — предварительная оценка по наблюдениям за 7 дней, не подтверждение текущего наличия.']})
    if selected:
        return results
    if not results:
        return []
    if payload.expected_platform_sale_price is not None:
        affordable_results = [item for item in results if item['selection_allowed']]
        over_budget_results = sorted(
            (item for item in results if not item['selection_allowed']),
            key=lambda item: (item['budget_shortfall'], -item['fps'], item['price'], item['id']))[:3]
        results = [*affordable_results, *over_budget_results]
    from app.services.performance_frontier import performance_frontier
    affordable = performance_frontier(
        [item for item in results if item['selection_allowed'] and not item['platform_only']],
        cost=lambda item: item['price'], fps=lambda item: item['fps'])
    reached = [item for item in affordable if item['target_reached']]
    primary = min(reached, key=lambda item: (item['price'], -item['fps'])) if reached else (
        max(affordable, key=lambda item: (item['fps'], -item['price'])) if affordable else None)
    cpu_scores = {cpu.id: cpu.raw_score for cpu in hardware if cpu.type == 'CPU'}
    fastest = max(affordable, key=lambda item: (item['fps'], cpu_scores.get(item['id'], 0), -item['price'])) if affordable else primary
    value = max(affordable, key=lambda item: (item['gain'] / item['price'], item['fps']), default=None)
    stretch = performance_frontier([item for item in results if not item['selection_allowed']],
                                   cost=lambda item: item['price'], fps=lambda item: item['fps'])
    platform_update = min((item for item in results if item['platform_only'] and item['selection_allowed']),
                          key=lambda item: (item['price'], -item['fps']), default=None)
    ordered = [item for item in [primary, value, platform_update, fastest, *affordable, *stretch] if item is not None]
    choices, seen = [], set()
    for item in ordered:
        if item['key'] not in seen:
            choices.append(item)
            seen.add(item['key'])
        if len(choices) == 3:
            break
    return choices


def gpu_support_package(payload, cpu, gpu, quote, gpu_offer, case, board, cooler, installed_psu, rows, cases,
                        selected, current_fps, predictor, *, replace_supply):
    """Keep the CPU platform when the new GPU needs a different PSU or case."""
    from app.services.technical_evidence import psu_status
    if selected and (selected['cpu_id'] != cpu.id or any(selected[key] for key in
                     ('motherboard_offer_id', 'memory_offer_id', 'cooler_offer_id'))
                     or replace_supply != bool(selected['psu_offer_id'])):
        return None
    prediction = predictor(cpu) if predictor else None
    fps = (prediction or {}).get('average_fps')
    if fps is None or not meaningful_upgrade(current_fps, fps):
        return None
    supply = None
    if replace_supply:
        compatible = (row for row in rows if row.category == 'psu'
                      and (not selected or row.id == selected['psu_offer_id'])
                      and psu_status(row, cpu, gpu)['status'] == 'compatible')
        supply = min(compatible, key=lambda row: (row.price_rub, row.id), default=None)
        if supply is None:
            return None
    checked_supply = supply or installed_psu
    physical = physical_fit(board, gpu_offer, case, checked_supply, cooler)
    replacement_case = None
    if physical['status'] == 'incompatible' or selected and selected['case_offer_id']:
        for candidate in cases:
            physical = physical_fit(board, gpu_offer, candidate, checked_supply, cooler)
            if physical['status'] != 'incompatible':
                replacement_case = candidate
                break
        if replacement_case is None:
            return None
    parts = [{'type': 'GPU', 'name': gpu.name, 'price': quote.price_rub,
              **{key: value for key, value in public_price(quote).items() if key != 'avg_price'}}]
    parts.extend(part(row) for row in (supply, replacement_case) if row is not None)
    price = sum(item['price'] for item in parts)
    if len(parts) == 1 or payload.budget is not None and price > payload.budget:
        return None
    power = psu_status(checked_supply, cpu, gpu) if checked_supply else {'status': 'unknown', 'reason': 'current_psu_not_provided'}
    selection = {'cpu_id': cpu.id, 'gpu_id': gpu.id, 'motherboard_offer_id': None,
                 'memory_offer_id': None, 'cooler_offer_id': None, 'psu_offer_id': supply.id if supply else None,
                 'case_offer_id': replacement_case.id if replacement_case else None}
    return {'key': f'gpu-support:{gpu.id}:{selection["psu_offer_id"]}:{selection["case_offer_id"]}',
            'kind': 'platform', 'id': gpu.id, 'component': 'GPU',
            'name': gpu.name, 'price': price, 'fps': fps, 'gain': fps - current_fps,
            'target_reached': fps >= payload.target_fps, 'prediction': prediction,
            'retains_cpu': True, 'platform_only': False,
            'selection_allowed': True, 'budget_shortfall': 0, 'socket': cpu.socket,
            'platform_selection': selection, 'parts': parts, 'retained_parts': [{'type': 'CPU', 'name': cpu.name}],
            'compatibility_status': physical['status'], 'compatibility_checks': {'power': power, 'physical': physical},
            'compatibility_notes': ['Комплект учитывает детали, необходимые для установки видеокарты.']}


def rational_platform_options(options, target_fps):
    """Choose distinct affordable packages within comparable prediction cohorts."""
    from app.services.assembly_value import useful_forecast_gain
    from app.services.performance_frontier import performance_frontier

    cohorts = {}
    for option in options:
        if not option.get('selection_allowed') or option.get('fps') is None or option.get('platform_only'):
            continue
        prediction = option.get('prediction') or {}
        details = prediction.get('technical_details') or {}
        cohort = (prediction.get('result_type'), details.get('status'), details.get('method'))
        cohorts.setdefault(cohort, []).append(option)
    frontier = []
    for cohort in cohorts.values():
        frontier.extend(performance_frontier(cohort, cost=lambda item: item['price'],
                                             fps=lambda item: item['fps']))
    if not frontier:
        return []
    # Rank each cohort independently. Avoid promoting a cheaper estimate of a
    # different kind solely through its numerical FPS.
    def evidence_rank(cohort):
        result_type, status, method = cohort
        priorities = {
            "measured_system_fps": 0,
            "estimated_system_fps": 1,
            "gpu_reference_only": 2,
        }
        return (priorities.get(result_type, 3), str(status or ""), str(method or ""))

    primary_cohort = min(cohorts, key=evidence_rank)
    eligible = [item for item in frontier if (
        (item.get('prediction') or {}).get('result_type'),
        ((item.get('prediction') or {}).get('technical_details') or {}).get('status'),
        ((item.get('prediction') or {}).get('technical_details') or {}).get('method'),
    ) == primary_cohort]
    reached = [item for item in eligible if item['fps'] >= target_fps]
    primary = min(reached, key=lambda item: (item['price'], -item['fps'])) if reached else max(
        eligible, key=lambda item: (item['fps'], -item['price']))
    comparable = [item for item in cohorts[primary_cohort] if item['price'] <= primary['price'] * 1.06
                  and item['fps'] >= max(target_fps if reached else 0, primary['fps'] * .97)]
    primary = max(comparable or [primary], key=lambda item: (
        item.get('platform_quality') or 0, -item['price'], item['fps']))
    cheaper = [item for item in eligible if item['price'] <= .94 * primary['price']
               and item['fps'] >= .80 * primary['fps']]
    useful = [item for item in eligible if useful_forecast_gain(
        primary['fps'], item['fps'], item['price'] / max(1, primary['price']))]
    alternatives = [max(cheaper, key=lambda item: (item['gain'] / max(1, item['price']), item['fps']), default=None),
                    max(useful, key=lambda item: (item['fps'], -item['price']), default=None)]
    return [primary, *(item for item in alternatives if item is not None)]
