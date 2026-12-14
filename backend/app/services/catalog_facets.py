"""Search facets derived from declared attributes and unambiguous product titles."""
import json
import re
from collections import Counter

from sqlalchemy import select

from app.db.models import Hardware

FACETS = {
    'CPU': ('socket', 'cores', 'manufacturer', 'packaging'),
    'motherboard': ('socket', 'chipset', 'ram_type', 'form_factor', 'wifi_standard', 'manufacturer'),
    'memory': ('ram_type', 'capacity_gb', 'speed_mt_s', 'modules', 'form_factor', 'manufacturer'),
    'GPU': ('vram_gb', 'gpu_vendor', 'gpu_memory_type', 'manufacturer'),
    'storage': ('interface', 'capacity_gb', 'form_factor', 'pcie_generation', 'manufacturer'),
    'psu': ('watts', 'efficiency', 'form_factor', 'manufacturer'),
    'case': ('form_factor', 'case_type', 'manufacturer'),
    'cooler': ('cooling', 'socket', 'radiator_mm', 'fan_mm', 'manufacturer'),
}
FACET_KEYS = frozenset({'condition', 'availability', *(key for keys in FACETS.values() for key in keys)})
CHIPSETS = {
    'AM3+': '970 990FX', 'AM4': 'A320 A520 B350 B450 B550 X370 X470 X570',
    'AM5': 'A620 A620A B650 B650E B840 B850 X670 X670E X870 X870E',
    'LGA1150': 'H81 B85 H87 H97 Z87 Z97',
    'LGA1151': 'H110 H170 H270 H310 H370 B150 B250 B360 B365 Z170 Z270 Z370 Z390',
    'LGA1200': 'H410 H470 H510 H570 B460 B560 Z490 Z590',
    'LGA1700': 'H610 H670 H770 B660 B760 Q670 Z690 Z790',
    'LGA1851': 'H810 B860 Q870 W880 Z890',
}
CHIPSET_SOCKETS = {chip: socket for socket, chips in CHIPSETS.items() for chip in chips.split()}
CHIPSET_PATTERN = r'\b(' + '|'.join(sorted(CHIPSET_SOCKETS, key=len, reverse=True)) + r')(?:M|I)?\b'
SOCKET_PATTERN = r'(?<!\w)(LGA\s*\d{4}(?:-V[23])?|AM[2345]\+?|FM[12]\+?|STR[45]|TR4)(?!\w)'
BRANDS = {
    'CPU': 'AMD|Intel',
    'GPU': 'ASUS|ASRock|Gigabyte|MSI|Palit|PNY|Zotac|Sapphire|PowerColor|XFX|Gainward|Inno3D|AFOX|Colorful|KFA2|Biostar|Maxsun|Intel',
    'motherboard': 'ASUS|ASRock|Gigabyte|MSI|Sapphire|AFOX|Biostar|Maxsun|Colorful|Supermicro|CBR',
    'memory': 'Kingston|Patriot|Corsair|Crucial|ADATA|G.Skill|TeamGroup|Netac|Samsung|KingBank|Silicon Power',
    'storage': 'Kingston|Samsung|Western Digital|WD|Crucial|ADATA|Netac|Lexar|Seagate|Kioxia|Patriot|Silicon Power|KingSpec',
    'psu': 'DeepCool|MSI|Corsair|Seasonic|Chieftec|FSP|Thermaltake|Cougar|be quiet!|Cooler Master|Zalman',
    'case': 'DeepCool|Zalman|Fractal Design|Lian Li|Montech|Cougar|ExeGate|Ginzzu|Thermaltake|Cooler Master',
    'cooler': 'DeepCool|ID-Cooling|Thermalright|Arctic|Noctua|be quiet!|Zalman|Cooler Master',
}


def unique_matches(pattern, text):
    return tuple(dict.fromkeys(value.upper() for value in re.findall(pattern, text, re.I)))


def form_factor(value):
    normalized = re.sub(r'[- .]', '', str(value).upper())
    return {'MICROATX': 'Micro-ATX', 'MATX': 'Micro-ATX', 'MINIITX': 'Mini-ITX',
            'ATX': 'ATX', 'EATX': 'E-ATX', 'SFX': 'SFX', 'SFXL': 'SFX-L',
            'DIMM': 'DIMM', 'SODIMM': 'SO-DIMM', 'M2': 'M.2', 'U2': 'U.2',
            '2,5"': '2.5″', '25"': '2.5″'}.get(normalized)


def catalog_specs(row, hardware=None):
    data = json.loads(row.attributes)
    title = row.name.upper()
    category = row.category
    catalog = data.get('catalog_product') or {}
    values = {'condition': (row.condition,)}
    if (data.get('catalog_import') or {}).get('availability') == 'in_stock':
        values['availability'] = ('in_stock',)

    def put(key, *items):
        items = tuple(dict.fromkeys(str(item) for item in items if item))
        if items:
            values[key] = items

    brand = catalog.get('brand') or data.get('manufacturer') or data.get('brand')
    if not brand and category in BRANDS:
        found = re.search(r'(?<!\w)(?:' + BRANDS[category].replace('.', r'\.') + r')(?!\w)', row.name, re.I)
        brand = found.group() if found else None
    put('manufacturer', str(brand).strip().upper() if brand else None)
    if category in ('CPU', 'motherboard', 'cooler'):
        explicit = data.get('sockets') or [data.get('socket') or getattr(hardware, 'socket', None)]
        sockets = unique_matches(SOCKET_PATTERN, ' '.join(str(value) for value in explicit if value) or title)
        if category == 'motherboard':
            chips = unique_matches(CHIPSET_PATTERN, str(data.get('chipset') or title))
            put('chipset', *(chips or ([str(data['chipset']).upper()] if data.get('chipset') else [])))
            if not sockets and len(chips) == 1:
                sockets = (CHIPSET_SOCKETS[chips[0]],)
            put('wifi_standard', *unique_matches(r'\b(WI[- ]?FI\s*[567]E?)\b', title))
        put('socket', *(value.replace(' ', '') for value in sockets))
    if category in ('motherboard', 'memory'):
        ram = unique_matches(r'\b(DDR[345])(?=\b|[- ]?\d)', str(data.get('ram_type') or title))
        if not ram and category == 'motherboard':
            ram = tuple('DDR' + value for value in unique_matches(r'\bD([45])\b', title))
        put('ram_type', *ram)
    if category in ('case', 'motherboard', 'psu', 'memory', 'storage'):
        formats = data.get('board_formats') if category == 'case' else None
        if not formats:
            declared = data.get('form_factor')
            parts = unique_matches(r'(?<!\w)(MICRO[- ]?ATX|M[- ]?ATX|MINI[- ]?ITX|E[- ]?ATX|ATX|SFX[- ]?L|SFX|SO[- ]?DIMM|DIMM|M\.2|U\.2)(?!\w)', title)
            formats = [declared] if declared else parts
        put('form_factor', *(form_factor(value) for value in formats))
    if category in ('memory', 'GPU', 'storage'):
        size_key = 'vram_gb' if category == 'GPU' else 'capacity_gb'
        capacity = data.get(size_key) or (data.get('vram') if category == 'GPU' else None)
        sizes = unique_matches(r'\b(\d{1,5})\s*(?:GB|ГБ)\b', title)
        kit = re.search(r'\b(\d{1,2})\s*[XХ×]\s*(\d{1,3})(?=\s*(?:GB|ГБ)\b|\s*K[IІ]T|\s*\))', title) if category == 'memory' else None
        if kit:
            total = int(kit[1]) * int(kit[2])
            capacity = total if not capacity or str(capacity) == str(total) else None
            put('modules', kit[1] if capacity else None)
        elif category == 'memory':
            put('modules', data.get('modules'))
        if not kit:
            capacity = capacity or (sizes[0] if len(sizes) == 1 else None)
            if not capacity and category == 'storage':
                tb = unique_matches(r'\b(\d{1,2})\s*(?:TB|ТБ)\b', title)
                if len(tb) == 1:
                    capacity = int(tb[0]) * 1000
        put(size_key, capacity)
    if category == 'CPU':
        put('packaging', *(unique_matches(r'\b(BOX|OEM)\b', title) or (('OEM',) if ' TRAY' in title else ())))
        cores = unique_matches(r'\b(\d{1,2})\s*(?:CORES|ЯДЕР|ЯДРА|C\s*/\s*\d+T)\b', title)
        put('cores', getattr(hardware, 'cores', None) or (cores[0] if len(cores) == 1 else None))
    if category == 'memory':
        speed = unique_matches(r'\b(\d{4,5})\s*(?:MHZ|МГЦ|MT/S|МТ/С)\b', title)
        put('speed_mt_s', speed[0] if len(speed) == 1 else None)
    if category == 'GPU':
        put('gpu_memory_type', *unique_matches(r'\b(GDDR[3-7]X?|HBM[23]E?)\b', title))
        vendor = data.get('gpu_vendor')
        put('gpu_vendor', str(vendor).upper() if vendor else 'NVIDIA' if re.search(r'\b(?:NVIDIA|GEFORCE|RTX|GTX)\b', title) else
            'AMD' if re.search(r'\b(?:AMD|RADEON|RX)\b', title) else 'INTEL' if re.search(r'\b(?:INTEL|ARC)\b', title) else None)
    if category == 'storage':
        put('interface', *unique_matches(r'\b(NVME|SATA|SAS|U\.2)\b', str(data.get('interface') or title)))
        put('pcie_generation', *unique_matches(r'\bPCI[- ]?E\s*([3-5])(?:\.0)?\b', title))
    if category == 'psu':
        watts = unique_matches(r'\b(\d{3,4})\s*(?:W|ВТ)\b', title)
        put('watts', data.get('watts') or (watts[0] if len(watts) == 1 else None))
        put('efficiency', *unique_matches(r'\b80\s*(?:PLUS|\+)\s*(STANDARD|WHITE|BRONZE|SILVER|GOLD|PLATINUM|TITANIUM)\b', title))
    if category == 'case':
        sizes = unique_matches(r'\b(MINI|MIDI|MID|FULL|MICRO)[ -]?TOWER\b', title)
        put('case_type', *('MID Tower' if size == 'MIDI' else f'{size} Tower' for size in sizes))
    if category == 'cooler':
        cooling = str(data.get('cooling') or title).upper()
        put('cooling', 'Жидкостное' if re.search(r'\b(?:AIO|LIQUID|СЖО|ЖИДКОСТНОЕ)\b', cooling) else
            'Воздушное' if re.search(r'\b(?:AIR|ВОЗДУШНОЕ)\b', cooling) else None)
        put('radiator_mm', *unique_matches(r'\b(120|140|240|280|360|420)\s*(?:MM|ММ)\b', cooling)
            if values.get('cooling') == ('Жидкостное',) else ())
        put('fan_mm', *unique_matches(r'\b(?:FAN|ВЕНТИЛЯТОР)\s*(80|92|120|140)\s*(?:MM|ММ)\b', title))
    return values


def catalog_entries(db, rows):
    ids = {row.hardware_id for row in rows if row.category == 'CPU' and row.hardware_id}
    hardware = {}
    if ids:
        hardware = {ident: (socket, cores) for ident, socket, cores in
                    db.execute(select(Hardware.id, Hardware.socket, Hardware.cores).where(Hardware.id.in_(ids)))}
    from types import SimpleNamespace
    return [(row, catalog_specs(row, SimpleNamespace(socket=socket, cores=cores)))
            for row in rows for socket, cores in [hardware.get(row.hardware_id, (None, None))]]


def filter_catalog_entries(entries, filters, min_price):
    counts = {key: Counter() for key in FACET_KEYS}
    filtered = []
    for row, specs in entries:
        if min_price and json.loads(row.attributes).get('_costed_goods_price', row.price_rub) < min_price:
            continue
        mismatches = [key for key, choices in filters.items()
                      if choices and not set(choices).intersection(specs.get(key, ()))]
        if not mismatches:
            filtered.append(row)
        if len(mismatches) <= 1:
            keys = mismatches or specs.keys()
            for key in keys:
                counts[key].update(specs.get(key, ()))
    return filtered, {key: dict(count.most_common()) for key, count in sorted(counts.items()) if count}
