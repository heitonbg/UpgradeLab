"""Gaming build search and preference policy; prices still come from stores."""
import json
import re
from functools import lru_cache


CPU_SEARCHES = {
    "AM4": ["Ryzen 5 5600", "Ryzen 5 5600X", "Ryzen 7 5700X"],
    "AM5": ["Ryzen 5 7500F", "Ryzen 5 7600", "Ryzen 7 7700"],
    "LGA1700": ["Core i5-12400F", "Core i5-13400F", "Core i5-14400F"],
    "LGA1851": ["Core Ultra 5 225F", "Core Ultra 5 245K", "Core Ultra 7 265K"],
    "LGA1200": ["Core i5-10400F", "Core i5-11400F", "Core i7-10700F"],
    "LGA1151": ["Core i5-8400", "Core i5-9400F", "Core i7-9700"],
}


def cpu_preference(cpu):
    """Preference tier for a new gaming build, not an invented FPS benchmark."""
    ryzen = re.search(r"Ryzen\s+[3579]\s+(\d{4,5})([A-Z0-9]*)", getattr(cpu, "name", ""), re.I)
    if ryzen:
        number = int(ryzen[1])
        if number in (3200, 3400):
            return 0
        return 3 if number >= 5600 else 2 if number >= 5000 else 1 if number >= 3000 else 0
    intel = re.search(r"\bi([3579])[ -]*(\d{4,5})", getattr(cpu, "name", ""), re.I)
    if intel:
        number = int(intel[2])
        return 3 if number >= 12000 and intel[1] != "3" else 2 if number >= 10000 else 1 if number >= 8000 else 0
    ultra = re.search(r"\bCore\s+Ultra\s+[579]\s+(\d{3,4})", getattr(cpu, "name", ""), re.I)
    if ultra:
        return 3
    intel_core = re.search(r"\bIntel\s+Core\s+[3579]\s+(\d{3})", getattr(cpu, "name", ""), re.I)
    if intel_core:
        return 3 if int(intel_core[1]) >= 100 else 1
    return 1  # Unknown catalog models are not assigned a fabricated generation.


def gaming_options(options):
    # Prefer newer complete configurations if they fit the user's budget.
    # Older parts remain an explicit fallback when no newer configuration fits.
    preferred = [o for o in options if cpu_preference(o[0]) >= 2]
    if preferred and max(o[3] for o in preferred) < .9 * max(o[3] for o in options):
        return options
    if preferred:
        stronger = [o for o in preferred if cpu_preference(o[0]) >= 3]
        # Allow a stronger CPU when it does not require a large GPU downgrade.
        if stronger and max(o[3] for o in stronger) >= .9 * max(o[3] for o in preferred):
            return stronger
        return preferred
    newer = [o for o in options if cpu_preference(o[0]) >= 1]
    return newer or options


def case_features(offer):
    from app.services.platform_quality import case_profile

    attrs = json.loads(offer.attributes)
    title = offer.name.upper()
    score = 0
    if case_profile(offer.name) or re.search(r"CC560|CH370|CH510|MONTECH.*(?:X3|AIR|SKY)|ZALMAN\s+I[34]", title):
        score += 4
    if attrs.get('mesh_front') is True or re.search(r"MESH|AIRFLOW|СЕТЧАТ", title):
        score += 2
    if attrs.get('tempered_glass') is True or re.search(r"GLASS|СТЕКЛ|ПАНОРАМ", title):
        score += 2
    if re.search(r"ARGB|RGB|ПОДСВЕТ", title):
        score += 1
    return score


def is_case_offer(offer):
    """Reject case accessories accidentally returned for a case search."""
    return _is_case_title(offer.name)


@lru_cache(maxsize=8192)
def _is_case_title(name):
    title = name.upper()
    explicit_case = re.search(r"^\s*(?:(?:КОМПЬЮТЕРНЫЙ|ИГРОВОЙ)\s+)?КОРПУС\b", title)
    if re.search(r"КОРПУС\s+(?:ДЛЯ\s+)?(?:КОНТРОЛЛЕР|SSD|HDD|НАКОПИТЕЛ|ТЕЛЕФОН)", title):
        return False
    if not explicit_case and re.search(r"FAN\s*(?:HUB|CONTROLLER)|CONTROLLER|\bHUB\b|ВЕНТИЛЯТОР|КОНТРОЛЛЕР|КРЕПЛЕНИ|ПАНЕЛЬ|ФИЛЬТР|ЗАГЛУШК|КОРЗИНА|КРОНШТЕЙН|АКСЕССУАР", title, re.I):
        return False
    return bool(re.search(r"\bCASE\b|\bCHASSIS\b|КОРПУС|CC\s?\d{3}|CH\s?\d{3}|MONTECH\s+(?:X\d|AIR\s?\d|SKY)|ZALMAN\s+[A-Z]?\d{2,3}|POWERCOOL\s+SLIM\b", title, re.I))


def gaming_cases(offers, budget, style='gaming', flexible=False, *, whole_budget=False, observed=False):
    from app.services.physical_fit import CASE_HEIGHT, mounting_height
    from app.services.selection_cache import read_offer_attributes

    def eligible(offer):
        if not is_case_offer(offer) or offer.price_rub < 1500:
            return False
        if re.search(r'\b(?:exegate\s+(?:baa|mevo)[-\s]|aerocool\s+skribble\b)', offer.name, re.I):
            return False
        attrs = read_offer_attributes(offer.attributes)
        check = attrs.get('price_verification') or {}
        blocked = observed and re.search(r'HTTP (?:403|429)\b|Площадка ограничила доступ',
                                         str(check.get('message')), re.I)
        if ((attrs.get('catalog_import') or {}).get('availability') == 'out_of_stock'
                or check.get('status') == 'unavailable' and not blocked):
            return False
        height = mounting_height(offer, CASE_HEIGHT)
        return height is None or height >= 150

    offers = [offer for offer in offers if eligible(offer)]
    if style in ('any', 'budget'):
        return sorted(offers, key=lambda o: (o.condition != 'new', o.price_rub))
    limit = budget if whole_budget else max(3500, min(15000, round(budget * (.15 if flexible else .09))))
    candidates = [o for o in offers if o.condition == 'new' and 1500 <= o.price_rub <= limit
                  and not re.search(r"SLIM|\bSFF\b|LOW PROFILE|НА ЗАПЧАСТИ|ДЕФЕКТ|БЕЗ КРЫШ", o.name, re.I)]
    styled = [o for o in candidates if case_features(o) > 0]
    candidates = styled or candidates
    if style == 'minimal':
        return sorted(candidates, key=lambda o: (bool(re.search(r"ARGB|RGB|\bLED\b|ПОДСВЕТ|CC560|MONTECH.*X3", o.name, re.I)), -case_features(o), o.price_rub))
    return sorted(candidates, key=lambda o: (-case_features(o), o.price_rub))


def roomy_cases(offers):
    """Prefer a documented 300 mm or larger bay before ranking by price.

    This is a shortlist preference. The actual SKU still has to fit.
    An unmeasured-only catalogue cannot establish compatibility.
    """
    from app.services.physical_fit import case_gpu_limit
    measured = [(case, case_gpu_limit(case)) for case in offers]
    spacious = [case for case, limit in measured if limit is not None and limit >= 300]
    return spacious or [case for case, limit in measured if limit is not None] or offers


def distinct_cases(offers):
    result, seen = [], set()
    for offer in offers:
        title = offer.name.upper()
        model = re.search(r"CC560(?:\s+(?:MESH|ARGB))?(?:\s+V\d+)?|CH370|CH510|X3\s*(?:MESH|GLASS)|AIR\s*\d+\w*|SKY\s*TWO", title)
        key = re.sub(r"\W", "", model.group() if model else title)
        key += 'white' if re.search(r"WHITE|БЕЛЫЙ", title) else ''
        if key not in seen:
            result.append(offer)
            seen.add(key)
    return result


def has_integrated_graphics(cpu):
    """Identify known desktop SKUs with integrated graphics from their names."""
    name = cpu.name
    if re.search(r'\b(?:APU|Radeon Graphics)\b|\bRyzen\s+\d\s+\d{4}G(?:E|T)?\b', name, re.I):
        return True
    intel = re.search(r'\bCore\s+i[3579][ -]+(\d{4,5})([A-Z]*)\b', name, re.I)
    if intel:
        return 'F' not in intel[2].upper() and 'X' not in intel[2].upper()
    ryzen = re.search(r'\bRyzen\s+[3579]\s+(\d{4})([A-Z0-9]*)\b', name, re.I)
    return bool(cpu.socket == 'AM5' and ryzen and 'F' not in ryzen[2].upper())
