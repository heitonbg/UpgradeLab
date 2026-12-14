"""Select the complete PC with its CPU/GPU, supply and cooler in one budget."""
from app.services.selection_cache import memoized_check, read_offer_attributes
from app.services.search_budget import checkpoint
import json
import math
import re
import time
from bisect import bisect_right
from itertools import product
from functools import lru_cache
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import Hardware, StoreOffer
from app.schemas.offers import LABELS
from app.services.offers import available_offers, public_offer, selection_offer
from app.services.prices import price_map, public_price
from app.services.component_quality import quality_check
from app.services.storage_compatibility import nvme_board_evidence
from app.services.gaming_selection import cpu_preference, distinct_cases, gaming_cases
from app.services.performance import estimate_profile_fps as estimate_fps, fps_outlook
from app.services.assembly_policy import part_limit, psu_requirement, cooling_requirement, cpu_turbo_power, prefer_office_build
from app.services.physical_fit import (CASE_HEIGHT, COOLER_HEIGHT, cooler_case_clearance, case_gpu_limit,
                                       documented_gpu_length, mounting_height, physical_fit)
from app.services.assembly_value import ROLE_TITLES, cpu_reserve, forecast_margin, supports_backend, task_profile, value_choices, work_fit
from app.services.platform_quality import allows_high_power_cpu, board_profile, board_priority, case_profile, platform_priority
from app.services.cpu_specs import is_intel_hybrid_cpu
from app.services.gpu_specs import offer_vram


MEMORY_RATES = {
    'DDR4': frozenset({1600, 1866, 2133, 2400, 2666, 2800, 2933, 3000, 3200, 3333, 3400,
                       3466, 3600, 3733, 3800, 3866, 4000, 4133, 4266, 4400, 4600, 4800, 5000}),
    'DDR5': frozenset(range(4800, 10001, 200)) | {5333, 6666},
}


def office_apu(cpu):
    socket = getattr(cpu, 'socket', None)
    if socket == 'LGA1700' and cpu.name.casefold() == 'intel core 5 120':
        return True
    intel_models = {
        'LGA1200': '10100|10105|10400|10500|10600|11400|11500|11600',
        'LGA1700': '12100|13100|14100|12400|12500|12600|13400|13500|13600|14400|14500',
    }
    if socket == 'LGA1851':
        # Desktop SKU tables from Intel. F/KF parts need a discrete GPU.
        return bool(re.fullmatch(
            r'Intel Core Ultra (?:5 (?:225T?|235[AT]?|245[KT]?|250K Plus)'
            r'|7 (?:265[KT]?|270K Plus)|9 285[KT]?)', cpu.name, re.I))
    if socket in intel_models:
        return bool(re.fullmatch(
            rf'Intel Core i[35]-(?:{intel_models[socket]})(?: @ [0-9.]+GHz)?',
            cpu.name, re.I))
    if socket not in ('AM4', 'AM5'):
        return False
    return bool(re.search(
        r'\bRyzen\s+[357]\s+(?:PRO[\s-]+)?(?:[3456]\d{3}G(?:E|T)?|8[3567]00G(?:E)?)\b',
        cpu.name, re.I))


def legacy_entry_gpu(name):
    return bool(re.search(r'\b(?:GT\s*(?:[2-7]\d{2}|1010|1030)|GTX\s*750(?:\s*TI)?|Radeon\s+(?:HD\s*5450|R5\s*230))\b', name, re.I))


def display_output(board):
    data = attrs(board)
    if 'video_outputs' in data:
        outputs = data['video_outputs']
        if outputs is not None:
            return bool(outputs)
    description = data.get('description') or ''
    return True if re.search(r'\b(?:HDMI|DisplayPort|DVI|VGA)\b', board.name + ' ' + description, re.I) else None


@memoized_check
def attrs(offer):
    return json.loads(offer.attributes)


def board_matches(board, payload):
    socket, ram, form_factor = _board_dimensions(board.name, board.attributes)
    return (socket == payload.socket and ram == payload.ram_type
            and form_factor in (None, 'ATX', 'mATX', 'Mini-ITX'))


@lru_cache(maxsize=8192)
def _board_dimensions(name, raw):
    from app.services.builds import board_socket
    title, data = name.upper(), read_offer_attributes(raw)
    sockets = {re.sub(r'LGA|\s', '', value) for value in re.findall(
        r'\b(?:AM[45]|(?:LGA\s*)?(?:1150|1151|1155|1200|1700|1851))\b', title)}
    socket = data.get('socket') or board_socket(title)
    ram = data.get('ram_type') or next((value for value in ('DDR4', 'DDR5') if value in title), None)
    if ram is None:
        ram = 'DDR4' if re.search(r'\bD4\b',title) else 'DDR5' if re.search(r'\bD5\b',title) else None
    if ram is None and socket in ('AM4', 'AM5', 'LGA1151', 'LGA1200', 'LGA1851'):
        ram = 'DDR5' if socket in ('AM5', 'LGA1851') else 'DDR4'
    return socket if len(sockets) <= 1 else None, ram, data.get('form_factor')


def memory_configuration(memory):
    config = _memory_configuration(memory.name, memory.attributes)
    return config.copy() if config is not None else None


@lru_cache(maxsize=8192)
def _memory_configuration(name, raw):
    title, data = name.upper(), read_offer_attributes(raw)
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
    valid_rates = MEMORY_RATES.get(ram, ())
    if speed not in valid_rates:
        # Ignore part numbers. Accept an explicit unit, a DDR rate next to
        # the type, or a standalone catalogue rate after the capacity.
        matches = re.findall(r'(?<!\w)(\d{4,5})\s*(?:MHZ|МГЦ|MT\s*/\s*S|МТ\s*/\s*С)\b'
                             r'|\bDDR[45][ -]?(\d{4,5})\b'
                             r'|(?:\bGB|\bГБ|\d(?:GB|ГБ))\s+(\d{4,5})(?=\s|$)', title)
        declared_rates = {int(token) for match in matches for token in match if token and int(token) in valid_rates}
        speed = declared_rates.pop() if len(declared_rates) == 1 else None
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
    # Within each (capacity, modules), only the maximum speed seen so far
    # can dominate a later offer. Visit stronger specs first at equal cost.
    ranked = sorted((item.price_rub, -cfg['capacity_gb'], -cfg['modules'],
                     -(cfg['speed_mt_s'] or 0), index)
                    for index, (item, cfg) in enumerate(candidates))
    best = {}
    surviving = set()
    for price, neg_capacity, neg_modules, neg_speed, index in ranked:
        shape = (-neg_capacity, -neg_modules)
        speed = -neg_speed
        if not any(capacity >= shape[0] and modules >= shape[1] and previous_speed >= speed
                   and ((capacity, modules) != shape or previous_speed > speed or previous_price < price)
                   for (capacity, modules), (previous_speed, previous_price) in best.items()):
            surviving.add(index)
        if shape not in best or speed > best[shape][0]:
            best[shape] = (speed, price)
    frontier = [pair for index, pair in enumerate(candidates) if index in surviving]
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


def cpu_gaming_percentile(cpu, total_scores, per_core_scores):
    """Conservative CPU hardware proxy, not Single Thread or game FPS."""
    total = bisect_right(total_scores, cpu.raw_score) / max(1, len(total_scores))
    if not cpu.cores or cpu.cores <= 0 or not per_core_scores or is_intel_hybrid_cpu(getattr(cpu, 'name', '')):
        return {'total': total, 'per_core': None, 'effective': total}
    per_core = bisect_right(per_core_scores, cpu.raw_score / cpu.cores) / len(per_core_scores)
    return {'total': total, 'per_core': per_core, 'effective': min(total, per_core)}


def prefer_capacity_drive(current, drives, spec, goal, allowance):
    """Choose more space up to the planning goal within the remaining allowance."""
    baseline = spec(current)
    if baseline['capacity_gb'] >= goal:
        return current
    better = (drive for drive in drives
              if drive.price_rub <= current.price_rub + allowance
              and spec(drive)['capacity_gb'] > baseline['capacity_gb']
              and (baseline['interface'] != 'NVMe' or spec(drive)['interface'] == 'NVMe'))
    return max(better, key=lambda drive: (min(goal, spec(drive)['capacity_gb']),
                                         spec(drive)['interface'] == 'NVMe', -drive.price_rub),
               default=current)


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
    # Keep the cheapest offer in each existing planning tier per interface.
    # Otherwise several inexpensive 500 GB listings can hide every 2 TB SSD.
    if len(frontier) <= limit:
        return frontier
    anchors = {}
    for item in frontier:
        spec = evidence[item.id]
        capacity = spec['capacity_gb']
        tier = 1920 if capacity >= 1920 else 960 if capacity >= 960 else 0
        anchors.setdefault((spec['interface'], tier), item.id)
    keep = set(list(anchors.values())[:limit])
    for item in frontier:
        if len(keep) >= limit:
            break
        keep.add(item.id)
    return [item for item in frontier if item.id in keep]


def memory_candidates(items):
    """Pair identical sticks only when a current catalog row confirms quantity >= 2."""
    result = list(items)
    for item in items:
        pair = paired_memory(item)
        if pair is not None:
            result.append(pair)
    return result


@memoized_check
def paired_memory(item):
    if item.origin != 'catalog_import':
        return None
    data = read_offer_attributes(item.attributes)
    stock = data.get('catalog_import', {})
    if (stock.get('availability') != 'in_stock'
            or not isinstance(stock.get('quantity'), int) or stock['quantity'] < 2):
        return None
    cfg = memory_configuration(item)
    if not cfg or cfg['modules'] != 1 or cfg['capacity_gb'] not in (4, 8, 16, 32):
        return None
    combined = dict(data)
    combined.update({'capacity_gb': cfg['capacity_gb'] * 2, 'modules': 2,
                     'ram_type': cfg['ram_type'],
                     **({'speed_mhz': cfg['speed_mt_s']} if cfg['speed_mt_s'] else {})})
    return SimpleNamespace(
        id=-item.id, source=item.source, url=item.url,
        name=f"2×{cfg['capacity_gb']} GB ({item.name}; два отдельных модуля из одной позиции)",
        category=item.category, price_rub=item.price_rub * 2, condition=item.condition,
        hardware_id=item.hardware_id, observed_at=item.observed_at, origin=item.origin,
        attributes=json.dumps(combined), bundle_offer_ids=[item.id], bundle_quantity=2)


def memory_matches(memory, payload):
    config = _memory_configuration(memory.name, memory.attributes)
    return bool(config and config['ram_type'] == payload.ram_type and config['capacity_gb'] >= payload.ram_capacity_gb
                and config['modules'] == 2)


def memory_quality(config, requested_capacity):
    """Declared capacity/module proxy, never an FPS uplift.

    Speed remains a separate known/unknown field and is only a tie-breaker;
    an unknown rate cannot score as either slow or fast.
    """
    capacity = min(config['capacity_gb'], 32) / min(max(requested_capacity, 16), 32)
    return (max(.01, min(1.0, capacity)) * (config['modules'] / 2)) ** .5


def memory_speed_rank(config):
    """Advertised kit speed with diminishing purchasing benefit above the target."""
    target = {'DDR4': 3200, 'DDR5': 5600}.get(config['ram_type'])
    if not target or not config['speed_mt_s']:
        return 0
    return min(target, config['speed_mt_s']) / target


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
    """Reject only unusable score records; balance is ranked by task FPS."""
    def accepts(cpu, gpu):
        return cpu.raw_score > 0 and gpu.raw_score > 0

    return accepts


def cpu_board_matches(cpu, board, *, for_new_pair=False):
    # K/KF identifies an unlocked multiplier. It does not make a Z chipset a
    # socket compatibility requirement; B-series boards support these CPUs
    # when the board's socket and generation are compatible. Power limits,
    # BIOS support and overclocking remain separate board-specific checks.
    if (for_new_pair and ((cpu_turbo_power(cpu) or 0) > 125
                         or re.search(r'\b(?:Ryzen\s+9|i[79][ -]+1[2-4]\d{3})\b', cpu.name, re.I))
            and not allows_high_power_cpu(board.name)):
        return False
    if re.search(r'\b(?:A520|B550)M?\b', board.name, re.I):
        # ASUS CPU list, BIOS 2803 or newer. Do not extend this to other revisions.
        if (re.fullmatch(r'(?:AMD )?Ryzen 7 PRO 5755GE?', cpu.name, re.I)
                and (board_profile(board.name) or {}).get('model') == 'asus prime b550m-a'):
            return True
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

def forecast_candidates(options, game_name, mode, target_fps, resources=None):
    """Keep distinct CPU price/performance choices for every GPU."""
    from app.services.assembly_value import cpu_headroom_value

    if len(options) <= 120:
        return options
    by_gpu = {}
    for option in options:
        by_gpu.setdefault(option[1].id, []).append(option)
    candidates = []
    for group in by_gpu.values():
        cheapest = sorted(group, key=lambda o: (o[2], -o[0].raw_score, o[0].id))
        fastest = sorted(group, key=lambda o: (-o[6] if game_name == 'CS2' and mode == '1080p_low' else -o[7],
                                                -o[0].raw_score, o[2], o[0].id))
        proxy = sorted(group, key=lambda o: (-(o[3] or 0), o[2], o[0].id))
        crossing = [o for o in cheapest if o[3] is not None and o[3] >= target_fps]
        peak_fps = proxy[0][3]
        near_peak = [] if peak_fps is None else [
            o for o in cheapest if o[3] is not None and o[3] >= peak_fps - forecast_margin(peak_fps)
        ]
        reserve_candidate = []
        sound_pair = []
        roomy_candidate = []
        if resources and near_peak:
            initial = (crossing or near_peak)[0]
            initial_resources = resources[initial[0].id, initial[1].id]

            def reserve_value(option):
                return cpu_headroom_value(
                    resources[option[0].id, option[1].id], initial_resources,
                    price_ratio=option[2] / initial[2], fps=option[3],
                    initial_fps=initial[3], target=target_fps,
                )

            choice = max(near_peak, key=reserve_value)
            if reserve_value(choice) > 0:
                reserve_candidate = [choice]
            if initial_resources.get('weak_cpu_pair') or initial_resources.get('vrm_unverified'):
                for option in cheapest:
                    candidate = resources[option[0].id, option[1].id]
                    if not candidate.get('weak_cpu_pair') and not candidate.get('vrm_unverified'):
                        sound_pair = [option]
                        break
            roomy = [o for o in near_peak
                     if (spec := resources[o[0].id, o[1].id]).get('storage_interface') == 'NVMe'
                     and spec.get('storage_gb', 0) >= 960
                     and not (spec.get('weak_cpu_pair') or spec.get('vrm_unverified'))]
            if roomy:
                roomy_candidate = [max(roomy, key=lambda o: (
                    min(32, resources[o[0].id, o[1].id].get('ram_gb', 0)), o[0].raw_score, -o[2]))]
        selected = {o[0].id: o for o in (*cheapest[:2], *fastest[:2], *proxy[:1],
                                       *crossing[:1], *near_peak[:1], *reserve_candidate, *sound_pair,
                                       *roomy_candidate)}
        candidates.extend(selected.values())
    return candidates


def assemble_auto(payload, db, allowed_offer_ids=None, preferred_source=None, flexible=False, observed=False, *,
                  inventory_rows=None, search_diagnostics=None, hardware_rows=None, price_maps=None, tasks=None):
    from app.services.builds import build_options, desktop_gpu
    from app.services.fps_engine_v4 import supported_profile
    game_profile = supported_profile(payload.game)
    game_name = payload.game.value if hasattr(payload.game, 'value') else str(payload.game)
    tasks = task_profile(payload) if tasks is None else tasks
    value_policy = payload.selection_policy == 'target_fps' or tasks['work']
    improve_platform = value_policy and payload.objective != 'economy' and (
        payload.budget >= 150_000 or tasks['work'] and payload.budget >= 100_000)
    rank_by_forecast = payload.workload == 'gaming' and payload.selection_policy == 'target_fps'
    if rank_by_forecast:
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
            quality, _ = (quality_check(offer, payload.socket) if offer.category == 'cooler' else quality_check(offer))
            if quality is None:
                continue
            evidence[offer.id] = quality
        pool[offer.category].append(offer)
    for category in pool:
        # RAM alternatives must survive to the complete-build budget check;
        # the fixed category share used to discard kits before optimization.
        limit = payload.budget if value_policy or flexible or category in ('memory', 'storage') else part_limit(category, payload.budget, flexible=False)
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
    board_candidates = [item for item in pool['motherboard'] if board_matches(item, payload)]
    board_specs = {board.id: board_profile(board.name) for board in board_candidates}
    boards = shortlist(sorted(board_candidates, key=lambda row: (row.price_rub, row.id)), 12)
    if value_policy:
        known_outputs = [row for row in board_candidates if display_output(row)]
        boards.extend(row for row in shortlist(sorted(known_outputs, key=lambda row: row.price_rub), 4)
                      if row not in boards)
        reviewed = sorted((row for row in board_candidates if board_specs[row.id]),
                          key=lambda row: (-board_priority(board_specs[row.id], True), row.price_rub, row.id))
        boards.extend(row for row in shortlist(reviewed, 3) if row not in boards)
    memory = memory_shortlist([item for item in memory_candidates(pool['memory']) if memory_matches(item, payload)
                               and memory_configuration(item)['capacity_gb'] >= tasks.get('ram_need', 0)])
    memory_specs = {item.id: memory_configuration(item) for item in memory}
    cases = gaming_cases(pool['case'], payload.budget, payload.case_style, flexible=flexible,
                         whole_budget=value_policy, observed=observed)
    if payload.selected_case_offer_id is not None:
        cases = [item for item in cases if item.id == payload.selected_case_offer_id]
    # Keep a documented enclosure in the pool even when the cheapest
    # offers have no geometry. Respect explicit case and source selections.
    if payload.workload == 'gaming' and payload.selected_case_offer_id is None:
        from app.services.gaming_selection import roomy_cases
        cases = roomy_cases(cases)
    eligible_case_ids = {row.id for row in cases}
    cases = distinct_cases(cases)
    case_specs = {case.id: case_profile(case.name) for case in cases}
    if preferred_source:
        for item in distinct_cases(gaming_cases([item for item in pool['case'] if item.source==preferred_source],payload.budget,payload.case_style,flexible=flexible))[:3]:
            if payload.workload == 'gaming' and item.id not in eligible_case_ids:
                continue
            if (payload.selected_case_offer_id is None or item.id == payload.selected_case_offer_id) and item not in cases:
                cases.append(item)
                case_specs[item.id] = case_profile(item.name)
    if not boards or not memory or not cases:
        raise HTTPException(400, 'В найденных предложениях нет подходящей платы, настольной памяти нужного объёма или корпуса в бюджете.')
    case_options = shortlist(cases, 3)
    if value_policy:
        cheapest_cases = shortlist(sorted(cases, key=lambda row: row.price_rub), 4)
        long_cases = sorted((row for row in cases if case_gpu_limit(row) is not None),
                            key=lambda row: (-case_gpu_limit(row), row.price_rub))[:3]
        for case in (*cheapest_cases, *long_cases):
            if case not in case_options:
                case_options.append(case)
    # Keep a few taller alternatives even when inexpensive compact cases fill the shortlist.
    measurable_cases = [(height, case) for case in cases if (height := mounting_height(case, CASE_HEIGHT)) is not None]
    taller_cases = sorted(measurable_cases, key=lambda item: (-item[0], item[1].price_rub))[:3]
    case_options.extend(case for _, case in taller_cases if case not in case_options)
    if value_policy:
        reviewed = sorted((case for case in cases if case_specs.get(case.id)),
                          key=lambda row: (-case_specs[row.id]['room_priority'], row.price_rub, row.id))
        case_options.extend(row for row in shortlist(reviewed, 2) if row not in case_options)
        affordable_reviewed = sorted(reviewed, key=lambda row: (row.price_rub, row.id))
        case_options.extend(row for row in shortlist(affordable_reviewed, 2) if row not in case_options)
    case_ranks = {case.id: (case_specs.get(case.id) or {}).get('room_priority', 0) for case in case_options}
    reviewed_cases = sorted((case for case in case_options if case_ranks[case.id]),
                            key=lambda row: (-case_ranks[row.id], row.price_rub, row.id))
    bases = []
    from app.services.technical_evidence import storage_status
    # storage_status depends on board and interface (all accepted NVMe are 2280).
    # Quality and capacity were already checked for each drive individually.
    storage_groups = {}
    for drive in pool['storage']:
        if evidence[drive.id]['capacity_gb'] >= (payload.minimum_storage_gb or 0):
            storage_groups.setdefault(evidence[drive.id]['interface'], drive)
    drive_lists = {}
    for board in boards:
        checkpoint()
        interfaces = tuple(interface for interface, sample in storage_groups.items()
                           if (interface != 'NVMe' or nvme_board_evidence(board))
                           and storage_status(board, sample)['status'] != 'incompatible')
        if not interfaces:
            continue
        if interfaces not in drive_lists:
            storage = [item for item in pool['storage'] if evidence[item.id]['interface'] in interfaces
                       and evidence[item.id]['capacity_gb'] >= (payload.minimum_storage_gb or 0)]
            drive_lists[interfaces] = storage_shortlist(storage, evidence)
        drives = drive_lists[interfaces]
        dimm_slots = (board_specs[board.id] or {}).get('dimm_slots')
        max_ram = (board_specs[board.id] or {}).get('max_ram_gb')
        board_cases = [case for case in case_options if physical_fit(board, None, case, None, None)['status'] != 'incompatible']
        for ram, drive, case in product(memory, drives, board_cases):
            if dimm_slots is not None and memory_specs[ram.id]['modules'] > dimm_slots:
                continue
            if max_ram and memory_specs[ram.id]['capacity_gb'] > max_ram:
                continue
            base = [board, ram, drive, case]
            bases.append((sum(item.price_rub for item in base), base))
    def source_count(items):
        return sum(item.source == preferred_source for item in items) if preferred_source else 0
    bases.sort(key=lambda value: (-source_count(value[1]), value[0], tuple(item.id for item in value[1])))
    if not bases:
        raise HTTPException(400, 'Не удалось подтвердить совместимость накопителя с доступными платами в бюджете. Для NVMe нужен M.2 2280 PCIe; также можно выбрать внутренний SATA SSD.')
    # Automatic builds use found store offers, including when sources omitted.
    if price_maps is None:
        price_maps = {}
    if preferred_source not in price_maps:
        price_maps[preferred_source] = price_map(
            db, payload.price_sources or list(LABELS), allowed_offer_ids=allowed_offer_ids,
            preferred_source=preferred_source, observed=observed)
    prices = price_maps[preferred_source]
    hardware = list(db.scalars(select(Hardware))) if hardware_rows is None else hardware_rows
    boards_with_vrm_cooling = {board.id for board in boards if (board_specs[board.id] or {}).get('vrm_heatsink')}

    def suitable_boards(cpu):
        matching = {b.id for b in boards if cpu_board_matches(cpu, b, for_new_pair=True)}
        turbo = cpu_turbo_power(cpu) or 0
        if value_policy and (turbo > 125 or cooling_requirement(cpu) >= 3
                             or improve_platform and not tasks['office']):
            reviewed = matching & boards_with_vrm_cooling
            if turbo > 150 or cooling_requirement(cpu) >= 3:
                # Entry-level heatsink, no sustained high-power validation.
                limited = {i for i in reviewed if board_specs[i]['model'] == 'maxsun b660m gaming wifi ice'}
                reviewed -= limited
                matching -= limited
            if (reviewed or turbo >= 200 or re.search(r'\bRyzen\s+9\b', cpu.name, re.I)
                    or improve_platform and not tasks['office'] and boards_with_vrm_cooling):
                return reviewed
        return matching
    cpus = [item for item in hardware if item.type == 'CPU' and item.raw_score>0 and item.socket == payload.socket and item.id in prices]
    gpus = [item for item in hardware if item.type == 'GPU' and item.raw_score>0 and item.id in prices and desktop_gpu(item.name)]
    apus = [cpu for cpu in cpus if office_apu(cpu)
        and (payload.selected_cpu_id is None or cpu.id == payload.selected_cpu_id)
        and prices[cpu.id].source != 'reference']

    gpu_offers = {}
    fits = {}

    def selected_gpu_offer(gpu):
        if gpu.id not in gpu_offers:
            offer_id = getattr(prices[gpu.id], 'offer_id', None)
            gpu_offers[gpu.id] = selection_offer(db, offer_id)
        return gpu_offers[gpu.id]

    def fits_case(board, gpu_offer, case, supply, cooler):
        key = tuple(part.id if part is not None else None for part in (board, gpu_offer, case, supply, cooler))
        if key not in fits:
            compatible = physical_fit(board, gpu_offer, case, supply, cooler)['status'] != 'incompatible'
            if len(fits) >= 16384:
                return compatible
            fits[key] = compatible
        return fits[key]

    def prefer_roomier_case(board, gpu_offer, case, supply, cooler, allowance):
        rank = case_ranks[case.id]
        for candidate in reviewed_cases:
            if case_ranks[candidate.id] <= rank:
                break
            if (candidate.price_rub - case.price_rub <= allowance
                    and (not preferred_source or candidate.source == case.source)
                    and fits_case(board, gpu_offer, candidate, supply, cooler)):
                return candidate
        return case

    def integrated_option():
        if payload.workload == 'gaming':
            return None
        from app.services.workload_rules import detect_workloads
        graphical_tasks = any((rule.gpu_priority and not (
                              tasks['cpu_render'] and rule.label == '3D-моделирование и рендеринг'))
                              or rule.label.startswith(('Обработка фото', 'САПР'))
                              for rule in detect_workloads(payload.task_description))
        if (payload.selected_gpu_id is not None or graphical_tasks or tasks['ai'] or tasks['editing']
                or tasks['gpu_render'] or tasks['vram_need'] or tasks['software'] or tasks['gpu_passthrough']):
            return None
        choices = []
        supplies = sorted((row for row in pool['psu'] if evidence[row.id]['watts'] >= 450),
                          key=lambda row: row.price_rub)
        if not supplies:
            return None
        ordered_bases = sorted(bases, key=lambda item: item[0])
        economical = payload.objective == 'economy' or tasks['office'] or rank_by_forecast
        work_priority = (tasks['containers'] or tasks['cpu_render']) and payload.workload == 'cpu_work' and not economical
        if work_priority:
            cheapest_support = ordered_bases[0][0]
            def work_support(row):
                cost, (_, ram, drive, _) = row
                capacity = memory_specs[ram.id]['capacity_gb']
                storage = evidence[drive.id]['capacity_gb']
                ram_target = 64 if tasks['heavy_containers'] else 32
                return (.12 * min(1, capacity / ram_target) + .16 * min(1, storage / 1000)
                        - .20 * math.log(cost / cheapest_support))
            ordered_bases.sort(key=work_support, reverse=True)
        ordered_cpus = sorted(apus, key=lambda item: (
            -(item.raw_score if not economical else 0), prices[item.id].price_rub, item.id))
        for cpu in ordered_cpus:
            checkpoint()
            if (choices and not economical and not work_priority
                    and cpu.raw_score < choices[0][0].raw_score):
                break
            quote = prices[cpu.id]
            coolers = sorted((row for row in pool['cooler']
                              if evidence[row.id]['cooling_class'] >= cooling_requirement(cpu)),
                             key=lambda row: row.price_rub)
            if not coolers:
                continue
            affordable_bases = []
            allowed_boards = suitable_boards(cpu)
            sustained_load = tasks['cpu_render'] and cooling_requirement(cpu) >= 3
            for base_cost, base in ordered_bases:
                if quote.price_rub + base_cost + supplies[0].price_rub + coolers[0].price_rub > payload.budget:
                    if work_priority:
                        continue
                    break
                board, ram, drive, case = base
                if sustained_load and reviewed_cases and not (case_specs.get(case.id) or {}).get('ventilated'):
                    continue
                if board.id not in allowed_boards:
                    continue
                if display_output(board) is False:
                    continue
                for supply, cooler in product(supplies[:4], coolers[:8]):
                    total = quote.price_rub + base_cost + supply.price_rub + cooler.price_rub
                    if total <= payload.budget and fits_case(board, None, case, supply, cooler):
                        affordable_bases.append((cpu, [*base, supply, cooler], total))
                        break
                if len(affordable_bases) >= 48:
                    break
            if affordable_bases:
                minimum_total = min(option[2] for option in affordable_bases)
                def memory_value(option):
                    cfg = memory_specs[option[1][1].id]
                    speed_target = 3200 if payload.ram_type == 'DDR4' else 5200
                    if economical:
                        close_price = option[2] <= minimum_total + min(2000, round(minimum_total * .05))
                        return (display_output(option[1][0]) is True, close_price,
                                memory_speed_rank(cfg) if close_price else 0, -option[2], cfg['modules'] == 2)
                    return (cfg['modules'] == 2, cfg['capacity_gb'] >= 16,
                            min(cfg['speed_mt_s'] or 0, speed_target), -option[2])
                choices.append(affordable_bases[0] if work_priority else max(affordable_bases, key=memory_value))
        if not choices:
            return None
        cheapest_total = min(item[2] for item in choices)
        def integrated_rank(option):
            candidate, support, cost = option
            if work_priority:
                work = work_fit(tasks, candidate, None, memory_specs[support[1].id]['capacity_gb'],
                                evidence[support[2].id]['capacity_gb'])['score']
                value = work - .35 * math.log(cost / cheapest_total)
            else:
                value = candidate.raw_score if not economical else 0
            return (display_output(support[0]) is not True, -value, cost, candidate.id)
        cpu, supporting, total = min(choices, key=integrated_rank)
        if work_priority and tasks['containers']:
            # Keep the same memory, disk, core count and board for close CPU scores.
            best = -integrated_rank((cpu, supporting, total))[1]
            peers = [item for item in choices if item[2] < total and item[0].cores == cpu.cores
                     and item[1][:3] == supporting[:3] and -integrated_rank(item)[1] >= best - .03]
            if peers:
                cpu, supporting, total = min(peers, key=lambda item: item[2])
        if tasks['office'] and payload.objective != 'economy':
            peers = [option for option in choices if option[2] <= total * 1.35
                     and option[0].raw_score >= cpu.raw_score * 1.25
                     and display_output(option[1][0]) == display_output(supporting[0])]
            if peers:
                cpu, supporting, total = max(peers, key=lambda option: (option[0].raw_score, -option[2]))
        if value_policy:
            allowance = 0 if payload.objective == 'economy' else min(2000, round(total * .05))
            board, _, _, case, supply, cooler = supporting
            replacement = prefer_roomier_case(board, None, case, supply, cooler,
                                               min(allowance, payload.budget - total))
            total += replacement.price_rub - case.price_rub
            supporting[3] = replacement
        fit = work_fit(tasks, cpu, None, memory_configuration(supporting[1])['capacity_gb'],
                       evidence[supporting[2].id]['capacity_gb']) if tasks['work'] else None
        title = 'ПК для учёбы и повседневной работы'
        if tasks['cpu_render']:
            title = 'ПК для CPU-рендеринга'
        elif tasks['containers']:
            title = 'ПК для разработки и контейнеров'
        elif payload.purpose == 'programming' and not tasks['office']:
            title = 'ПК для разработки'
        result = {
            'scenario': 'build', 'workload': 'cpu_work', 'objective': payload.objective,
            'game': game_name, 'mode': payload.mode.value, 'variant_key': 'integrated_graphics',
            'title': title, 'integrated_graphics': True,
            'display_output_confirmed': display_output(supporting[0]),
            'gaming_fallback': payload.workload == 'gaming',
            'summary': ('Подходящая игровая сборка в бюджете не найдена. Состав рассчитан для повседневных задач.'
                        if payload.workload == 'gaming' else 'Встроенная графика используется для вывода изображения.'),
            'work_assessment': fit,
            'compatibility_notes': [('На плате указан видеовыход. Проверьте поддержку процессора в BIOS.'
                                    if display_output(supporting[0]) else
                                    'Видеовыход платы и поддержку процессора в BIOS нужно подтвердить перед покупкой.')],
            'actual_config': {'socket': payload.socket, 'ram_type': payload.ram_type,
                              'ram_capacity_gb': memory_configuration(supporting[1])['capacity_gb']},
            'parts': [{'type': 'CPU', 'id': cpu.id, 'name': cpu.name, 'price': prices[cpu.id].price_rub,
                       **public_price(prices[cpu.id])},
                      *[part(row, board_specs.get(row.id) or case_specs.get(row.id) or evidence.get(row.id), supporting[0])
                        for row in supporting]],
            'total_price': total, 'remaining_budget': payload.budget - total,
            'memory_configuration': memory_configuration(supporting[1]),
            'fps': None, 'selection_score': 0, 'target_reached': None,
            'selection_policy': payload.selection_policy, 'alternatives': [],
        }

        # Keep a complete same-platform memory alternative for many VMs.
        # The base remains independently priced, including the same SSD.
        if (work_priority and tasks['heavy_containers'] and payload.objective == 'balanced'
                and fit['ram_gb'] < 64):
            board, current = supporting[:2]
            profile = board_specs.get(board.id) or {}
            upgrades = [item for item in memory if memory_specs[item.id]['capacity_gb'] == 64
                        and (not profile.get('dimm_slots') or memory_specs[item.id]['modules'] <= profile['dimm_slots'])
                        and (not profile.get('max_ram_gb') or profile['max_ram_gb'] >= 64)
                        and (not preferred_source or item.source == current.source)
                        and total + item.price_rub - current.price_rub <= payload.budget]
            if upgrades:
                kit = min(upgrades, key=lambda item: (item.price_rub, -memory_speed_rank(memory_specs[item.id])))
                price = total + kit.price_rub - current.price_rub
                upgraded = {**result, 'total_price': price, 'remaining_budget': payload.budget - price,
                            'parts': [part(kit, None, board) if row['type'] == 'memory' else row.copy()
                                      for row in result['parts']],
                            'work_assessment': work_fit(tasks, cpu, None, 64, fit['storage_gb']),
                            'memory_configuration': memory_specs[kit.id],
                            'actual_config': {**result['actual_config'], 'ram_capacity_gb': 64}}
                return {**result, 'alternatives': [result, upgraded]}
        return result

    office_first = prefer_office_build(payload)
    integrated = None
    if (office_first or payload.workload == 'cpu_work' and (
            payload.purpose in ('office', 'programming') or tasks['cpu_render'] or tasks['cloud'])):
        integrated = integrated_option()
        if integrated and (office_first or not (tasks['cpu_render'] or tasks['containers'])):
            return integrated

    if payload.workload == 'gaming' and payload.selected_cpu_id is None and not value_policy:
        from app.services.gaming_selection import has_integrated_graphics
        cpus = [item for item in cpus if not has_integrated_graphics(item)]
    cpus=[h for h in cpus if payload.selected_cpu_id is None or h.id==payload.selected_cpu_id]
    gpus=[h for h in gpus if payload.selected_gpu_id is None or h.id==payload.selected_gpu_id]
    if value_policy and payload.selected_gpu_id is None:
        gpus = [gpu for gpu in gpus if not legacy_entry_gpu(gpu.name)]
    if tasks['software']:
        gpus = [gpu for gpu in gpus if supports_backend(gpu, tasks['software'])]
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
        orderings = [affordable, fast, efficient]
        if items[0].type == 'GPU' and (tasks['ai'] or tasks['vram_need'] or tasks['gpu_render'] or tasks['editing']):
            # The exact offer can disambiguate a GPU with several VRAM variants.
            memory_by_id = {h.id: offer_vram(h, selected_gpu_offer(h)) or 0 for h in items}
            threshold = tasks['vram_need']
            if threshold:
                rank_memory = sorted(efficient, key=lambda item: memory_by_id[item.id] < threshold)
            else:
                rank_memory = sorted(efficient, key=lambda item: -min(16, memory_by_id[item.id]))
            orderings.insert(0, rank_memory)
        if items[0].type == 'CPU' and tasks['quick_sync']:
            from app.services.assembly_value import quick_sync_available
            orderings.insert(0, sorted(affordable, key=lambda h: not quick_sync_available(h)))
        for group in zip(*orderings):
            for item in group:
                chosen.setdefault(item.id,item)
                if len(chosen)==limit:return list(chosen.values())
    original_counts=(len(cpus),len(gpus))
    # Empirical rank percentiles are stable across price-source scopes and
    # prevent CPU Mark's multi-core scale from being treated as FPS ratios.
    cpu_scores=sorted(item.raw_score for item in hardware if item.type=='CPU'
                      and item.socket==payload.socket and item.raw_score>0)
    per_core_scores=sorted(item.raw_score/item.cores for item in hardware if item.type=='CPU'
                           and item.socket==payload.socket and item.raw_score>0 and item.cores and item.cores>0
                           and not is_intel_hybrid_cpu(item.name))
    gpu_scores=sorted(item.raw_score for item in hardware if item.type=='GPU'
                      and item.raw_score>0 and desktop_gpu(item.name))
    cpus=bounded(cpus,settings.builder_max_cpu_candidates);gpus=bounded(gpus,settings.builder_max_gpu_candidates)
    deadline=time.monotonic()+settings.builder_seconds_per_profile
    timed_out=False;examined=0
    excluded = dict(platform=0, power_or_cooling=0, budget=0, physical_fit=0)
    options, compositions, work_assessments, forecasts, resources = [], {}, {}, {}, {}
    board_cpu_peak = {}
    # Board/CPU compatibility does not depend on the GPU. Do not repeat its
    # regex and attribute checks for every RAM/SSD/case combination of every GPU.
    cpu_bases={}
    bases_by_boards = {}
    cpu_geometries = {}
    support_prefix = {}
    supplies_by_gpu_and_watts = {}
    coolers_by_class = {}
    coolers_by_geometry = {}
    target_policy=payload.workload=='gaming' and payload.selection_policy=='target_fps' and game_profile is not None
    prioritize_gpu = (payload.workload == 'gaming' and payload.objective in ('balanced', 'performance')
                      and not (game_name == 'CS2' and payload.mode.value == '1080p_low'))
    additional_profiles = [profile for title in payload.additional_games if (profile := supported_profile(title)) is not None]
    pairs=ordered_hardware_pairs(cpus,gpus,prices,prioritize_gpu)
    if payload.workload == 'gaming' and not value_policy and not (payload.selected_cpu_id and payload.selected_gpu_id):
        accepts_pair = gaming_pair_budget_guard(hardware)
        eligible_pairs = [(cpu, gpu) for cpu, gpu in pairs if accepts_pair(cpu, gpu)]
        excluded['cpu_gpu_balance'] = len(pairs) - len(eligible_pairs)
        pairs = eligible_pairs
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def pair_fps(cpu, gpu, profile):
        return min(estimate_fps(cpu.raw_score, gpu.raw_score, gpu.name, game,
                                payload.mode, cpu.name)
                   for game in [profile, *additional_profiles])

    if target_policy:
        support_floor=min(cost for cost,_ in bases)+min(row.price_rub for row in pool['psu'])+min(row.price_rub for row in pool['cooler'])
        fps_band = forecast_margin(payload.target_fps)
        def priority(pair):
            cpu,gpu=pair
            fps=pair_fps(cpu, gpu, game_profile)
            floor=prices[cpu.id].price_rub+prices[gpu.id].price_rub+support_floor
            if payload.objective == 'performance':
                tier = cpu_preference(cpu) if fps >= payload.target_fps else 0
                return (floor > payload.budget, fps < payload.target_fps, -tier, -fps, floor, cpu.id, gpu.id)
            return (floor > payload.budget, fps < payload.target_fps,
                    floor if fps >= payload.target_fps else -(fps // fps_band),
                    floor, -fps, cpu.id, gpu.id)
        pairs=sorted(pairs,key=priority)
    prefer_support = (value_policy and payload.objective != 'economy'
                      and (improve_platform or tasks['work'] or not game_profile or payload.mode.value.startswith('4k')))
    ssd_goal = 2000 if tasks['video_4k'] or tasks['dev_game'] else 1000
    ram_goal = max(payload.ram_capacity_gb, 64 if tasks['video_4k'] or tasks['after_effects']
                   or tasks['training'] or tasks['heavy_containers'] else 32)
    board_ranks = {sustained: {id_: board_priority(spec, sustained) for id_, spec in board_specs.items()}
                   for sustained in (False, True)}
    cases_with_gpu_limit = {case.id for case in case_options if case_gpu_limit(case) is not None}
    cases_with_cooler_limit = {case.id for case in case_options if mounting_height(case, CASE_HEIGHT) is not None}
    documented_cases = sorted((case for case in case_options if case.id in cases_with_gpu_limit
                               and case.id in cases_with_cooler_limit), key=lambda row: row.price_rub)
    ram_by_geometry = {}
    drives_by_geometry = {}
    if value_policy:
        for price, (board, ram, drive, case) in bases:
            ram_by_geometry.setdefault((board.id, drive.id, case.id), []).append((price, ram))
            if prefer_support:
                drives_by_geometry.setdefault((board.id, ram.id, case.id), {})[drive.id] = drive

    def support_key(row, pressure):
        cost, items = row
        ram = memory_specs[items[1].id]
        drive = evidence[items[2].id]
        vrm = pressure == 2 and items[0].id not in boards_with_vrm_cooling
        if payload.objective == 'economy':
            return (vrm, cost)
        equipment = (board_ranks[bool(pressure)][items[0].id] + case_ranks[items[3].id]) if improve_platform else 0
        # 960 GB and 1 TB belong to the same planning tier. Protect project
        # space before paying for optional motherboard or case equipment.
        storage_goal = round(ssd_goal * .96) if improve_platform else ssd_goal
        return (vrm, -min(ram_goal, ram['capacity_gb']), -min(storage_goal, drive['capacity_gb']), -equipment,
                not ram['dual_channel_potential'] if improve_platform else False,
                drive['interface'] != 'NVMe' if improve_platform else False, -memory_speed_rank(ram), cost)

    support_ranks = {pressure: {id(row[1]): support_key(row, pressure) for row in bases}
                     for pressure in (0, 1, 2)} if value_policy else {}
    nvme_by_geometry = {}
    if improve_platform and not preferred_source:
        for row in bases:
            board, ram, drive, case = row[1]
            spec = evidence[drive.id]
            if spec['interface'] == 'NVMe':
                key = (board.id, ram.id, case.id)
                nvme_by_geometry.setdefault(key, {}).setdefault(spec['capacity_gb'], row)

    def best_support(compatible, count, pressure):
        key = (id(compatible), pressure)
        if key not in support_prefix:
            prefix = []
            ranks = support_ranks[pressure]
            best_rank = None
            for row in compatible:
                rank = ranks[id(row[1])]
                if best_rank is None or rank < best_rank:
                    best, best_rank = row, rank
                prefix.append(best)
            support_prefix[key] = prefix
        return support_prefix[key][count - 1]

    def prefer_faster_memory(base, base_cost, budget):
        board, ram, drive, case = base
        current = memory_specs[ram.id]
        current_rank = (current['dual_channel_potential'], memory_speed_rank(current))
        if current_rank == (True, 1):
            return base
        # Spend a bounded amount on a better kit within the same complete
        # build. Capacity and the required board/drive/case stay fixed.
        limit = ram.price_rub + max(0, min(budget - base_cost, 4000, round(base_cost * .05)))
        best, best_rank = ram, current_rank
        for _, candidate in ram_by_geometry[board.id, drive.id, case.id]:
            if candidate.price_rub > limit:
                break
            if preferred_source and candidate.source != ram.source:
                continue
            spec = memory_specs[candidate.id]
            rank = (spec['dual_channel_potential'], memory_speed_rank(spec))
            if spec['capacity_gb'] >= current['capacity_gb'] and rank > best_rank:
                best, best_rank = candidate, rank
        return [board, best, drive, case]

    def prefer_nvme(chosen, candidates):
        cost, items = chosen
        drive = items[2]
        spec = evidence[drive.id]
        if spec['interface'] == 'NVMe':
            return chosen
        premium = 0 if payload.objective == 'economy' else max(1000, round(drive.price_rub * .25))
        if improve_platform and not preferred_source and candidates:
            board, ram, _, case = items
            limit = min(candidates[-1][0], cost + premium)
            rows = nvme_by_geometry.get((board.id, ram.id, case.id), {})
            return min((row for capacity, row in rows.items()
                        if capacity >= spec['capacity_gb'] and row[0] <= limit),
                       key=lambda row: row[0], default=chosen)
        # Candidates are a price-ordered slice of this CPU's compatible bases.
        for row in candidates:
            if row[0] > cost + premium:
                break
            alternative = evidence[row[1][2].id]
            same_geometry = row[1][0].id == items[0].id and row[1][3].id == items[3].id
            if ((not improve_platform or same_geometry) and row[1][1].id == items[1].id
                    and alternative['interface'] == 'NVMe'
                    and alternative['capacity_gb'] >= spec['capacity_gb']):
                return row
        return chosen

    for cpu, gpu in pairs:
        checkpoint()
        if time.monotonic()>deadline:
            timed_out=True;break
        examined+=1
        if cpu.id not in cpu_bases:
            # Within one socket and request, CPUs with the same accepted board
            # IDs share the entire ordered list; power and cooling stay per CPU.
            compatible_boards = frozenset(suitable_boards(cpu))
            if compatible_boards not in bases_by_boards:
                compatible = [row for row in bases if row[1][0].id in compatible_boards]
                if preferred_source:
                    compatible.sort(key=lambda row: (row[0], -source_count(row[1])))
                costs = [row[0] for row in compatible]
                bases_by_boards[compatible_boards] = (compatible, costs, costs[0] if costs else payload.budget + 1)
            cpu_bases[cpu.id] = bases_by_boards[compatible_boards]
        compatible,costs,minimum_base=cpu_bases[cpu.id]
        if not compatible:
            excluded['platform'] += 1
            continue
        gpu_offer = selected_gpu_offer(gpu)
        watts, cooling = psu_requirement(cpu, gpu, gpu_offer=gpu_offer), cooling_requirement(cpu)
        from app.services.technical_evidence import psu_status
        supply_key = (gpu.id, watts)
        if supply_key not in supplies_by_gpu_and_watts:
            # PSU connector evidence depends on the GPU and required watts.
            from app.services.gpu_specs import card_specs
            native = card_specs(getattr(gpu_offer, 'name', '')).get('native_16pin')
            supplies_by_gpu_and_watts[supply_key] = sorted((
                item for item in pool['psu'] if evidence[item.id]['watts'] >= watts
                and (not native or evidence[item.id].get('native_gpu_power'))
                and psu_status(item, cpu, gpu, gpu_offer=gpu_offer)['status'] != 'incompatible'), key=lambda item: item.price_rub)
        supplies = supplies_by_gpu_and_watts[supply_key]
        high_cpu_load = (cpu_turbo_power(cpu) or 0) > 125 or cooling >= 3
        sustained = tasks['work'] or high_cpu_load or watts >= 750
        pressure = 2 if high_cpu_load else int(sustained)
        rank_support = prefer_support or value_policy and high_cpu_load and bool(boards_with_vrm_cooling)
        if cooling not in coolers_by_class:
            coolers_by_class[cooling] = sorted((item for item in pool['cooler']
                                               if evidence[item.id]['cooling_class'] >= cooling),
                                              key=lambda item: item.price_rub)
        coolers = coolers_by_class[cooling]
        if not supplies or not coolers:
            excluded['power_or_cooling'] += 1
            continue
        cheapest_supply = supplies[0]
        cheapest_cooler = coolers[0]
        supply, cooler = cheapest_supply, cheapest_cooler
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
        if value_policy:
            cost, base = cheapest
            if rank_support:
                base_cost = pair_cost + cheapest_cost + supply.price_rub + cooler.price_rub
                support_count = bisect_right(costs, min(base_limit, cheapest_cost + round(base_cost * .10)))
                candidates = viable[:support_count]
                if preferred_source:
                    cost, base = min(candidates, key=lambda row: support_ranks[pressure][id(row[1])])
                else:
                    cost, base = best_support(compatible, support_count, pressure)
            cost, base = prefer_nvme((cost, base), candidates)
        else:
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
                    cfg = memory_specs[candidate[1].id]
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
        if payload.budget >= 70000 and not value_policy:
            towers = [item for item in coolers if evidence[item.id]['cooling_class'] >= 2
                      and (cooler.source != preferred_source or item.source == preferred_source)
                      and item.price_rub <= cooler.price_rub + 1500
                      and base_cost + supply.price_rub + item.price_rub <= payload.budget]
            cooler = towers[0] if towers else cooler
        if payload.budget >= 100000 and not value_policy:
            gold = [item for item in supplies if 'Gold' in evidence[item.id]['label']
                    and (supply.source != preferred_source or item.source == preferred_source)
                    and item.price_rub <= supply.price_rub + 1000
                    and base_cost + item.price_rub + cooler.price_rub <= payload.budget]
            supply = gold[0] if gold else supply
        known_gpu_size = gpu_offer is not None and documented_gpu_length(gpu_offer.name) is not None
        entry_price = pair_cost + cheapest_cost + cheapest_supply.price_rub + cheapest_cooler.price_rub
        support_budget = min(payload.budget, entry_price + round(entry_price * .10))
        if value_policy:
            total = pair_cost + cost + supply.price_rub + cooler.price_rub
            case_budget = support_budget if improve_platform else min(payload.budget, round(entry_price * 1.05))
            allowance = min(0, case_budget - total) if payload.objective == 'economy' else case_budget - total
            candidate = prefer_roomier_case(base[0], gpu_offer, base[3], supply, cooler, allowance)
            if candidate.id != base[3].id:
                cost += candidate.price_rub - base[3].price_rub
                base = [*base[:3], candidate]
        prefer_checked_case = bool(value_policy and known_gpu_size and cases_with_gpu_limit)
        needs_geometry = not fits_case(base[0], gpu_offer, base[3], supply, cooler) or (
            value_policy and (prefer_checked_case and base[3].id not in cases_with_gpu_limit
                              or cooler_case_clearance(base[3], cooler) is None))
        if needs_geometry and value_policy:
            for candidate in documented_cases:
                premium = candidate.price_rub - base[3].price_rub
                if pair_cost + cost + supply.price_rub + cooler.price_rub + premium > support_budget:
                    break
                if ((not preferred_source or candidate.source == base[3].source)
                        and cooler_case_clearance(candidate, cooler) is not None
                        and fits_case(base[0], gpu_offer, candidate, supply, cooler)):
                    cost += premium
                    base = [*base[:3], candidate]
                    needs_geometry = False
                    break
        if needs_geometry:
            for candidate in case_options:
                premium = candidate.price_rub - base[3].price_rub
                if (candidate.id != base[3].id
                        and pair_cost + cost + supply.price_rub + cooler.price_rub + premium <= payload.budget
                        and cooler_case_clearance(candidate, cooler) is not None
                        and fits_case(base[0], gpu_offer, candidate, supply, cooler)):
                    cost += premium
                    base = [*base[:3], candidate]
                    break
            needs_geometry = not fits_case(base[0], gpu_offer, base[3], supply, cooler)
        if needs_geometry:
            replacement = None
            candidate_supplies = shortlist(supplies, 4)
            if cpu.id not in cpu_geometries:
                geometries = {}
                for row in compatible:
                    geometry = (row[1][0].id, row[1][3].id)
                    geometries.setdefault(geometry, row)
                cpu_geometries[cpu.id] = tuple(geometries.values())
            for candidate_cost, candidate_base in cpu_geometries[cpu.id]:
                if candidate_cost > base_limit:
                    break
                candidate_board = candidate_base[0]
                candidate_case = candidate_base[3]
                # Board and GPU dimensions alone can rule out this geometry.
                # Unknown PSU/cooler dimensions never rule it out here.
                if not fits_case(candidate_board, gpu_offer, candidate_case, None, None):
                    continue
                cooling_key = (candidate_case.id, cooling)
                if cooling_key not in coolers_by_geometry:
                    fitted, unknown = [], []
                    for candidate_cooler in coolers:
                        clearance = cooler_case_clearance(candidate_case, candidate_cooler)
                        if clearance is None:
                            unknown.append(candidate_cooler)
                        elif clearance >= 0:
                            fitted.append(candidate_cooler)
                    coolers_by_geometry[cooling_key] = [(False, item) for item in shortlist(fitted,4)] + [(True, item) for item in shortlist(unknown,4)]
                for candidate_supply,(unverified,candidate_cooler) in product(candidate_supplies,coolers_by_geometry[cooling_key]):
                    total=pair_cost+candidate_cost+candidate_supply.price_rub+candidate_cooler.price_rub
                    rank = (prefer_checked_case and candidate_case.id not in cases_with_gpu_limit,
                            unverified, high_cpu_load and
                            (candidate_board.id not in boards_with_vrm_cooling or total > support_budget), total)
                    if (total <= payload.budget and (replacement is None or rank < replacement[:4])
                            and fits_case(candidate_board, gpu_offer, candidate_case, candidate_supply, candidate_cooler)):
                        replacement = (*rank, candidate_cost, candidate_base, candidate_supply, candidate_cooler)
            if replacement is None:
                excluded['physical_fit'] += 1
                continue
            gpu_clearance_unverified, cooler_clearance_unverified, _, minimum_total, cost, base, supply, cooler = replacement
            if value_policy:
                board, _, _, case = base
                support_limit = cost + min(payload.budget - minimum_total, round(minimum_total * .10))
                compatible_geometry = {(board.id, case.id)}
                if improve_platform or rank_support:
                    support_budget = min(payload.budget, minimum_total + round(minimum_total * .10))
                    compatible_geometry.update(
                        (candidate[0].id, candidate[3].id)
                        for candidate_cost, candidate in cpu_geometries[cpu.id]
                        if candidate_cost <= support_limit
                        and (not prefer_checked_case or gpu_clearance_unverified or candidate[3].id in cases_with_gpu_limit)
                        and (cooler_clearance_unverified or cooler_case_clearance(candidate[3], cooler) is not None)
                        and fits_case(candidate[0], gpu_offer, candidate[3], supply, cooler))
                compatible_support = [row for row in viable[:bisect_right(costs, support_limit)]
                                      if (row[1][0].id, row[1][3].id) in compatible_geometry]
                if rank_support:
                    cost, base = min(compatible_support, key=lambda row: support_ranks[pressure][id(row[1])])
                if payload.objective == 'economy':
                    compatible_support = [row for row in compatible_support if row[0] <= cost]
                cost, base = prefer_nvme((cost, base), compatible_support)
        if prefer_support:
            board, ram, drive, case = base
            allowance = support_budget - pair_cost - cost - supply.price_rub - cooler.price_rub
            candidates = (item for item in drives_by_geometry.get((board.id, ram.id, case.id), {}).values()
                          if not preferred_source or item.source == drive.source)
            upgraded = prefer_capacity_drive(drive, candidates, lambda item: evidence[item.id],
                                             round(ssd_goal * .96), allowance)
            cost += upgraded.price_rub - drive.price_rub
            base = [board, ram, upgraded, case]
        if improve_platform and sustained:
            # One allowance shared with the board, case, memory and storage.
            extra = max(0, support_budget - pair_cost - cost - supply.price_rub - cooler.price_rub)

            def supply_priority(row):
                spec = evidence[row.id]
                native = spec['native_gpu_power'] and bool(re.search(r'\bRTX\s*(?:40|50)[789]0\b', gpu.name, re.I))
                return native, spec['watts'] <= watts + 100, bool(spec['protections']), -row.price_rub

            for candidate in sorted(supplies, key=supply_priority, reverse=True):
                if supply_priority(candidate) <= supply_priority(supply):
                    break
                if (candidate.price_rub <= supply.price_rub + extra
                        and (not preferred_source or candidate.source == supply.source)
                        and fits_case(base[0], gpu_offer, base[3], candidate, cooler)):
                    extra -= candidate.price_rub - supply.price_rub
                    supply = candidate
                    break
            for candidate in sorted(coolers, key=lambda row: (-evidence[row.id]['cooling_class'], row.price_rub)):
                if evidence[candidate.id]['cooling_class'] <= evidence[cooler.id]['cooling_class']:
                    break
                if (candidate.price_rub <= cooler.price_rub + extra
                        and (not preferred_source or candidate.source == cooler.source)
                        and cooler_case_clearance(base[3], candidate) is not None
                        and fits_case(base[0], gpu_offer, base[3], supply, candidate)):
                    cooler = candidate
                    break
        if value_policy:
            base = prefer_faster_memory(base, pair_cost + cost + supply.price_rub + cooler.price_rub, payload.budget)
        components = [*base, supply, cooler]
        cost = prices[cpu.id].price_rub + prices[gpu.id].price_rub + sum(item.price_rub for item in components)
        if cost > payload.budget:
            excluded['budget'] += 1
            continue
        memory_info = memory_specs[base[1].id]
        selected_vram = offer_vram(gpu, gpu_offer)
        if tasks['work']:
            work_assessments[cpu.id, gpu.id] = work_fit(
                tasks, cpu, gpu, memory_info['capacity_gb'], evidence[base[2].id]['capacity_gb'],
                evidence[base[2].id]['interface'], offer_vram_gb=selected_vram)
        # Keep legacy FPS independent of uncalibrated RAM/channel heuristics.
        fps = pair_fps(cpu, gpu, game_profile) if game_profile is not None else None
        # Equal-weight geometric mean of normalized CPU Mark, GPU G3D Mark,
        # and declared RAM quality. This is a hardware proxy, not calibrated FPS.
        ram_score=memory_quality(memory_info,payload.ram_capacity_gb)
        cpu_norm=cpu_gaming_percentile(cpu,cpu_scores,per_core_scores)['effective']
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
        if value_policy:
            board = base[0]
            vrm_unverified = high_cpu_load and board.id not in boards_with_vrm_cooling
            if not vrm_unverified:
                board_cpu_peak[board.id] = max(cpu.raw_score, board_cpu_peak.get(board.id, 0))
            resources[cpu.id, gpu.id] = {
                'gpu_id': gpu.id, 'cpu_mark': cpu.raw_score, 'ram_gb': memory_info['capacity_gb'],
                'gpu_work_index': gpu.raw_score if tasks['ai'] or tasks['gpu_render'] or tasks['editing'] or tasks['software'] else None,
                'ram_speed_rank': memory_speed_rank(memory_info) if memory_info['speed_mt_s'] else None,
                'weak_cpu_pair': (
                    (payload.workload == 'gaming' and gpu.raw_score >= 25_000
                     or improve_platform and (tasks['gpu_render'] or tasks['editing'] or tasks['ai'])
                     and gpu.raw_score >= 20_000)
                    and cpu_preference(cpu) < 3 and payload.selected_cpu_id is None),
                'vrm_unverified': vrm_unverified,
                'storage_gb': evidence[base[2].id]['capacity_gb'],
                'storage_interface': evidence[base[2].id]['interface'],
                'cpu_reserve': (cpu_reserve(cc, gc, payload.target_fps)
                                if target_policy and not cpu_limited and not payload.additional_games else None),
                'gpu_bound': target_policy and cc >= 1.4 * gc,
                'meets_work_profile': work_assessments.get((cpu.id, gpu.id), {}).get('meets_work_profile', False),
                'vram_requirement_met': work_assessments.get((cpu.id, gpu.id), {}).get('vram_requirement_met'),
                'vram_gb': selected_vram,
                'backend': work_assessments.get((cpu.id, gpu.id), {}).get('backend'),
                'compare_backends': tasks['ai'] and not tasks['software'],
                'platform_quality': ((board_ranks[sustained][board.id] + case_ranks[base[3].id] if improve_platform else 0)
                                     + platform_priority(payload.socket, payload.ram_type,
                                                         cost if payload._unlimited_selection else payload.budget)),
            }
        options.append(option)
        compositions[(cpu.id, gpu.id)] = components
    if search_diagnostics is not None:
        search_diagnostics.append({
            'socket': payload.socket, 'ram_type': payload.ram_type, 'pairs_examined': examined,
            'time_limit_reached': timed_out, 'cpu_candidates': len(cpus), 'gpu_candidates': len(gpus),
            'original_cpu_candidates': original_counts[0], 'original_gpu_candidates': original_counts[1],
            'excluded_pairs': excluded,
        })
    options = [o for o in options if (payload.selected_cpu_id is None or o[0].id == payload.selected_cpu_id)
               and (payload.selected_gpu_id is None or o[1].id == payload.selected_gpu_id)]
    forecast_options = []
    if options and rank_by_forecast:
        from app.services.adaptive_fps import compare_adaptive_results, build_forecast_catalog, forecast_build_pair
        from app.services.benchmark_model_v2 import has_native_pair_measurement

        # Preserve each affordable GPU tier and a range of CPU prices.
        # Large inventories use a bounded sample per GPU instead of spending
        # the entire forecasting pass on one platform or one video card.
        candidates = forecast_candidates(options, game_name, payload.mode.value, payload.target_fps, resources)

        resolution, preset = payload.mode.value.rsplit('_', 1)
        if resolution == '4k':
            resolution = '4K'
        catalog = build_forecast_catalog(hardware)
        games = (game_name, *payload.additional_games)
        needs_pair = [game for game in games if supported_profile(game) is None]
        cohorts = []
        for option in candidates:
            checkpoint()
            cpu, gpu = option[:2]
            # GPU-only references cannot rank systems. The final choices
            # still get their complete evidence in builds._assemble_request.
            if any(not has_native_pair_measurement(cpu.name, gpu.name, game, preset) for game in needs_pair):
                continue
            ram = memory_specs[compositions[cpu.id, gpu.id][1].id]
            predictions = [forecast_build_pair(cpu, gpu, game, resolution, preset, ram['ram_type'],
                                               2 if ram['modules'] >= 2 else 1, ram['capacity_gb'], catalog)
                           for game in games]
            if not all(item.get('can_rank') and item.get('average_fps') is not None for item in predictions):
                continue
            forecasts[cpu.id, gpu.id] = predictions
            option = (*option[:3], min(item['average_fps'] for item in predictions), *option[4:])
            spec = resources[cpu.id, gpu.id]
            if (spec['vrm_unverified'] and option[3] >= payload.target_fps and game_profile is not None
                    and len(predictions) == 1
                    and predictions[0].get('technical_details', {}).get('status') == 'legacy_profile_estimate'):
                outlook = fps_outlook(option[3], gpu.name, game_profile, payload.mode)
                spec['target_uncertain'] = outlook['minimum'] < payload.target_fps
            cohort = next((options for reference, options in cohorts if all(
                compare_adaptive_results(left, right)['gain_fps'] is not None
                for left, right in zip(reference, predictions))), None)
            if cohort is None:
                cohorts.append((predictions, [option]))
            else:
                cohort.append(option)
        # Compare FPS only within a common game/settings/evidence cohort.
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
        integrated = integrated or integrated_option()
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
    if forecast_options and payload.selected_gpu_id is None:
        forecast_options = [option for option in forecast_options if option[3] >= 15]
    if value_policy:
        for key, evidence_for_build in resources.items():
            evidence_for_build['upgrade_cpu_mark'] = board_cpu_peak.get(compositions[key][0].id)
        pool_for_rank = forecast_options if forecast_options else options
        if rank_by_forecast and not forecast_options:
            from app.services.steam_storage import recommended_reference
            references = [ref for game in (game_name, *payload.additional_games)
                          if (ref := recommended_reference(game, db))]
            if references:
                from app.services.assembly_value import requirement_fit
                for cpu, gpu, *_ in options:
                    spec = resources[cpu.id, gpu.id]
                    spec['recommended_fit'], spec['reference_status'] = requirement_fit(
                        references, cpu.raw_score, gpu.raw_score, spec['ram_gb'], spec['vram_gb'])
                    spec['game_requirements'] = references
                    # A published reference is not an FPS model. For a higher
                    # requested resolution compare GPU headroom on the same
                    # complete-build price basis, without extrapolating FPS.
                    heights = {'720p': 720, '1080p': 1080, '1440p': 1440, '2160p': 2160, '4k': 2160}
                    requested = heights.get(payload.mode.value.split('_')[0])
                    published = max((heights.get(ref.get('target_resolution'), 0) for ref in references), default=0)
                    if requested and requested > (published or 1080):
                        spec['resolution_gpu_mark'] = gpu.raw_score
        roles = value_choices(pool_for_rank, payload.target_fps, cost=lambda o: o[2],
                              fps=lambda o: o[3] if forecast_options else None,
                              socket=lambda _: payload.socket,
                              fit=lambda o: work_assessments.get((o[0].id, o[1].id), {}).get('score'),
                              objective=payload.objective, unlimited=payload._unlimited_selection,
                              work_only=payload.workload == 'cpu_work',
                              resources=lambda o: resources[(o[0].id, o[1].id)])
        # Keep the strongest comparable option for cross-platform comparison.
        # Its public role still depends on the marginal benefit at that stage.
        if forecast_options:
            # Keep the original cost baseline across sockets. Otherwise the
            # second pass can price upgrades against an already upgraded build.
            if payload.objective == 'balanced':
                entry = min((o for o in forecast_options if o[3] >= payload.target_fps),
                            key=lambda o: o[2], default=None)
                if entry is not None and all(item is not entry for _, item in roles):
                    roles.append(('economy', entry))
            peak = max(forecast_options, key=lambda o: (o[3], -o[2]))
            if all(item is not peak for _, item in roles):
                roles.append(('maximum', peak))
            main = roles[0][1]
            cheaper_peer = min((o for o in forecast_options if o[1].id == main[1].id
                                and o[3] >= main[3] - forecast_margin(main[3])
                                and (main[3] < payload.target_fps or o[3] >= payload.target_fps)),
                               key=lambda o: o[2], default=main)
            if all(item is not cheaper_peer for _, item in roles):
                roles.append(('minimum', cheaper_peer))
            if payload.objective == 'balanced':
                peers = [o for o in forecast_options if o[1].id == main[1].id
                         and o[3] >= main[3] - forecast_margin(main[3])
                         and (main[3] < payload.target_fps or o[3] >= payload.target_fps)
                         and (spec := resources[o[0].id, o[1].id]).get('storage_interface') == 'NVMe'
                         and spec['storage_gb'] >= 960
                         and not (spec['weak_cpu_pair'] or spec['vrm_unverified'])]
                if peers:
                    roomy = max(peers, key=lambda o: (
                        min(32, resources[o[0].id, o[1].id]['ram_gb']), o[0].raw_score, -o[2]))
                    if all(item is not roomy for _, item in roles):
                        roles.append(('balanced', roomy))
        variants = [(role, ROLE_TITLES[role], 'Подбор по задаче и полной стоимости.', option)
                    for role, option in roles]
    else:
        variants = build_options(options, payload.target_fps, payload.game, payload.mode, payload.workload, payload.objective,
                             hardware_score=(lambda option: option[4]) if payload.workload=='gaming' else None,
                             hardware_rank=(lambda option: (option[6],option[7],option[8],option[4],-option[2])
                                            if payload.objective=='performance' else
                                            (option[5],option[6],option[4],-option[2]))
                             if payload.workload=='gaming' and payload.objective in ('balanced','performance') else None)

    def render(option, key='recommended', title='Рекомендуемая', summary='Сбалансированная игровая конфигурация в вашем бюджете.'):
        cpu, gpu, _, fps = option[:4]
        if tasks['work']:
            summary = 'Подбор по требованиям задач, характеристикам и полной стоимости.'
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
        if improve_platform and rank_by_forecast and key in ('performance', 'maximum', 'performance_alternative'):
            ram, drive, case = supporting[1:4]
            current_total = prices[cpu.id].price_rub + prices[gpu.id].price_rub + sum(
                item.price_rub for item in supporting)
            allowance = min(payload.budget - current_total, round(current_total * .10))
            supporting[2] = prefer_capacity_drive(
                drive, drives_by_geometry.get((board.id, ram.id, case.id), {}).values(),
                lambda item: evidence[item.id], round(ssd_goal * .96), allowance)
        if payload.selected_case_offer_id is None and not target_policy and not rank_by_forecast and not value_policy:
            index = {'recommended': 0, 'value': 1, 'performance': 2}[key]
            base_cost = sum(item.price_rub for item in supporting) - supporting[3].price_rub
            gpu_offer = selected_gpu_offer(gpu)
            supply, cooler = supporting[4:6]
            pair_cost = prices[cpu.id].price_rub + prices[gpu.id].price_rub
            alternatives = [
                case for case in cases
                if pair_cost + base_cost + case.price_rub <= payload.budget
                and fits_case(board, gpu_offer, case, supply, cooler)
            ]
            if alternatives:
                preferred_cases = [case for case in alternatives if not preferred_source or
                                   supporting[3].source != preferred_source or case.source == preferred_source]
                if preferred_cases:
                    supporting[3] = preferred_cases[min(index, len(preferred_cases) - 1)]
        parts = [{'type': item.type, 'id': item.id, 'name': item.name, 'price': prices[item.id].price_rub,
                  **({'vram_gb': offer_vram(item, selected_gpu_offer(item))} if item.type == 'GPU' else {}),
                  **public_price(prices[item.id])} for item in (cpu, gpu)]
        parts += [part(item, board_specs.get(item.id) or case_specs.get(item.id) or evidence.get(item.id), board)
                  for item in supporting]
        total = sum(item['price'] for item in parts)
        gaming_metrics = payload.workload != 'cpu_work' and game_profile is not None
        outlook = fps_outlook(fps, gpu.name, game_profile, payload.mode) if gaming_metrics else None
        memory_info = memory_configuration(supporting[1])
        board_memory_slots = (board_specs.get(board.id) or {}).get('dimm_slots')
        memory_slots_note = (f' На плате {board_memory_slots} слота DIMM.' if board_memory_slots
                             else ' Число слотов платы уточните по спецификации.')
        hardware_metrics = None if payload.workload=='cpu_work' else {
            'cpu_passmark': cpu.raw_score, 'gpu_g3d_mark': gpu.raw_score,
            'cpu_catalog_percentile': bisect_right(cpu_scores,cpu.raw_score)/max(1,len(cpu_scores)),
            'cpu_per_core_percentile': cpu_gaming_percentile(cpu,cpu_scores,per_core_scores)['per_core'],
            'cpu_gaming_proxy_percentile': cpu_gaming_percentile(cpu,cpu_scores,per_core_scores)['effective'],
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
        selection_basis = ('workload_value' if tasks['work'] else 'target_fps_value_in_budget' if target_policy and value_policy else 'cpu_mark' if payload.workload=='cpu_work' else
                           'cpu_gaming_proxy_then_gpu_percentile' if payload.objective=='performance' and cpu_limited_build else
                           'gpu_percentile_then_cpu_gaming_proxy' if payload.objective=='performance' else
                           'weakest_normalized_cpu_gpu_ram_hardware_dimension')
        if 'recommended_fit' in resources.get((cpu.id, gpu.id), {}):
            selection_basis = 'recommended_requirements'
        return {'solver_diagnostics':{'method':'bounded joint search','cpu_candidates':len(cpus),'gpu_candidates':len(gpus),'original_cpu_candidates':original_counts[0],'original_gpu_candidates':original_counts[1],'pairs_examined':examined,'excluded_pairs':dict(excluded),'time_limit_reached':timed_out,'global_optimum_proven':False},'workload':payload.workload,'objective':payload.objective, 'selection_score':fps if target_policy else cpu.raw_score if payload.workload=='cpu_work' else option[5], 'selection_basis':selection_basis, 'hardware_quality_score':None if payload.workload=='cpu_work' else option[4], 'hardware_quality_basis':None if payload.workload=='cpu_work' else 'conservative_cpu_mark_total_and_per_core_percentile_gpu_g3d_and_declared_ram_proxy', 'hardware_metrics':hardware_metrics, 'scenario': 'build', 'game': game_name, 'mode': payload.mode.value, 'variant_key': key, 'title': title, 'summary': summary,
                'actual_config': {'socket':payload.socket,'ram_type':payload.ram_type,'ram_capacity_gb':memory_info['capacity_gb']},
                'build_role': key if value_policy else None,
                '_selection_forecasts': forecasts.get((cpu.id, gpu.id)),
                '_selection_resources': resources.get((cpu.id, gpu.id)),
                'work_assessment': work_assessments.get((cpu.id, gpu.id)),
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
                    (f"В предложении указано {memory_info['speed_mt_s']} MT/s. Фактическая частота и XMP/EXPO зависят от CPU и платы."
                     if memory_info.get('speed_mt_s') else 'Скорость RAM и поддержка профиля памяти не подтверждены.') + memory_slots_note,
                    f'Минимальная мощность БП по консервативному правилу подбора этой пары: {psu_requirement(cpu, gpu)} Вт. Разъёмы и требования конкретной версии GPU проверьте отдельно.',
                    (f'Паспортная максимальная турбомощность Intel CPU — {cpu_turbo_power(cpu)} Вт. '
                     'Проверьте лимиты питания платы, VRM и охлаждение под длительной нагрузкой.'
                     if cpu_turbo_power(cpu) else
                     'Кулер выбран с учётом класса тепловой нагрузки CPU. Проверьте высоту и крепления.'),
                    *(['Достаточность VRM для длительной работы этого CPU не подтверждена. '
                       'До покупки уточните версию BIOS, лимиты мощности и нагрев платы под нагрузкой.']
                      if resources.get((cpu.id, gpu.id), {}).get('vrm_unverified') else []),
                    'Длина GPU, высота кулера и все физические зазоры автоматически подтверждены только при наличии характеристик предложений; перед покупкой сверьте размеры.',
                    ('FPS — оценочный диапазон по модели; стоимость доставки включается только при наличии явных данных; персональные скидки не учтены.'
                     if gaming_metrics else 'FPS и скорость приложений не оценивались.') ]}
    alternatives = [render(option, key, title, summary) for key, title, summary, option in variants]
    if integrated and payload.workload == 'cpu_work':
        alternatives.extend(integrated.get('alternatives') or [integrated])
    result = alternatives[0]
    return {**result, 'alternatives': alternatives}
