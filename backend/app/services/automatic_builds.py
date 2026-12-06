"""Select the complete PC with its CPU/GPU, supply and cooler in one budget."""
from app.services.selection_cache import memoized_check
import json
import re
import time
from bisect import bisect_right
from itertools import product
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import Hardware, StoreOffer
from app.schemas.offers import LABELS
from app.services.offers import available_offers, public_offer
from app.services.prices import price_map, public_price
from app.services.component_quality import quality_check
from app.services.storage_compatibility import nvme_board_evidence
from app.services.gaming_selection import gaming_cases, distinct_cases
from app.services.performance import estimate_profile_fps as estimate_fps, fps_outlook
from app.services.assembly_policy import part_limit, psu_requirement, cooling_requirement, prefer_office_build
from app.services.physical_fit import CASE_HEIGHT, cooler_case_clearance, mounting_height, physical_fit


def office_apu(cpu):
    socket = getattr(cpu, 'socket', None)
    intel_models = {
        'LGA1200': '10100|10105|10400|10500|10600|11400|11500|11600',
        'LGA1700': '12100|13100|14100|12400|12500|12600|13400|13500|13600|14400|14500',
    }
    if socket in intel_models:
        return bool(re.fullmatch(
            rf'Intel Core i[35]-(?:{intel_models[socket]})(?: @ [0-9.]+GHz)?',
            cpu.name, re.I))
    if socket not in ('AM4', 'AM5'):
        return False
    return bool(re.search(
        r'\bRyzen\s+[357]\s+(?:PRO[\s-]+)?(?:[456]\d{3}G(?:E|T)?|8[3567]00G(?:E)?)\b',
        cpu.name, re.I))


def legacy_entry_gpu(name):
    return bool(re.search(r'\b(?:GT\s*(?:[4-7]\d{2}|1010|1030)|GTX\s*750(?:\s*TI)?|Radeon\s+(?:HD\s*5450|R5\s*230))\b', name, re.I))


@memoized_check
def attrs(offer):
    return json.loads(offer.attributes)


def board_matches(board, payload):
    from app.services.builds import board_socket
    title, data = board.name.upper(), attrs(board)
    sockets = {re.sub(r'LGA|\s', '', value) for value in re.findall(
        r'\b(?:AM[45]|(?:LGA\s*)?(?:1150|1151|1155|1200|1700))\b', title)}
    socket = data.get('socket') or board_socket(title)
    ram = data.get('ram_type') or next((value for value in ('DDR4', 'DDR5') if value in title), None)
    if ram is None:
        ram = 'DDR4' if re.search(r'\bD4\b',title) else 'DDR5' if re.search(r'\bD5\b',title) else None
    if ram is None and socket in ('AM4', 'AM5', 'LGA1151', 'LGA1200'):
        ram = 'DDR5' if socket == 'AM5' else 'DDR4'
    return (len(sockets) <= 1 and socket == payload.socket and ram == payload.ram_type
            and data.get('form_factor') in (None, 'ATX', 'mATX', 'Mini-ITX'))


@memoized_check
def memory_configuration(memory):
    title, data = memory.name.upper(), attrs(memory)
    ram = data.get('ram_type') or next((r for r in ('DDR4', 'DDR5') if r in title), None)
    if re.search(r'SO[ -]?DIMM|RDIMM|REGISTERED|ECC', title):
        return None
    kit = re.search(r'\b([12])\s*[XХ×]\s*(\d{1,2})(?:\s*(?:GB|ГБ))?\b|\b(2)\s+ПО\s+(\d{1,2})\s*(?:GB|ГБ)', title)
    if kit:
        values = [int(value) for value in kit.groups() if value]
        modules, size = values
        capacity = modules * size
        if data.get('capacity_gb') and data['capacity_gb'] != capacity or data.get('modules') and data['modules'] != modules:
            return None
    else:
        capacity = data.get('capacity_gb') or next((int(n) for n in re.findall(r'\b(\d{1,3})\s*(?:GB|ГБ)', title)), 0)
        modules = data.get('modules') or (2 if re.search(r'KIT|КОМПЛЕКТ|ДВЕ ПЛАНКИ|2\s*ШТ', title) else 1)
    speed = data.get('speed_mhz') or data.get('frequency_mhz')
    try:
        speed = int(speed) if speed else None
    except (TypeError, ValueError):
        match = re.search(r'\b(\d{4,5})\b', str(speed))
        speed = int(match.group(1)) if match else None
    if not speed:
        match = re.search(r'(?:DDR[45][ -]?)?(\d{4,5})\s*(?:MHZ|MT/S)?', title)
        speed = int(match.group(1)) if match and int(match.group(1)) >= 1600 else None
    return {'ram_type': ram, 'capacity_gb': capacity, 'modules': modules,
            'speed_mt_s': int(speed) if speed else None,
            'dual_channel_potential': bool(modules >= 2),
            'factory_kit': bool(modules >= 2 and re.search(r'\bKIT\b|КОМПЛЕКТ|\b2\s*[XХ×]\s*\d+', title)
                                and 'ДВА ОТДЕЛЬНЫХ МОДУЛЯ' not in title),
            'specification_confidence': 'declared' if data.get('capacity_gb') or data.get('modules') else 'parsed_from_title'}


def memory_shortlist(items, limit=32):
    """Keep RAM choices across capacity/module/speed/price bands, then Pareto-prune.

    A missing speed stays unknown and is never treated as a fast DIMM.
    """
    candidates = [(item, memory_configuration(item)) for item in items]
    candidates = [(item, cfg) for item, cfg in candidates if cfg]
    frontier = []
    for item, cfg in candidates:
        speed = cfg['speed_mt_s'] or 0
        dominated = any(
            other.price_rub <= item.price_rub
            and other_cfg['capacity_gb'] >= cfg['capacity_gb']
            and (other_cfg['modules'] >= cfg['modules'])
            and (other_cfg['speed_mt_s'] or 0) >= speed
            and (other.price_rub < item.price_rub
                 or other_cfg['capacity_gb'] > cfg['capacity_gb']
                 or other_cfg['modules'] > cfg['modules']
                 or (other_cfg['speed_mt_s'] or 0) > speed)
            for other, other_cfg in candidates if other.id != item.id)
        if not dominated:
            frontier.append((item, cfg))
    # Keep a few useful representatives per structural class and price region;
    # this is deliberately wider than the old six cheapest offer cutoff.
    picked = {}
    groups = {}
    for item, cfg in frontier:
        key = (cfg['capacity_gb'], cfg['modules'])
        groups.setdefault(key, []).append((item, cfg))
    for group in groups.values():
        if len(picked) >= limit:
            break
        group.sort(key=lambda pair: (pair[0].price_rub, -(pair[1]['speed_mt_s'] or 0), pair[0].id))
        for pair in (group[0], max(group, key=lambda pair: (pair[1]['speed_mt_s'] or 0, -pair[0].price_rub, -pair[0].id))):
            if len(picked) >= limit:
                break
            picked[pair[0].id] = pair[0]
    for item, _ in sorted(frontier, key=lambda pair: (pair[0].price_rub, pair[0].id)):
        if len(picked) >= limit:
            break
        picked.setdefault(item.id, item)
    return sorted(picked.values(), key=lambda item: (item.price_rub, item.id))


def cpu_gaming_percentile(cpu, total_scores, per_core_scores, socket):
    """Conservative CPU hardware proxy, not Single Thread or game FPS."""
    total = bisect_right(total_scores, cpu.raw_score) / max(1, len(total_scores))
    if socket not in ('AM4', 'AM5') or not cpu.cores or cpu.cores <= 0 or not per_core_scores:
        return {'total': total, 'per_core': None, 'effective': total}
    per_core = bisect_right(per_core_scores, cpu.raw_score / cpu.cores) / len(per_core_scores)
    return {'total': total, 'per_core': per_core, 'effective': min(total, per_core)}


def storage_shortlist(items, evidence, limit=8):
    """Keep price/capacity/interface alternatives before full-build pricing."""
    groups = {}
    for item in items:
        spec = evidence[item.id]
        key = (item.source, spec['interface'], spec['capacity_gb'])
        groups.setdefault(key, []).append(item)
    choices = []
    for group in groups.values():
        choices.append(min(group, key=lambda item: (item.price_rub, item.id)))
    choices.sort(key=lambda item: (item.price_rub, item.id))
    frontier = []
    for item in choices:
        spec = evidence[item.id]
        if any(other.id != item.id and other.source == item.source and other.price_rub <= item.price_rub
               and evidence[other.id]['capacity_gb'] >= spec['capacity_gb']
               and evidence[other.id]['interface'] == spec['interface']
               and (other.price_rub < item.price_rub or
                    evidence[other.id]['capacity_gb'] > spec['capacity_gb'])
               for other in choices):
            continue
        frontier.append(item)
    nvme = next((item for item in frontier if evidence[item.id]['interface'] == 'NVMe'), None)
    shortlist = frontier[:limit]
    if nvme is not None and limit > 1 and nvme not in shortlist:
        shortlist[-1] = nvme
    return shortlist


def memory_candidates(items):
    """Pair identical sticks only when a current catalog row confirms quantity >= 2."""
    result = list(items)
    for item in items:
        data = attrs(item)
        stock = data.get('catalog_import', {})
        cfg = memory_configuration(item)
        if (item.origin != 'catalog_import' or stock.get('availability') != 'in_stock'
                or not isinstance(stock.get('quantity'), int) or stock['quantity'] < 2
                or not cfg or cfg['modules'] != 1 or cfg['capacity_gb'] not in (4, 8, 16, 32)):
            continue
        combined = dict(data)
        combined.update({'capacity_gb': cfg['capacity_gb'] * 2, 'modules': 2,
                         'ram_type': cfg['ram_type'],
                         **({'speed_mhz': cfg['speed_mt_s']} if cfg['speed_mt_s'] else {})})
        result.append(SimpleNamespace(
            id=-item.id, source=item.source, url=item.url,
            name=f"2×{cfg['capacity_gb']} GB ({item.name}; два отдельных модуля из одной позиции)",
            category=item.category, price_rub=item.price_rub * 2, condition=item.condition,
            hardware_id=item.hardware_id, observed_at=item.observed_at, origin=item.origin,
            attributes=json.dumps(combined), bundle_offer_ids=[item.id], bundle_quantity=2))
    return result


def memory_matches(memory, payload):
    config = memory_configuration(memory)
    return bool(config and config['ram_type'] == payload.ram_type and config['capacity_gb'] >= payload.ram_capacity_gb
                and config['modules'] == 2)


def memory_quality(config, requested_capacity):
    """Declared capacity/module proxy, never an FPS uplift.

    Speed remains a separate known/unknown field and is only a tie-breaker;
    an unknown rate cannot score as either slow or fast.
    """
    capacity = min(config['capacity_gb'], 32) / min(max(requested_capacity, 16), 32)
    return (max(.01, min(1.0, capacity)) * (config['modules'] / 2)) ** .5


def ordered_hardware_pairs(cpus, gpus, prices, prioritize_gpu=False):
    """Put expensive-GPU/low-cost-CPU pairs first for GPU-bound performance searches.

    The optimizer has a time bound. Without this ordering it can spend that
    budget on database-order CPU/GPU pairs before ever examining the strongest
    affordable GPUs. The final rank still considers every feasible pair found.
    """
    pairs = list(product(cpus, gpus))
    if prioritize_gpu:
        pairs.sort(key=lambda pair: (
            -pair[1].raw_score,
            prices[pair[1].id].price_rub,
            prices[pair[0].id].price_rub,
            -pair[0].raw_score,
            pair[0].id,
            pair[1].id,
        ))
    return pairs


def gaming_pair_budget_guard(hardware):
    """Catalog-relative CPU floor for automatic gaming builds with stronger GPUs."""
    from app.services.hardware_matching import model_key

    scores = {(row.type, model_key(row.name)): row.raw_score
              for row in hardware if row.raw_score > 0}
    tiers = (
        ('GeForce RTX 5070', 'AMD Ryzen 5 7500F'),
        ('GeForce RTX 3070', 'Intel Core i5-12400F'),
    )
    floors = [
        (gpu_score, cpu_score)
        for gpu_name, cpu_name in tiers
        if (gpu_score := scores.get(('GPU', model_key(gpu_name))))
        and (cpu_score := scores.get(('CPU', model_key(cpu_name))))
    ]

    def accepts(cpu, gpu):
        return all(cpu.raw_score >= cpu_floor
                   for gpu_floor, cpu_floor in floors if gpu.raw_score >= gpu_floor)

    return accepts


def cpu_board_matches(cpu, board, *, for_new_pair=False):
    if for_new_pair and re.search(r'\b(?:i[3579][ -]*\d{4,5}|Core\s+Ultra\s+[579]\s+\d{3})K(?:F|S)?\b', cpu.name, re.I):
        chipsets = {'LGA1151': r'Z(?:170|270|370|390)', 'LGA1200': r'Z(?:490|590)',
                    'LGA1700': r'Z(?:690|790)', 'LGA1851': r'Z890'}
        supported = chipsets.get(getattr(cpu, 'socket', None))
        if supported and not re.search(r'\b(?:' + supported + r')(?:M|I|E)?\b', board.name, re.I):
            return False
    if re.search(r'\b(?:A520|B550)M?\b', board.name, re.I):
        return (bool(re.search(r'Ryzen\s+[3579]\s+(?:[3-9]\d{3}|\d{5})', cpu.name, re.I))
                and not re.search(r'\b(?:3200G|3400G)\b', cpu.name, re.I))
    intel = re.search(r'\bi[3579][ -]*(\d{4,5})', cpu.name, re.I)
    if intel:
        number=int(intel[1])
        if re.search(r'\b(?:H110|H170|H270|B150|B250|Z170|Z270)(?:M|I)?\b',board.name,re.I):
            return 6000<=number<8000
        if re.search(r'\b(?:H310|H370|B360|B365|Z370|Z390)(?:M|I)?\b',board.name,re.I):
            return 8000<=number<10000
        if 11000<=number<12000 and re.search(r'\b(?:H410|B460)(?:M|I)?\b',board.name,re.I):
            return False
    return True


def part(offer, quality=None, board=None):
    if quality and quality.get('interface') == 'NVMe':
        quality = {**quality, 'board_compatibility': nvme_board_evidence(board)}
    offer_id = offer.bundle_offer_ids[0] if getattr(offer, 'bundle_offer_ids', None) else offer.id
    return {'type': offer.category, 'name': offer.name, 'price': offer.price_rub, 'offer_id': offer_id,
            **({'quantity': offer.bundle_quantity, 'purchase_note': 'Два одинаковых модуля по подтверждённому остатку одной позиции; это не заводской комплект.'} if getattr(offer, 'bundle_quantity', None) else {}),
            'price_source': 'Справочная оценка' if offer.source=='reference' else LABELS[offer.source], 'price_date': public_offer(offer)['observed_at'],
            'price_url': offer.url, 'price_market': 'used_ru' if offer.condition == 'used' else 'retail_ru',
            'price_verified_at': public_offer(offer).get('price_verified_at'),
            **({'purchase_warning': 'Б/у SSD: перед покупкой запросите SMART, объём записей и проверку полного объёма. Состояние продавца автоматически не подтверждено.'} if quality and quality.get('condition') == 'used' else {}),
            **({'quality': quality} if quality else {})}


def unique_models(offers, limit, key_fn=None):
    result, seen = [], set()
    for offer in offers:
        key = key_fn(offer) if key_fn else re.sub(r'\W', '', offer.name.lower())
        if key not in seen:
            seen.add(key)
            result.append(offer)
        if len(result) >= limit:
            break
    return result


def expedition_33_gpu_floor(payload, hardware):
    """Use the weakest published minimum GPU as a screening floor, not a 1440p target."""
    from app.services.hardware_matching import model_key

    game = str(getattr(payload.game, 'value', payload.game)).casefold()
    if payload.workload != 'gaming' or not payload.mode.value.startswith(('1440p_', '4k_')):
        return None
    games = (game, *(str(title).casefold() for title in payload.additional_games))
    if not any('clair obscur' in title or 'expedition 33' in title for title in games):
        return None
    # https://store.steampowered.com/app/1903340/Clair_Obscur_Expedition_33/
    minimum_models = {model_key(name) for name in (
        'GeForce GTX 1060', 'GeForce GTX 1060 6GB', 'Radeon RX 5600 XT', 'Intel Arc A380',
    )}
    return min((row.raw_score for row in hardware if row.type == 'GPU' and row.raw_score > 0
                and model_key(row.name) in minimum_models), default=None)

def assemble_auto(payload, db, allowed_offer_ids=None, preferred_source=None, flexible=False, observed=False, *, inventory_rows=None):
    from app.services.builds import build_options, desktop_gpu
    from app.services.fps_engine_v4 import supported_profile
    game_profile = supported_profile(payload.game)
    game_name = payload.game.value if hasattr(payload.game, 'value') else str(payload.game)
    rank_by_forecast = (payload.workload == 'gaming' and payload.selection_policy == 'target_fps'
                        and payload.objective != 'economy')
    if rank_by_forecast or (payload.workload == 'gaming' and payload.selection_policy == 'target_fps'
                            and game_profile is not None):
        flexible=True
        preferred_source=None
    pool = {category: [] for category in ('motherboard', 'memory', 'storage', 'psu', 'cooler', 'case')}
    evidence = {}
    if inventory_rows is None:
        inventory_rows = available_offers(db, payload.price_sources, include_unavailable=observed)
    for offer in inventory_rows:
        if allowed_offer_ids is not None and offer.id not in allowed_offer_ids:
            continue
        if offer.category not in pool:
            continue
        if offer.category in ('storage', 'psu', 'cooler'):
            quality, _ = quality_check(offer, payload.socket)
            if quality is None:
                continue
            evidence[offer.id] = quality
        pool[offer.category].append(offer)
    for category in pool:
        # RAM alternatives must survive to the complete-build budget check;
        # the fixed category share used to discard kits before optimization.
        limit = payload.budget if flexible or category in ('memory', 'storage') else part_limit(category, payload.budget, flexible=False)
        pool[category] = [offer for offer in pool[category] if offer.price_rub <= limit]
        if not pool[category]:
            labels = {'storage': 'внутреннего SSD', 'psu': 'проверенного блока питания', 'cooler': 'комплектного кулера',
                      'motherboard': 'материнской платы', 'memory': 'комплекта памяти', 'case': 'корпуса'}
            raise HTTPException(400, f"Не найдено подходящих предложений {labels[category]} в пределах {limit:,} ₽ для бюджета {payload.budget:,} ₽. Расширьте площадки или измените параметры. Более дорогая деталь не подставляется за счёт видеокарты.")
    def shortlist(items, limit, key_fn=None):
        chosen=unique_models(items,limit,key_fn)
        if preferred_source:
            for item in unique_models([item for item in items if item.source==preferred_source],3,key_fn):
                if item not in chosen:chosen.append(item)
        return chosen
    boards = shortlist([item for item in pool['motherboard'] if board_matches(item, payload)], 12)
    memory = memory_shortlist([item for item in memory_candidates(pool['memory']) if memory_matches(item, payload)])
    cases = gaming_cases(pool['case'], payload.budget, payload.case_style, flexible=flexible)
    if payload.selected_case_offer_id is not None:
        cases = [item for item in cases if item.id == payload.selected_case_offer_id]
    cases = distinct_cases(cases)
    if preferred_source:
        for item in distinct_cases(gaming_cases([item for item in pool['case'] if item.source==preferred_source],payload.budget,payload.case_style,flexible=flexible))[:3]:
            if (payload.selected_case_offer_id is None or item.id == payload.selected_case_offer_id) and item not in cases:
                cases.append(item)
    if not boards or not memory or not cases:
        raise HTTPException(400, 'В найденных предложениях нет подходящей платы, настольной памяти нужного объёма или корпуса в бюджете.')
    case_options = shortlist(cases, 3)
    # Keep a few taller alternatives even when inexpensive compact cases fill the shortlist.
    measurable_cases = [(height, case) for case in cases if (height := mounting_height(case, CASE_HEIGHT)) is not None]
    taller_cases = sorted(measurable_cases, key=lambda item: (-item[0], item[1].price_rub))[:3]
    case_options.extend(case for _, case in taller_cases if case not in case_options)
    bases = []
    for board in boards:
        from app.services.technical_evidence import storage_status
        storage = [item for item in pool['storage'] if evidence[item.id]['capacity_gb'] >= (payload.minimum_storage_gb or 0) and storage_status(board,item)['status']!='incompatible' and (evidence[item.id]['interface'] != 'NVMe' or nvme_board_evidence(board))]
        if not storage:
            continue
        drives = storage_shortlist(storage, evidence)
        for ram, drive, case in product(memory, drives, case_options):
            board_format = attrs(board).get('form_factor')
            if attrs(case).get('board_formats') and board_format and board_format not in attrs(case)['board_formats']:
                continue
            base = [board, ram, drive, case]
            bases.append((sum(item.price_rub for item in base), base))
    def source_count(items):
        return sum(item.source == preferred_source for item in items) if preferred_source else 0
    bases.sort(key=lambda value: (-source_count(value[1]), value[0], tuple(item.id for item in value[1])))
    if not bases:
        raise HTTPException(400, 'Не удалось подтвердить совместимость накопителя с доступными платами в бюджете. Для NVMe нужен M.2 2280 PCIe; также можно выбрать внутренний SATA SSD.')
    # Automatic builds use found store offers, including when sources omitted.
    prices = price_map(db, payload.price_sources or list(LABELS), allowed_offer_ids=allowed_offer_ids, preferred_source=preferred_source, observed=observed)
    hardware = list(db.scalars(select(Hardware)))
    cpus = [item for item in hardware if item.type == 'CPU' and item.raw_score>0 and item.socket == payload.socket and item.id in prices]
    gpus = [item for item in hardware if item.type == 'GPU' and item.raw_score>0 and item.id in prices and desktop_gpu(item.name)]
    apus = [cpu for cpu in cpus if office_apu(cpu)
        and (payload.selected_cpu_id is None or cpu.id == payload.selected_cpu_id)
        and prices[cpu.id].source != 'reference']

    def integrated_option():
        from app.services.workload_rules import detect_workloads
        graphical_tasks = any(rule.gpu_priority or rule.label.startswith(('Обработка фото', 'САПР'))
                              for rule in detect_workloads(payload.task_description))
        if payload.selected_gpu_id is not None or graphical_tasks:
            return None
        choices = []
        supplies = sorted((row for row in pool['psu'] if evidence[row.id]['watts'] >= 450),
                          key=lambda row: row.price_rub)
        if not supplies:
            return None
        ordered_bases = sorted(bases, key=lambda item: item[0])
        ordered_cpus = sorted(apus, key=lambda item: (
            -(item.raw_score if payload.objective != 'economy' else 0), prices[item.id].price_rub, item.id))
        for cpu in ordered_cpus:
            if (choices and payload.objective != 'economy'
                    and cpu.raw_score < choices[0][0].raw_score):
                break
            quote = prices[cpu.id]
            coolers = sorted((row for row in pool['cooler']
                              if evidence[row.id]['cooling_class'] >= cooling_requirement(cpu)),
                             key=lambda row: row.price_rub)
            if not coolers:
                continue
            affordable_bases = []
            for base_cost, base in ordered_bases:
                if quote.price_rub + base_cost + supplies[0].price_rub + coolers[0].price_rub > payload.budget:
                    break
                board, ram, drive, case = base
                if not cpu_board_matches(cpu, board, for_new_pair=True):
                    continue
                if attrs(board).get('video_outputs') == []:
                    continue
                for supply, cooler in product(supplies[:4], coolers[:8]):
                    total = quote.price_rub + base_cost + supply.price_rub + cooler.price_rub
                    if total <= payload.budget and physical_fit(board, None, case, supply, cooler)['status'] != 'incompatible':
                        affordable_bases.append((cpu, [*base, supply, cooler], total))
                        break
                if len(affordable_bases) >= 48:
                    break
            if affordable_bases:
                def memory_value(option):
                    cfg = memory_configuration(option[1][1])
                    speed_target = 3200 if payload.ram_type == 'DDR4' else 5200
                    return (cfg['modules'] == 2, cfg['capacity_gb'] >= 16,
                            min(cfg['speed_mt_s'] or 0, speed_target), -option[2])
                choices.append(max(affordable_bases, key=memory_value))
        if not choices:
            return None
        cpu, supporting, total = min(choices, key=lambda item: (
            -item[0].raw_score if payload.objective != 'economy' else 0, item[2], item[0].id))
        return {
            'scenario': 'build', 'workload': 'cpu_work', 'objective': payload.objective,
            'game': game_name, 'mode': payload.mode.value, 'variant_key': 'integrated_graphics',
            'title': 'ПК для учёбы и повседневной работы', 'integrated_graphics': True,
            'gaming_fallback': payload.workload == 'gaming',
            'summary': 'Для браузера, документов, видеосвязи и программирования. Без отдельной видеокарты.',
            'compatibility_notes': ['Проверьте видеовыходы материнской платы и поддержку процессора в BIOS.'],
            'actual_config': {'socket': payload.socket, 'ram_type': payload.ram_type,
                              'ram_capacity_gb': payload.ram_capacity_gb},
            'parts': [{'type': 'CPU', 'id': cpu.id, 'name': cpu.name, 'price': prices[cpu.id].price_rub,
                       **public_price(prices[cpu.id])},
                      *[part(row, evidence.get(row.id), supporting[0]) for row in supporting]],
            'total_price': total, 'remaining_budget': payload.budget - total,
            'memory_configuration': memory_configuration(supporting[1]),
            'fps': None, 'selection_score': 0, 'target_reached': None,
            'selection_policy': payload.selection_policy, 'alternatives': [],
        }

    office_first = prefer_office_build(payload)
    if office_first or payload.purpose in ('office', 'programming') and not payload.include_games:
        integrated = integrated_option()
        if integrated:
            return integrated

    if payload.workload == 'gaming' and payload.selected_cpu_id is None:
        from app.services.gaming_selection import has_integrated_graphics
        cpus = [item for item in cpus if not has_integrated_graphics(item)]
    cpus=[h for h in cpus if payload.selected_cpu_id is None or h.id==payload.selected_cpu_id]
    gpus=[h for h in gpus if payload.selected_gpu_id is None or h.id==payload.selected_gpu_id]
    gpu_floor = expedition_33_gpu_floor(payload, hardware)
    if gpu_floor is not None:
        gpus = [gpu for gpu in gpus if gpu.raw_score >= gpu_floor]
        if not gpus:
            integrated = None if office_first else integrated_option()
            if integrated:
                return integrated
            raise HTTPException(400, 'Для Clair Obscur в выбранном разрешении нет видеокарты уровня минимальных требований среди доступных предложений.')
    from app.core.config import settings
    def bounded(items,limit):
        if len(items)<=limit:return items
        # Union of affordable, fast, and efficient candidates, then deterministic cap.
        affordable=sorted(items,key=lambda h:(prices[h.id].price_rub,-h.raw_score,h.id))
        fast=sorted(items,key=lambda h:(-h.raw_score,prices[h.id].price_rub,h.id))
        efficient=sorted(items,key=lambda h:(-h.raw_score/max(1,prices[h.id].price_rub),h.id))
        chosen={}
        for group in zip(affordable,fast,efficient):
            for item in group:
                chosen.setdefault(item.id,item)
                if len(chosen)==limit:return list(chosen.values())
    original_counts=(len(cpus),len(gpus))
    # Empirical rank percentiles are stable across price-source scopes and
    # prevent CPU Mark's multi-core scale from being treated as FPS ratios.
    cpu_scores=sorted(item.raw_score for item in hardware if item.type=='CPU'
                      and item.socket==payload.socket and item.raw_score>0)
    per_core_scores=sorted(item.raw_score/item.cores for item in hardware if item.type=='CPU'
                           and item.socket==payload.socket and item.raw_score>0 and item.cores and item.cores>0)
    gpu_scores=sorted(item.raw_score for item in hardware if item.type=='GPU'
                      and item.raw_score>0 and desktop_gpu(item.name))
    cpus=bounded(cpus,settings.builder_max_cpu_candidates);gpus=bounded(gpus,settings.builder_max_gpu_candidates)
    deadline=time.monotonic()+settings.builder_seconds_per_profile
    timed_out=False;examined=0
    excluded = dict(platform=0, power_or_cooling=0, budget=0, physical_fit=0)
    options, compositions = [], {}
    # Board/CPU compatibility does not depend on the GPU. Do not repeat its
    # regex and attribute checks for every RAM/SSD/case combination of every GPU.
    cpu_bases={}
    target_policy=payload.workload=='gaming' and payload.selection_policy=='target_fps' and game_profile is not None
    prioritize_gpu = (payload.workload == 'gaming' and payload.objective in ('balanced', 'performance')
                      and not (game_name == 'CS2' and payload.mode.value == '1080p_low'))
    additional_profiles = [profile for title in payload.additional_games if (profile := supported_profile(title)) is not None]
    pairs=ordered_hardware_pairs(cpus,gpus,prices,prioritize_gpu)
    if payload.workload == 'gaming' and not (payload.selected_cpu_id and payload.selected_gpu_id):
        accepts_pair = gaming_pair_budget_guard(hardware)
        eligible_pairs = [(cpu, gpu) for cpu, gpu in pairs if accepts_pair(cpu, gpu)]
        excluded['cpu_gpu_balance'] = len(pairs) - len(eligible_pairs)
        pairs = eligible_pairs
    def pair_fps(cpu, gpu, profile):
        return min(estimate_fps(cpu.raw_score, gpu.raw_score, gpu.name, game,
                                payload.mode, cpu.name)
                   for game in [profile, *additional_profiles])

    if target_policy:
        support_floor=min(cost for cost,_ in bases)+min(row.price_rub for row in pool['psu'])+min(row.price_rub for row in pool['cooler'])
        from app.services.gaming_selection import cpu_preference
        def priority(pair):
            cpu,gpu=pair
            fps=pair_fps(cpu, gpu, game_profile)
            floor=prices[cpu.id].price_rub+prices[gpu.id].price_rub+support_floor
            if payload.objective == 'performance':
                tier = cpu_preference(cpu) if fps >= payload.target_fps else 0
                return (floor > payload.budget, fps < payload.target_fps, -tier, -fps, floor, cpu.id, gpu.id)
            return (floor>payload.budget,fps<payload.target_fps,floor if fps>=payload.target_fps else -fps,
                    -fps, cpu.id,gpu.id)
        pairs=sorted(pairs,key=priority)
    for cpu, gpu in pairs:
        if time.monotonic()>deadline:
            timed_out=True;break
        examined+=1
        if cpu.id not in cpu_bases:
            compatible_boards={board.id for board in boards if cpu_board_matches(cpu, board, for_new_pair=True)}
            compatible=sorted(((cost,base) for cost,base in bases if base[0].id in compatible_boards),
                              key=lambda row:(row[0],-source_count(row[1])))
            costs=[row[0] for row in compatible]
            cpu_bases[cpu.id]=(compatible,costs,costs[0] if costs else payload.budget+1)
        compatible,costs,minimum_base=cpu_bases[cpu.id]
        if not compatible:
            excluded['platform'] += 1
            continue
        watts, cooling = psu_requirement(cpu, gpu), cooling_requirement(cpu)
        from app.services.technical_evidence import psu_status
        supplies = [item for item in pool['psu'] if evidence[item.id]['watts'] >= watts and psu_status(item,cpu,gpu)['status']!='incompatible']
        coolers = [item for item in pool['cooler'] if evidence[item.id]['cooling_class'] >= cooling]
        if not supplies or not coolers:
            excluded['power_or_cooling'] += 1
            continue
        supply, cooler = min(supplies, key=lambda item:item.price_rub), min(coolers, key=lambda item:item.price_rub)
        pair_cost = prices[cpu.id].price_rub + prices[gpu.id].price_rub
        base_limit=payload.budget-pair_cost-supply.price_rub-cooler.price_rub
        if minimum_base>base_limit:
            excluded['budget'] += 1
            continue
        viable = compatible[:bisect_right(costs,base_limit)]
        if not viable:
            continue
        # Prefer the lowest-priced compatible NVMe without sacrificing the
        # selected CPU/GPU or spending more than 5% extra on the whole build.
        cheapest_cost = viable[0][0]
        cheapest = viable[0]
        support_limit = cheapest_cost + round((pair_cost + cheapest_cost + supply.price_rub + cooler.price_rub) * .05)
        cap = cheapest_cost if payload.objective == 'economy' else support_limit
        candidates = viable[:bisect_right(costs, cap)]
        if preferred_source:
            # Explicit source preferences take priority over the default SSD preference.
            best_source_count = max(source_count(row[1]) for row in viable)
            candidates = [row for row in viable if source_count(row[1]) == best_source_count]
            cheapest = candidates[0]
        nvme = [row for row in candidates if evidence[row[1][2].id]['interface'] == 'NVMe']
        cost, base = min(nvme, key=lambda row: (row[1][2].price_rub, row[0])) if nvme else cheapest
        if (target_policy and payload.objective == 'balanced'
                and pair_fps(cpu, gpu, game_profile) < payload.target_fps):
            # Keep the same board and case while spending only the supporting
            # parts allowance. Prefer NVMe where the selected board supports it.
            selected_drive = evidence[base[2].id]
            storage_candidates = [row for row in candidates
                                  if row[1][0].id == base[0].id and row[1][3].id == base[3].id
                                  and evidence[row[1][2].id]['interface'] == selected_drive['interface']]
            if storage_candidates:
                cost, base = max(storage_candidates, key=lambda row: (
                    evidence[row[1][2].id]['capacity_gb'], -row[0]))
        # Compare RAM options for this same board/SSD/case composition. The
        # optimization uses declared capacity/modules/speed, never an FPS bonus.
        optimize_support = not target_policy or payload.objective == 'balanced'
        memory_ties = candidates if optimize_support else [row for row in candidates if row[0] <= cost]
        same_support = [(candidate_cost, candidate) for candidate_cost, candidate in memory_ties
                        if candidate[0].id == base[0].id and candidate[2].id == base[2].id
                        and candidate[3].id == base[3].id]
        if same_support:
            def ram_rank(row):
                candidate_cost, candidate = row
                cfg = memory_configuration(candidate[1])
                q = memory_quality(cfg, payload.ram_capacity_gb)
                speed=cfg.get('speed_mt_s') or 0
                kit=bool(cfg.get('factory_kit'))
                if target_policy:
                    return (-q, -kit, -speed, candidate_cost) if optimize_support else (candidate_cost, -kit, -speed)
                if payload.objective == 'economy':
                    return (candidate_cost, -q, -speed)
                if payload.objective == 'balanced':
                    return (-q, -kit, candidate_cost, -speed)
                return (-q, -kit, candidate_cost, -speed)
            cost, base = min(same_support, key=ram_rank)
        base_cost = pair_cost + cost
        if preferred_source:
            preferred_supplies = [item for item in supplies if item.source == preferred_source
                                  and base_cost + item.price_rub + cooler.price_rub <= payload.budget]
            supply = min(preferred_supplies,key=lambda item:item.price_rub) if preferred_supplies else supply
            preferred_coolers = [item for item in coolers if item.source == preferred_source
                                and base_cost + supply.price_rub + item.price_rub <= payload.budget]
            cooler = min(preferred_coolers,key=lambda item:item.price_rub) if preferred_coolers else cooler
        # Optional comfort/efficiency upgrades must preserve this CPU/GPU pair.
        if payload.budget >= 70000 and not target_policy:
            towers = [item for item in coolers if evidence[item.id]['cooling_class'] >= 2
                      and (cooler.source != preferred_source or item.source == preferred_source)
                      and item.price_rub <= cooler.price_rub + 1500
                      and base_cost + supply.price_rub + item.price_rub <= payload.budget]
            cooler = towers[0] if towers else cooler
        if payload.budget >= 100000 and not target_policy:
            gold = [item for item in supplies if 'Gold' in evidence[item.id]['label']
                    and (supply.source != preferred_source or item.source == preferred_source)
                    and item.price_rub <= supply.price_rub + 1000
                    and base_cost + item.price_rub + cooler.price_rub <= payload.budget]
            supply = gold[0] if gold else supply
        gpu_offer=db.get(StoreOffer,getattr(prices[gpu.id],'offer_id',None)) if getattr(prices[gpu.id],'offer_id',None) else None
        if physical_fit(base[0],gpu_offer,base[3],supply,cooler)['status']=='incompatible':
            replacements=[]
            candidate_supplies = shortlist(supplies, 4)
            coolers_by_case = {}
            for candidate_cost,candidate_base in viable:
                candidate_case = candidate_base[3]
                if candidate_case.id not in coolers_by_case:
                    fitted, unknown = [], []
                    for candidate_cooler in coolers:
                        clearance = cooler_case_clearance(candidate_case, candidate_cooler)
                        if clearance is None:
                            unknown.append(candidate_cooler)
                        elif clearance >= 0:
                            fitted.append(candidate_cooler)
                    coolers_by_case[candidate_case.id] = [(False, item) for item in shortlist(fitted,4)] + [(True, item) for item in shortlist(unknown,4)]
                for candidate_supply,(unverified,candidate_cooler) in product(candidate_supplies,coolers_by_case[candidate_case.id]):
                    total=pair_cost+candidate_cost+candidate_supply.price_rub+candidate_cooler.price_rub
                    if total<=payload.budget and physical_fit(candidate_base[0],gpu_offer,candidate_base[3],candidate_supply,candidate_cooler)['status']!='incompatible':
                        replacements.append((unverified,total,candidate_cost,candidate_base,candidate_supply,candidate_cooler))
            if not replacements:
                excluded['physical_fit'] += 1
                continue
            _,_,cost,base,supply,cooler=min(replacements,key=lambda item:item[:2])
        components = [*base, supply, cooler]
        cost = prices[cpu.id].price_rub + prices[gpu.id].price_rub + sum(item.price_rub for item in components)
        if cost > payload.budget:
            excluded['budget'] += 1
            continue
        memory_info = memory_configuration(base[1])
        # Keep legacy FPS independent of uncalibrated RAM/channel heuristics.
        fps = pair_fps(cpu, gpu, game_profile) if game_profile is not None else None
        # Equal-weight geometric mean of normalized CPU Mark, GPU G3D Mark,
        # and declared RAM quality. This is a hardware proxy, not calibrated FPS.
        ram_score=memory_quality(memory_info,payload.ram_capacity_gb)
        cpu_norm=cpu_gaming_percentile(cpu,cpu_scores,per_core_scores,payload.socket)['effective']
        gpu_norm=bisect_right(gpu_scores,gpu.raw_score)/max(1,len(gpu_scores))
        hw_score=(cpu_norm*gpu_norm*ram_score)**(1/3)
        balance_score=min(cpu_norm,gpu_norm,ram_score)
        # This remains a hardware proxy, not a claimed FPS prediction. For
        # 1440p/high and GPU-heavy games, maximize GPU class before spending on
        # CPU percentile; for CPU-limited CS2 1080p Low, reverse that priority.
        cpu_limited = game_name == 'CS2' and payload.mode.value == '1080p_low'
        scenario_tie = cpu_norm if cpu_limited else gpu_norm
        scenario_secondary = gpu_norm if cpu_limited else cpu_norm
        option = (cpu, gpu, cost, fps, hw_score, balance_score, scenario_tie, scenario_secondary, ram_score)
        if target_policy:
            from app.services.performance import cpu_capacity,gpu_capacity
            cc=cpu_capacity(cpu.raw_score,cpu.name,payload.game,payload.mode,1.0)
            gc=gpu_capacity(gpu.raw_score,gpu.name,payload.game,payload.mode)
            option=(*option,min(cc,gc)/max(1,cc,gc))
        options.append(option)
        compositions[(cpu.id, gpu.id)] = components
    options = [o for o in options if (payload.selected_cpu_id is None or o[0].id == payload.selected_cpu_id)
               and (payload.selected_gpu_id is None or o[1].id == payload.selected_gpu_id)]
    forecast_options = []
    if options and rank_by_forecast:
        from app.services.adaptive_fps import compare_adaptive_results, predict_adaptive_fps

        # Preserve each affordable GPU tier and a range of CPU prices.
        # Large inventories use a bounded sample per GPU instead of spending
        # the entire forecasting pass on one platform or one video card.
        candidates = options
        if len(options) > 120:
            by_gpu = {}
            for option in options:
                by_gpu.setdefault(option[1].id, []).append(option)
            candidates = []
            for group in by_gpu.values():
                cheapest = sorted(group, key=lambda o: (o[2], -o[0].raw_score, o[0].id))
                fastest = sorted(group, key=lambda o: (-o[6] if game_name == 'CS2' and payload.mode.value == '1080p_low' else -o[7],
                                                        -o[0].raw_score, o[2], o[0].id))
                selected = {o[0].id: o for o in (*cheapest[:2], *fastest[:2])}
                candidates.extend(selected.values())

        resolution, preset = payload.mode.value.rsplit('_', 1)
        if resolution == '4k':
            resolution = '4K'
        cpu_catalog = [row for row in hardware if row.type == 'CPU' and row.raw_score > 0]
        gpu_catalog = [row for row in hardware if row.type == 'GPU' and row.raw_score > 0]
        cohorts = []
        for option in candidates:
            cpu, gpu = option[:2]
            ram = memory_configuration(compositions[cpu.id, gpu.id][1])
            forecast_settings = {'resolution': resolution, 'preset': preset,
                        'ram_type': ram['ram_type'], 'ram_channels': ram['modules'],
                        'ram_capacity_gb': ram['capacity_gb']}
            predictions = [predict_adaptive_fps(cpu, gpu, game, forecast_settings, cpu_catalog=cpu_catalog,
                                                gpu_catalog=gpu_catalog)
                           for game in (game_name, *payload.additional_games)]
            if not all(item.get('can_rank') for item in predictions):
                continue
            option = (*option[:3], min(item['average_fps'] for item in predictions), *option[4:])
            cohort = next((options for reference, options in cohorts if all(
                compare_adaptive_results(left, right)['gain_fps'] is not None
                for left, right in zip(reference, predictions))), None)
            if cohort is None:
                cohorts.append((predictions, [option]))
            else:
                cohort.append(option)
        # Compare FPS only over the widest cohort under the same game conditions.
        if cohorts:
            forecast_options = max(cohorts, key=lambda group: len(group[1]))[1]
    elif options and payload.workload == 'gaming':
        from app.services.benchmark_model_v2 import has_native_pair_measurement
        from app.services.adaptive_fps import predict_adaptive_fps
        resolution, preset = payload.mode.value.rsplit('_', 1)
        if resolution == '4k':
            resolution = '4K'
        for index, option in enumerate(options):
            cpu, gpu = option[:2]
            if payload.additional_games:
                continue  # Final multi-game forecasts are resolved together for each shortlisted build.
            if game_profile is not None and not has_native_pair_measurement(cpu.name, gpu.name, game_name, preset):
                continue
            memory_info = memory_configuration(compositions[(cpu.id, gpu.id)][1])
            pair_result = predict_adaptive_fps(cpu, gpu, game_name, {
                'resolution': resolution, 'preset': preset,
                'ram_type': memory_info.get('ram_type') or payload.ram_type,
                'ram_channels': memory_info.get('modules'),
                'ram_capacity_gb': memory_info.get('capacity_gb'),
            })
            if (pair_result.get('average_fps') is not None
                    and pair_result.get('technical_details', {}).get('status')
                    in {'measured_reference', 'estimated_interpolation', 'universal_fallback_estimate'}):
                options[index] = (*option[:3], pair_result['average_fps'], *option[4:])
    weak_discrete_only = options and all(legacy_entry_gpu(option[1].name) for option in options)
    unsuitable_forecasts = (forecast_options and payload.selected_gpu_id is None
                            and max(option[3] for option in forecast_options) < 15)
    if not office_first and (not options or weak_discrete_only or unsuitable_forecasts):
        integrated = integrated_option()
        if integrated:
            return integrated
    if unsuitable_forecasts:
        raise HTTPException(400, 'В бюджете доступны только игровые варианты с прогнозом ниже 15 FPS. '
                                  'Снизьте настройки или увеличьте бюджет.')
    if not options:
        raise HTTPException(400, 'Полная сбалансированная сборка с подходящим питанием и охлаждением не найдена в бюджете. Проверьте доступность предложений, измените платформу или расширьте площадки.')
    if preferred_source and payload.selected_cpu_id is None:
        counts = {(cpu.id,gpu.id):source_count(compositions[(cpu.id,gpu.id)]) + (prices[cpu.id].source==preferred_source) +
                  (prices[gpu.id].source==preferred_source) for cpu,gpu,*_ in options}
        most = max(counts.values())
        options = [option for option in options if counts[(option[0].id,option[1].id)] == most]
    from app.services.workload_rules import detect_workloads
    gpu_work = payload.workload == 'cpu_work' and (
        payload.purpose in ('editing', 'local_ai') or
        any(rule.gpu_priority for rule in detect_workloads(payload.task_description))
    )
    if forecast_options and payload.selected_gpu_id is None:
        forecast_options = [option for option in forecast_options if option[3] >= 15]
    if forecast_options:
        from app.services.target_selection import choose_build_roles

        def components(option):
            cpu, gpu = option[:2]
            supporting = compositions[cpu.id, gpu.id]
            return (gpu.raw_score, prices[gpu.id].price_rub, cpu.raw_score,
                    memory_configuration(supporting[1])['capacity_gb'],
                    evidence[supporting[2].id]['capacity_gb'])

        from app.services.target_selection import balanced_build_choice
        primary = (balanced_build_choice(forecast_options, payload.target_fps,
                   fps=lambda o: o[3], cost=lambda o: o[2],
                   cpu_mark=lambda o: o[0].raw_score, gpu_id=lambda o: o[1].id)
                   if payload.objective == 'balanced' else None)
        roles = choose_build_roles(forecast_options, payload.target_fps, fps=lambda o: o[3],
                                   cost=lambda o: o[2], socket=lambda _: payload.socket,
                                   identity=lambda o: (o[0].id, o[1].id),
                                   gpu_score=lambda o: o[1].raw_score, components=components,
                                   prefer_cpu_headroom=payload.objective == 'performance',
                                   primary_identity=(primary[0].id, primary[1].id) if primary else None)
        variants = [(role, 'Игровая сборка', 'Подбор по прогнозу FPS для выбранных игр.', option)
                    for role, option in roles]
        # Keep the least expensive goal-reaching option for the cross-platform comparison,
        # even when this platform has already filled its local card slots.
        economy = min((o for o in forecast_options if o[3] >= payload.target_fps),
                      key=lambda o: (o[2], -o[3]), default=None)
        if economy is not None and all(option is not economy for _, _, _, option in variants):
            variants.append(('economy', 'Достижение цели с экономией',
                             'Минимальная цена среди оценённых сборок этой платформы.', economy))
    elif target_policy:
        from app.services.target_selection import target_variants
        variants=target_variants(options,payload.target_fps,prefer_cpu_headroom=payload.objective=='performance',
                                 balanced=payload.objective=='balanced')
    elif gpu_work and payload.objective != 'economy':
        variants = build_options(
            options, payload.target_fps, payload.game, payload.mode, payload.workload, payload.objective,
            hardware_rank=lambda option: (option[1].raw_score, option[0].raw_score, -option[2]),
        )
    else:
        variants = build_options(options, payload.target_fps, payload.game, payload.mode, payload.workload, payload.objective,
                             hardware_score=(lambda option: option[4]) if payload.workload=='gaming' else None,
                             hardware_rank=(lambda option: (option[6],option[7],option[8],option[4],-option[2])
                                            if payload.objective=='performance' else
                                            (option[5],option[6],option[4],-option[2]))
                             if payload.workload=='gaming' and payload.objective in ('balanced','performance') else None)

    def render(option, key='recommended', title='Рекомендуемая', summary='Сбалансированная игровая конфигурация в вашем бюджете.'):
        cpu, gpu, _, fps = option[:4]
        if gpu_work and payload.objective != 'economy':
            summary = 'Рабочий профиль с приоритетом видеокарты по G3D Mark.'
        if payload.workload == 'gaming' and game_profile is None and not forecast_options:
            summary = 'Игровой FPS для этой игры не оценён. Состав выбран по относительным аппаратным рейтингам CPU/GPU и совместимости.'
        if not target_policy and key == 'recommended' and payload.workload == 'gaming' and payload.objective == 'performance' and game_profile is not None:
            title = 'Максимальная игровая производительность'
            cpu_limited = game_name == 'CS2' and payload.mode.value == '1080p_low'
            priority = ('Для CS2 в 1080p Low сначала учитывается CPU, затем GPU и RAM. '
                        if cpu_limited else
                        'В 1440p и остальных игровых режимах сначала учитывается класс GPU, затем CPU и RAM. ')
            summary = priority + 'Реальный FPS для этой полной конфигурации не измерен.'
        supporting = list(compositions[(cpu.id, gpu.id)])
        board = supporting[0]
        if payload.selected_case_offer_id is None and not target_policy and not rank_by_forecast:
            index = {'recommended': 0, 'value': 1, 'performance': 2}[key]
            base_cost = sum(item.price_rub for item in supporting) - supporting[3].price_rub
            gpu_offer_id = getattr(prices[gpu.id], 'offer_id', None)
            gpu_offer = db.get(StoreOffer, gpu_offer_id) if gpu_offer_id else None
            supply, cooler = supporting[4:6]
            pair_cost = prices[cpu.id].price_rub + prices[gpu.id].price_rub
            alternatives = [
                case for case in cases
                if pair_cost + base_cost + case.price_rub <= payload.budget
                and physical_fit(board, gpu_offer, case, supply, cooler)['status'] != 'incompatible'
            ]
            if alternatives:
                preferred_cases = [case for case in alternatives if not preferred_source or
                                   supporting[3].source != preferred_source or case.source == preferred_source]
                if preferred_cases:
                    supporting[3] = preferred_cases[min(index, len(preferred_cases) - 1)]
        parts = [{'type': item.type, 'id': item.id, 'name': item.name, 'price': prices[item.id].price_rub,
                  **public_price(prices[item.id])} for item in (cpu, gpu)]
        parts += [part(item, evidence.get(item.id), board) for item in supporting]
        total = sum(item['price'] for item in parts)
        gaming_metrics = payload.workload != 'cpu_work' and game_profile is not None
        outlook = fps_outlook(fps, gpu.name, game_profile, payload.mode) if gaming_metrics else None
        memory_info = memory_configuration(supporting[1])
        hardware_metrics = None if payload.workload=='cpu_work' else {
            'cpu_passmark': cpu.raw_score, 'gpu_g3d_mark': gpu.raw_score,
            'cpu_catalog_percentile': bisect_right(cpu_scores,cpu.raw_score)/max(1,len(cpu_scores)),
            'cpu_per_core_percentile': cpu_gaming_percentile(cpu,cpu_scores,per_core_scores,payload.socket)['per_core'],
            'cpu_gaming_proxy_percentile': cpu_gaming_percentile(cpu,cpu_scores,per_core_scores,payload.socket)['effective'],
            'gpu_catalog_percentile': bisect_right(gpu_scores,gpu.raw_score)/max(1,len(gpu_scores)),
            'ram_capacity_gb': memory_info['capacity_gb'], 'ram_modules': memory_info['modules'],
            'ram_speed_mt_s': memory_info.get('speed_mt_s'), 'ram_dual_channel_potential': memory_info['dual_channel_potential'],
            'ram_factory_kit': memory_info['factory_kit'],
            'ram_quality_proxy': memory_quality(memory_info,payload.ram_capacity_gb),
            'storage_capacity_gb': evidence[supporting[2].id]['capacity_gb'],
            'storage_interface': evidence[supporting[2].id]['interface'],
            'balanced_floor_proxy': option[5], 'scenario_tiebreak_proxy': option[6],
        }
        cpu_limited_build = game_name == 'CS2' and payload.mode.value == '1080p_low'
        selection_basis = ('target_fps_platform_tier_and_performance' if target_policy and payload.objective=='performance' else 'target_fps_value_in_budget' if target_policy and payload.objective=='balanced' else 'target_fps_then_complete_cost' if target_policy else 'gpu_work_mark' if gpu_work and payload.objective != 'economy' else 'cpu_mark' if payload.workload=='cpu_work' else
                           'cpu_gaming_proxy_then_gpu_percentile' if payload.objective=='performance' and cpu_limited_build else
                           'gpu_percentile_then_cpu_gaming_proxy' if payload.objective=='performance' else
                           'weakest_normalized_cpu_gpu_ram_hardware_dimension')
        return {'solver_diagnostics':{'method':'bounded joint search','cpu_candidates':len(cpus),'gpu_candidates':len(gpus),'original_cpu_candidates':original_counts[0],'original_gpu_candidates':original_counts[1],'pairs_examined':examined,'excluded_pairs':dict(excluded),'time_limit_reached':timed_out,'global_optimum_proven':False},'workload':payload.workload,'objective':payload.objective, 'selection_score':fps if target_policy else gpu.raw_score if selection_basis == 'gpu_work_mark' else cpu.raw_score if payload.workload=='cpu_work' else option[5], 'selection_basis':selection_basis, 'hardware_quality_score':None if payload.workload=='cpu_work' else option[4], 'hardware_quality_basis':None if payload.workload=='cpu_work' else 'conservative_cpu_mark_total_and_per_core_percentile_gpu_g3d_and_declared_ram_proxy', 'hardware_metrics':hardware_metrics, 'scenario': 'build', 'game': game_name, 'mode': payload.mode.value, 'variant_key': key, 'title': title, 'summary': summary,
                'actual_config': {'socket':payload.socket,'ram_type':payload.ram_type,'ram_capacity_gb':payload.ram_capacity_gb},
                'budget_reallocated': flexible or supporting[2].price_rub > part_limit('storage', payload.budget), 'memory_configuration': memory_info,
                'preferred_parts_count': sum(item.get('price_source') == LABELS.get(preferred_source) for item in parts),
                'parts': parts, 'total_price': total, 'remaining_budget': payload.budget - total,
                'fps': fps if gaming_metrics or forecast_options else None,
                'fps_outlook': outlook,
                # No current benchmark validates this complete CPU/GPU/RAM
                # configuration; a legacy interval cannot certify the goal.
                'target_reached': None,
                'target_reached_by_model':fps>=payload.target_fps if gaming_metrics else None,
                'selection_policy':payload.selection_policy if game_profile is not None else 'hardware_proxy',
                'recommendation': summary,
                'compatibility_notes': [f'Плата выбрана под {payload.socket} и {payload.ram_type}; поддержка CPU в BIOS требует отдельной проверки.',
                    (f"Память: {memory_info['modules']} модуля; конфигурация поддерживает двухканальный режим при поддержке платы. Это аппаратная характеристика, не FPS-бонус." if memory_info['modules']==2 else
                     'Память: один модуль; двухканальный режим не подтверждён. FPS-бонус за память не применяется.'),
                    (f"Паспортная скорость RAM {memory_info['speed_mt_s']} MT/s указана в предложении; фактическая частота, XMP/EXPO и число слотов платы не подтверждены." if memory_info.get('speed_mt_s') else
                     'Скорость RAM и поддержка профиля памяти не подтверждены; число слотов платы проверьте отдельно.'),
                    f'Минимальная мощность БП по консервативному правилу подбора этой пары: {psu_requirement(cpu, gpu)} Вт. Разъёмы и требования конкретной версии GPU проверьте отдельно.',
                    'Кулер выбран с учётом класса тепловой нагрузки CPU. Проверьте его высоту, комплект креплений и зазоры корпуса.',
                    f'Первоначальная доля SSD — {part_limit("storage", payload.budget):,} ₽; возможно перераспределение в пределах всей суммы ПК. NVMe требует подтверждённого слота.',
                    'Длина GPU, высота кулера и все физические зазоры автоматически подтверждены только при наличии характеристик предложений; перед покупкой сверьте размеры.',
                    ('FPS — оценочный диапазон по модели; стоимость доставки включается только при наличии явных данных; персональные скидки не учтены.'
                     if gaming_metrics else 'Рабочий профиль ранжирован по CPU Mark; FPS и скорость приложений не оценивались.') ]}
    if target_policy and not forecast_options and payload.objective != 'economy':
        from app.services.target_selection import balanced_shortfall

        baseline = max(options, key=lambda option: (option[3], -option[2]))
        if baseline[3] < payload.target_fps:
            def components(option):
                cpu, gpu = option[:2]
                supporting = compositions[(cpu.id, gpu.id)]
                ram = memory_configuration(supporting[1])
                return (gpu.raw_score, prices[gpu.id].price_rub, cpu.raw_score,
                        ram['capacity_gb'], evidence[supporting[2].id]['capacity_gb'])

            balanced = balanced_shortfall(options, baseline, fps=lambda option: option[3],
                                           cost=lambda option: option[2], components=components)
            if balanced is not None and all(option is not balanced for _, _, _, option in variants):
                variants.append(('balanced_shortfall', 'Баланс CPU, GPU и памяти',
                                 'Близкий прогноз FPS с более доступной видеокартой и улучшенными комплектующими.',
                                 balanced))

    alternatives = [render(option, key, title, summary) for key, title, summary, option in variants]
    result = alternatives[0]
    return {**result, 'alternatives': alternatives}
