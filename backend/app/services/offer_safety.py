"""Conservative ad screening; thresholds are sanity rules, not market valuations."""
import re
from bisect import bisect_left
from collections import defaultdict
from functools import lru_cache
from statistics import median
from app.services.selection_cache import read_offer_attributes
from app.services.search_budget import checkpoint


UNSUITABLE = re.compile(
    r"\b(?:обмен|обменяю|меняю|куплю|выкуп|скупка|ищу|trade|wanted)\b|"
    r"неисправ|нерабоч|на запчасти|под ремонт|не включается|артефакт|"
    r"под восстанов|требует восстанов|требует ремонт|на восстанов|на разбор|\bдонор\b|"
    r"из\s+ремонта|после\s+ремонта|восстановленн|\brefurbished\b|"
    r"не проверен|непроверен|без проверки|не тестирован|не тестировал|прогрев|нет изображения|"
    r"цена (?:условная|договорная|за креплен)|только коробка|коробка без", re.I)
HIGH_PRICE_RATIO = 3


@lru_cache(maxsize=8192)
def unsuitable_text(name, description):
    title = re.sub(r'без обмена|обмен не (?:интересует|нужен)|обмена нет', '', name + ' ' + description, flags=re.I)
    return bool(UNSUITABLE.search(title))


def peer_median(prices, excluded_price, minimum):
    """Median of a sorted price group after excluding one occurrence."""
    count = len(prices) - (excluded_price is not None)
    if count < minimum:
        return None
    excluded = bisect_left(prices, excluded_price) if excluded_price is not None else len(prices)
    lower = (count - 1) // 2
    upper = count // 2
    first = prices[lower + (lower >= excluded)]
    last = prices[upper + (upper >= excluded)]
    return first if lower == upper else (first + last) / 2


@lru_cache(maxsize=32768)
def price_variant(name, category):
    title = name.casefold()
    version = re.search(r'\b(?:rev(?:ision)?|рев(?:изия)?)\.?\s*([0-9]+(?:\.[0-9]+)*)\b', title)
    packaging = ('oem' if re.search(r'\b(?:oem|tray)\b', title) else
                 'box' if re.search(r'\b(?:box|boxed)\b', title) else '') if category == 'CPU' else ''
    vram = re.search(r'\b(\d+)\s*(?:gb|гб)\b', title) if category == 'GPU' else None
    return '|'.join((packaging, str(int(vram[1])) if vram else '', version[1] if version else ''))


def safe_offers(rows, hardware, *, check_anomalies=True):
    """Recheck persisted offers too. References ignore the selected store filter.

    A price below 20% of >=2 same-model new offers, or below 35% of
    >=3 same-model used offers, needs manual review and is not used automatically.
    Cheap old cards remain valid; the minimal performance-tier floor is deliberately
    low and never substitutes for an actual fetched price.
    """
    candidates = []
    from app.services.offers import component_listing, offer_model_signatures, consistent_hardware_title, title_category
    from app.services.gaming_selection import is_case_offer

    for index, row in enumerate(rows):
        if index % 256 == 0:
            checkpoint()
        name, kind = row.name, row.category
        category = title_category(name)
        if category and category != kind:
            continue
        if kind == 'case' and not is_case_offer(row):
            continue
        if getattr(row, 'source', None) not in ('avito','upgradelab') and getattr(row, 'condition', None) == 'new' and re.search(
                r'\bб\s*/\s*у\b|бывш\w*\s+в\s+употреб|\brefurbished\b', name, re.I):
            continue  # A discounted used retail item must not masquerade as new.
        description = read_offer_attributes(getattr(row, 'attributes', '{}')).get('description', '')
        if unsuitable_text(name, str(description)):
            continue
        model = hardware.get(row.hardware_id)
        if kind in ('CPU', 'GPU'):
            if (not component_listing(name) or len(offer_model_signatures(row)) > 1
                    or model and not consistent_hardware_title(name, model, kind)):
                continue
        if kind == 'GPU':
            score = model.raw_score if model else 0
            floor = 5000 if score >= 20000 else 2500 if score >= 10000 else 1
            placeholder = row.price_rub <= 2000 and (row.price_rub in (1, 10, 100, 123, 1234)
                          or len(set(str(row.price_rub))) == 1)
            if placeholder or row.price_rub < floor:
                continue
        candidates.append(row)
    if not check_anomalies:
        return candidates
    groups = defaultdict(list)
    for row in candidates:
        if row.hardware_id:
            groups[row.hardware_id, price_variant(row.name, row.category)].append(row)
    price_groups = {}
    for hardware_id, peers in groups.items():
        if len({row.id for row in peers}) != len(peers):
            # Preserve exclusion by ID for callers providing repeated rows.
            continue
        price_groups[hardware_id] = (
            sorted(row.price_rub for row in peers if row.condition == 'new' and row.source != 'avito'),
            sorted(row.price_rub for row in peers if row.condition == 'used'),
        )
    result = []
    for row in candidates:
        if row.category not in ('CPU', 'GPU') or not row.hardware_id:
            result.append(row)
            continue
        key = row.hardware_id, price_variant(row.name, row.category)
        if key in price_groups:
            retail, used = price_groups[key]
            retail_mid = peer_median(retail, row.price_rub if row.condition == 'new' and row.source != 'avito' else None, 2)
            used_mid = peer_median(used, row.price_rub if row.condition == 'used' else None, 3)
        else:
            peers = groups[key]
            retail = [p.price_rub for p in peers if p.condition == 'new' and p.source != 'avito' and p.id != row.id]
            used = [p.price_rub for p in peers if p.condition == 'used' and p.id != row.id]
            retail_mid = median(retail) if len(retail) >= 2 else None
            used_mid = median(used) if len(used) >= 3 else None
        if ((retail_mid is not None and row.price_rub < retail_mid * .2)
                or (used_mid is not None and row.price_rub < used_mid * .35)
                or (retail_mid is not None and row.price_rub > retail_mid * HIGH_PRICE_RATIO)
                or (row.condition == 'used' and used_mid is not None and row.price_rub > used_mid * HIGH_PRICE_RATIO)):
            continue
        result.append(row)
    return result
