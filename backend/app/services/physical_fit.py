"""Conservative physical constraints; missing dimensions are not compatibility."""
import json
import re
from functools import lru_cache

from app.services.selection_cache import memoized_check
from app.services.gpu_specs import card_specs
from app.services.manufacturer_specs import exact_model, offer_model, provenance, referenced_fact
from app.services.platform_quality import board_profile, case_profile, model_name

CASE_HEIGHT = 'max_cooler_height_mm'
COOLER_HEIGHT = 'height_mm'
HEIGHT_FIELDS = frozenset({CASE_HEIGHT, COOLER_HEIGHT})

# Exact revisions from manufacturer specifications. Unknown suffixes stay unknown.
_CASE_LIMITS = {
    'exegate mi-302u': 70,  # https://exe-gate.ru/korpus-exegate-desktop-mi-302u
    'exegate aa-443': 150,  # i-teh.com/catalog/sistemnyy_blok/exegate_aa_443_ex298131rus_korpus/
    'ginzzu b410': 145,         # b2b.tfk.ru/products/parts-for-pc/cases/ginzzu-b410.html
    'exegate baa-403': 140,         # exegate.com/catalogue/case/baa3/ex298159.html
    'exegate baa-408': 140,         # exegate.com/catalogue/case/baa4/ex298151.html
    'exegate mevo-9302': 135,       # exegate.com/catalogue/case/mevo/ex287882.html
    'deepcool cc560': 163,         # deepcool.com/download/pdf/CC560.pdf
    'deepcool cc560 v2': 165,      # deepcool.com/download/pdf/CC560_V2.pdf
    'deepcool cc560 mesh v2': 165, # deepcool.com/products/Cases/2024/19088.shtml
    'deepcool cc560 argb v3': 165, # global.deepcool.com/products/Cases/CC560-ARGB-V3-Mid-Tower-ATX-Case/2026/23325.shtml
    'deepcool ch370': 165,         # global.deepcool.com/products/Cases/CH370-Micro-ATX-Case/2022/15949.shtml
    'deepcool ch510': 175,         # deepcool.com/download/pdf/CH510.pdf
    'montech x3 mesh': 160,        # montechpc.com/x3-mesh
    'montech air 903 base': 180,   # montechpc.com/air-903-base
}
_COMPACT_CASE_LIMITS = {  # exegate.com/catalogue/case/baa4/ (cooler, graphics card)
    'accord acc-1605b': (140, 240),  # https://www.regard.ru/product/778957/korpus-accord-acc-1605b-black/description
    'exegate baa-308m': (140, 240),  # exegate.com/catalogue/case/baa3/ex299069.html
    'exegate baa-403': (140, 250),
    'exegate baa-403u': (140, 250),
    'exegate baa-403u2': (140, 250),
    'exegate baa-408': (140, 250),
    'exegate baa-408u': (140, 250),
    'exegate baa-503': (145, 255),
    'exegate baa-503u2': (145, 255),
}
_COOLER_HEIGHTS = {
    'id-cooling se-214-xt': 150,       # idcooling.com/product/detail?id=271
    'id-cooling se-214-xt basic': 150, # idcooling.com/product/detail?id=390
    'id-cooling se-214-xt argb': 150,  # idcooling.com/product/detail?id=276
    'id-cooling se-214-xt rs': 152,   # idcooling.com/product/detail?id=591
    'id-cooling se-214-xt df': 150,   # idcooling.com/product/detail?id=514
    'id-cooling se-214-xt black': 151,  # idcooling.com/product/detail?id=482
    'id-cooling se-214-xt v2 argb': 152,  # idcooling.com/product/detail?id=559
    'id-cooling se-214-xt v2': 152,  # regard.ru/product/754820
    'deepcool ag300': 129,           # deepcool.com/products/Cooling/cpuaircoolers/AG300-Single-Tower-CPU-Cooler-1700-AM5/2022/16202.shtml
    'deepcool ag400': 150,           # deepcool.com/products/Cooling/cpuaircoolers/GAMMAXX-AG400-Single-Tower-CPU-Cooler/2022/15898.shtml
    'deepcool ag400 plus': 150,      # global.deepcool.com/products/Cooling/cpuaircoolers/AG400-PLUS-Dual-Fan-CPU-Cooler/2022/16123.shtml
    'deepcool ag400 g2': 152,        # deepcool.com/products/Cooling/cpuaircoolers/AG400-G2-Superior-Performance-4-Heatpipe-Single-Tower-CPU-Cooler/2025/22515.shtml
    'deepcool ag400 digital': 152.7, # global.deepcool.com/products/Cooling/cpuaircoolers/AG400-DIGITAL-Temperature-Display-Cooler-1700-AM5/2023/17686.shtml
    'deepcool ag400 bk argb v2': 154, # deepcool.com/products/Cooling/cpuaircoolers/2025/20061.shtml
    'deepcool ak400': 155,           # deepcool.com/products/Cooling/cpuaircoolers/AK400-Performance-CPU-Cooler-1700-AM5/2021/15222.shtml
    'arctic freezer 36': 159,        # arctic.de/en/Freezer-36
    'arctic freezer 36 black': 159,  # arctic.de/en/Freezer-36-Black/ACFRE00123A
    'thermalright assassin x 120 refined se': 148,  # thermalright.com/product/assassin-x-120-refined-se/
    'thermalright phantom spirit 120 se': 154,  # thermalright.com/product/phantom-spirit-120-se/
    'thermalright phantom spirit 120 se argb': 154,  # thermalright.com/product/phantom-spirit-120-se-argb/
    'thermalright assassin x 120 refined se v2': 148,  # regard.ru/product/652998 and dns-shop.ge/product/5615426
    'thermalright assassin x 120 refined se 1700': 148,  # thermalright.com/product/assassin-x-120-refined-se-lga1700-1851/
    'thermalright assassin x 120 refined se argb': 148,  # thermalright.com/product/assassin-x-120-refined-se-argb/
    'thermalright assassin x 120 refined se white': 148,  # thermalright.com/product/assassin-x-120-refined-se-white/
    'thermalright assassin x 120 refined se plus': 148,  # thermalright.com/product/assassin-x-120-refined-se-plus/
    'arctic freezer 36 a-rgb white': 159,  # arctic.de/en/Freezer-36-A-RGB-White/ACFRE00125A
    'arctic freezer 36 co': 159,     # support.arctic.de/freezer-36-co
}
_GPU_LENGTHS_BY_SKU = {
    'ne75080s19t2-gb2031y': 331.9,  # palit.com/palit/vgapro.php?id=5655&tab=sp
    'dual-rtx5060ti-o16g': 229,  # asus.com/motherboards-components/graphics-cards/dual/dual-rtx5060ti-o16g/techspec/
    'vn3606tm82': 242,  # biostar.com.tw/app/en/vga/introduction.php?S_ID=314
    'vga-stx3070ti-8g-rtl': 292,  # regard.ru/product/783909
}
_GPU_LENGTHS_BY_MODEL = {
    'rtx 5070 12g shadow 2x oc': 231,  # msi.com/Graphics-Card/GeForce-RTX-5070-12G-SHADOW-2X-OC/Specification
    'rx9060xt 16g-a': 220,  # powercolor.com/product-detail248.htm (with bracket)
}
_PART_NUMBERS = {
    CASE_HEIGHT: {
        'ex298131rus': 'exegate aa-443',
        'ex298790rus': 'exegate mi-302u',
        'ex298159': 'exegate baa-403', '4895205180574': 'exegate baa-403',
        'ex287882': 'exegate mevo-9302', 'ex287882rus': 'exegate mevo-9302',
        'r-cc560-bkgaa4-g-2': 'deepcool cc560 v2',
    },
    COOLER_HEIGHT: {
        '6931393304861': 'id-cooling se-214-xt basic',
        'r-ag300-bknnmn-g': 'deepcool ag300', 'r-ag400-bknnmn-g-1': 'deepcool ag400',
        'r-ak400-bknnmn-g-1': 'deepcool ak400',
        'acfre00121a': 'arctic freezer 36', 'acfre00122a': 'arctic freezer 36 co',
        'acfre00123a': 'arctic freezer 36 black',
        'acfre00125a': 'arctic freezer 36 a-rgb white',
    },
}
_DIMENSION_LABELS = {
    CASE_HEIGHT: r'(?:макс(?:имальная)?\.?\s+высота\s+(?:кулера|вентилятора)\s*(?:цп|процессора)?|cpu cooler height limit|max(?:imum)?\.?\s+cpu cooler height)',
    COOLER_HEIGHT: r'(?:высота\s+(?:кулера|системы охлаждения)|(?:cpu\s+)?cooler height)',
}
_NUMBER = r'[0-9]{1,3}(?:[.,][0-9]{1,3})?'
_HEIGHT_IN_TEXT = {
    field: re.compile(rf'(?:^|[.;\n(])\s*{label}\s*[:=–-]?\s*({_NUMBER})\s*(?:мм|mm)\b', re.I)
    for field, label in _DIMENSION_LABELS.items()
}


@lru_cache(maxsize=4096)
def _parsed_attrs(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _attrs(row):
    raw = getattr(row, 'attributes', None)
    return _parsed_attrs(raw) if isinstance(raw, (str, bytes)) else {}


@memoized_check
def manufacturer_fit_spec(row, category):
    data = _attrs(row)
    imported, product = data.get('catalog_import'), data.get('catalog_product')
    name = getattr(row, 'name', '') or ''
    if isinstance(imported, dict) and imported.get('external_product_id'):
        if getattr(row, 'origin', None) == 'catalog_import':
            fact = referenced_fact(imported.get('manufacturer_reference'), category)
            if fact:
                return fact
        product = product if isinstance(product, dict) else {}
        fact = offer_model(category, getattr(row, 'source', None), imported['external_product_id'],
                           data.get('raw_title') or name, product.get('brand'), product.get('vendor_code'))
        if fact:
            return fact
        # A supplied source identity must agree with the staging record before
        # using assortment-specific aliases or observations.
    return exact_model(category, name)


def _length_mm(value):
    match = re.fullmatch(rf'({_NUMBER})\s*(?:мм|mm)?', str(value).strip(), re.I)
    if match:
        length = float(match[1].replace(',', '.'))
        return length if length > 0 else None


@memoized_check
def case_gpu_limit(case):
    fact = manufacturer_fit_spec(case, 'case')
    limits = (documented_case_gpu_limit(getattr(case, 'name', '') or ''),
              (fact or {}).get('values', {}).get('max_gpu_length_mm'),
              _length_mm(_attrs(case).get('max_gpu_length_mm')))
    return min((v for v in limits if type(v) in (float, int) and v > 0), default=None)


def parse_height_mm(value):
    """Normalize millimetres from a field already identified as a height."""
    match = re.fullmatch(rf'({_NUMBER})\s*(?:мм|mm)?', str(value).strip(), re.I)
    if match is None:
        return None
    height = float(match[1].replace(',', '.'))
    return height if 0 < height <= 400 else None


def _manufacturer_height(name, field):
    name = ' '.join(name.casefold().split())
    if field == CASE_HEIGHT:
        models = _CASE_LIMITS
        spec = case_profile(name)
        if spec:
            return spec['cooler_height_mm']
        name = re.sub(r'^(?:(?:компьютерный|игровой)\s+)?корпус\s+', '', name)
        name = re.sub(r'\s+(?:black|white|черный|чёрный|белый)$', '', name)
        if name in _COMPACT_CASE_LIMITS:
            return _COMPACT_CASE_LIMITS[name][0]
    else:
        models = _COOLER_HEIGHTS
        name = re.sub(r'^кулер(?:\s+для\s+процессора)?\s+', '', name)
    if name in models:
        return models[name]
    aliases = _PART_NUMBERS[field]
    heights = [models[aliases[token]] for token in re.findall(r'[\w]+(?:-[\w]+)*', name) if token in aliases]
    if heights:
        return min(heights) if field == CASE_HEIGHT else max(heights)
    return None


@memoized_check
def mounting_height(row, field):
    data = _attrs(row)
    fact = manufacturer_fit_spec(row, 'case' if field == CASE_HEIGHT else 'cooler')
    if field == COOLER_HEIGHT and 'liquid' in (data.get('cooling_type'), data.get('cooling')):
        return None  # Radiator support is a separate physical constraint.
    manufacturer_value = (fact['values'].get('max_cpu_cooler_height_mm' if field == CASE_HEIGHT else field)
                          if fact else None)
    if manufacturer_value is not None:
        declared = parse_height_mm(data.get(field))
        if declared is None:
            return manufacturer_value
        # Preserve a more restrictive explicit dimension from an existing
        # observation, including changes to the assembled fan position.
        return min(manufacturer_value, declared) if field == CASE_HEIGHT else max(manufacturer_value, declared)
    name = getattr(row, 'name', '') or ''
    product = data.get('catalog_product')
    product = product if isinstance(product, dict) else {}
    model = ' '.join(str(product.get(key) or '') for key in ('brand', 'model')).strip()
    observed = [parse_height_mm(data.get(field)), _manufacturer_height(model, field),
                _manufacturer_height(name, field),
                _manufacturer_height(str(product.get('vendor_code') or ''), field)]
    for value in (name, data.get('raw_title'), data.get('description')):
        if isinstance(value, str):
            observed.extend(parse_height_mm(match) for match in _HEIGHT_IN_TEXT[field].findall(value[:2000]))
    heights = [value for value in observed if value is not None]
    if not heights:
        return None
    return min(heights) if field == CASE_HEIGHT else max(heights)


def cooler_case_clearance(case, cooler):
    """Return clearance in mm, or None if either dimension is unknown."""
    maximum = mounting_height(case, CASE_HEIGHT)
    height = mounting_height(cooler, COOLER_HEIGHT)
    return None if maximum is None or height is None else maximum - height


@lru_cache(maxsize=1024)
def documented_case_gpu_limit(name):
    if re.search(r'\bEX298790RUS\b', name, re.I):
        return 250
    if re.search(r'\bEX298131RUS\b', name, re.I):
        return 300
    fact = exact_model('case', name)
    if fact and 'max_gpu_length_mm' in fact['values']:
        return fact['values']['max_gpu_length_mm']
    profile = case_profile(name)
    if profile:
        return profile['gpu_length_mm']
    model = re.sub(r' black$', '', model_name(name, 'корпус '))
    if model in _COMPACT_CASE_LIMITS:
        return _COMPACT_CASE_LIMITS[model][1]
    return None


@lru_cache(maxsize=1024)
def documented_gpu_length(name):
    card = card_specs(name)
    if card:
        return card['length_mm']
    fact = exact_model('gpu', name)
    if fact and 'length_mm' in fact['values']:
        return fact['values']['length_mm']
    title = name.casefold()
    lengths = [_GPU_LENGTHS_BY_SKU[token] for token in re.findall(r'[\w]+(?:-[\w]+)*', title)
               if token in _GPU_LENGTHS_BY_SKU]
    lengths.extend(length for model, length in _GPU_LENGTHS_BY_MODEL.items()
                   if re.search(rf'(?<![\w-]){re.escape(model)}(?![\w/-])', title))
    return max(lengths, default=None)


def _form_factor(value):
    normalized = str(value).strip().upper()
    return {'MATX': 'MICRO-ATX', 'MICRO ATX': 'MICRO-ATX', 'ITX': 'MINI-ITX'}.get(normalized, normalized)


@lru_cache(maxsize=1024)
def documented_board_formats(case_name):
    if re.search(r'\bEX298790RUS\b', case_name, re.I):
        return ('Micro-ATX',)
    if re.search(r'\bEX298131RUS\b', case_name, re.I):
        return ('ATX', 'Micro-ATX', 'Mini-ITX')
    profile = case_profile(case_name)
    if profile:
        return profile['board_formats']
    if re.sub(r' black$', '', model_name(case_name, 'корпус ')) in _COMPACT_CASE_LIMITS:
        return ('Micro-ATX', 'Mini-ITX')
    return ()


@memoized_check
def physical_fit(board, gpu, case, supply, cooler, *, opposite_drive=None):
    parts=(board,gpu,case,supply,cooler)
    b,g,c,p=map(_attrs,parts[:4]);missing=[]
    case_name = getattr(case, 'name', '')
    board_name = getattr(board, 'name', '')
    board_spec = board_profile(board_name) or {}
    case_fact = manufacturer_fit_spec(case, 'case')
    gpu_fact = manufacturer_fit_spec(gpu, 'gpu')
    cooler_fact = manufacturer_fit_spec(cooler, 'cooler')
    supply_fact = manufacturer_fit_spec(supply, 'psu')
    board_fact = manufacturer_fit_spec(board, 'motherboard')
    case_specs = case_fact['values'] if case_fact else {}
    gpu_specs = gpu_fact['values'] if gpu_fact else {}
    board_specs = board_fact['values'] if board_fact else {}
    supply_specs = supply_fact['values'] if supply_fact else {}
    official_formats = case_specs.get('motherboard_formats') or documented_board_formats(case_name)
    declared_formats = c.get('board_formats') or ()
    board_formats = tuple(map(_form_factor, declared_formats or official_formats))
    board_format = board_specs.get('form_factor') or board_spec.get('form_factor') or b.get('form_factor')
    if official_formats and board_format and _form_factor(board_format) not in tuple(map(_form_factor, official_formats)):
        return {'status': 'incompatible', 'reason': 'case_board_format'}
    case_review = case_profile(case_name) or {}
    if re.search(r'\bEX298790RUS\b', case_name, re.I):
        case_specs = {'max_psu_length_mm': 230, 'psu_format': 'TFX', **case_specs}
        if gpu is not None and g.get('low_profile') is not True:
            missing.append('case_gpu_low_profile')
    # https://i-teh.com/catalog/sistemnyy_blok/exegate_aa_443_ex298131rus_korpus/
    if re.search(r'\bEX298131RUS\b', case_name, re.I):
        case_specs = {'max_psu_length_mm': 250, 'max_psu_length_with_opposite_drive_mm': 200,
                      'psu_format': 'ATX', **case_specs}
    psu_formats = ([case_specs['psu_format']] if 'psu_format' in case_specs
                   else c.get('psu_formats') or case_review.get('psu_formats'))
    if isinstance(psu_formats, str):
        psu_formats = [psu_formats]
    supply_name = getattr(supply, 'name', '') or ''
    supply_format = supply_specs.get('form_factor') or p.get('form_factor')
    # https://www.deepcool.com/products/PowerSupplyUnits/powersupplyunits/PN750M-ATX3.1-Modular-Power-Supply/2023/17877.shtml
    pn_model = supply_name.strip().casefold() in ('блок питания 750w gamerstorm (deepcool) pn750m',
                                                 'блок питания 850w gamerstorm (deepcool) pn850m')
    if not supply_format and (pn_model
                              or re.match(r'^Блок питания \d+ (?:Вт|W) ATX (?:MSI MAG A650BN|GamerStorm \(Deepcool\) PK750D),', supply_name, re.I)):
        supply_format = 'ATX'
    for supported,actual,reason in ((board_formats,board_format,'case_board_format'),
                                   (psu_formats,supply_format,'case_psu_format')):
        if supported and actual:
            if _form_factor(actual) not in tuple(map(_form_factor, supported)):
                return {'status': 'incompatible', 'reason': reason}
        else:missing.append(reason)

    def exceeds(reason, maximum, dimension, component):
        if type(maximum) not in (int, float) or type(dimension) not in (int, float):
            missing.append(reason)
        elif dimension > maximum:
            return {'status': 'incompatible', 'reason': reason,
                    'facts': {'limit_mm': maximum, 'actual_mm': dimension},
                    'provenance': [provenance(fact) for fact in (case_fact, component) if fact]}
        return None

    maximum = case_gpu_limit(case)
    lengths = (gpu_specs.get('length_mm'), documented_gpu_length(getattr(gpu, 'name', '') or ''),
               _length_mm(g.get('length_mm')))
    size = max((v for v in lengths if type(v) in (float, int) and v > 0), default=None)
    checks = [
        ('case_cooler_height', mounting_height(case, CASE_HEIGHT), mounting_height(cooler, COOLER_HEIGHT), cooler_fact),
    ]
    if gpu is not None:
        card = card_specs(getattr(gpu, 'name', ''))
        checks.extend((
            ('case_gpu_length', maximum, size, gpu_fact),
            ('case_gpu_height', case_specs.get('gpu_height_clearance_mm', c.get('gpu_height_clearance_mm')),
             gpu_specs.get('height_mm', g.get('height_mm', card.get('height_mm'))), gpu_fact),
            ('case_gpu_thickness', case_specs.get('gpu_thickness_clearance_mm', c.get('gpu_thickness_clearance_mm')),
             gpu_specs.get('thickness_mm', g.get('thickness_mm', card.get('thickness_mm'))), gpu_fact),
        ))
        slots = gpu_specs.get('slots', g.get('slots'))
        expansion = case_specs.get('expansion_slots', c.get('expansion_slots'))
        if type(slots) in (int, float) and type(expansion) in (int, float) and slots > expansion:
            return {'status': 'incompatible', 'reason': 'case_gpu_slots',
                    'facts': {'required_slots': slots, 'available_slots': expansion},
                    'provenance': [provenance(fact) for fact in (case_fact, gpu_fact) if fact]}
        if card.get('native_16pin') or '16' in str(gpu_specs.get('power_connectors', '')):
            missing.append('case_gpu_power_cable_clearance')
    psu_maximum = case_specs.get('max_psu_length_mm', c.get('max_psu_length_mm', case_review.get('psu_length_mm')))
    psu_size = supply_specs.get('length_mm', p.get('length_mm'))
    # Exact models only. Do not extend these dimensions to other revisions.
    # https://deepcool.com/products/Cases/CC560-Mid-Tower-ATX-PC-Case/2021/15216.shtml
    if psu_maximum is None and getattr(case, 'name', '').strip().casefold() == 'deepcool cc560':
        psu_maximum = 170
    # https://www.msi.com/Power-Supply/MAG-A650BN/Specification
    # https://deepcool.com/products/PowerSupplyUnits/powersupplyunits/PK750D-80-PLUS-Bronze-Power-Supply/2022/15609.shtml
    # https://www.deepcool.com/products/PowerSupplyUnits/powersupplyunits/PN850M-ATX3.1-Modular-Power-Supply/2023/17874.shtml
    if psu_size is None and (pn_model or supply_name.strip().casefold() in (
            'msi mag a650bn', 'msi mag a650bn 650w')
            or re.search(r'\((?:306-7ZP2B11-CE0|R-PK750D-FA0B-WGEU)\)', supply_name, re.I)):
        psu_size = 140
    if supply is not None:
        checks.append(('case_psu_length', psu_maximum, psu_size, supply_fact))
    for reason, limit, dimension, component in checks:
        if conflict := exceeds(reason, limit, dimension, component):
            return conflict
    for reason, limit, dimension, component in (
        ('case_gpu_opposite_drive', case_specs.get('max_gpu_length_with_opposite_drive_mm'),
         size, gpu_fact),
        ('case_psu_opposite_drive', case_specs.get('max_psu_length_with_opposite_drive_mm'), psu_size, supply_fact),
    ):
        if limit is None or opposite_drive is False:
            continue
        if opposite_drive is True:
            if conflict := exceeds(reason, limit, dimension, component):
                return conflict
        elif type(dimension) not in (int, float) or dimension > limit:
            missing.append(reason)
    dimensions = {}
    if size and maximum and 'case_gpu_opposite_drive' not in missing:
        if opposite_drive and case_specs.get('max_gpu_length_with_opposite_drive_mm'):
            maximum = min(maximum, case_specs['max_gpu_length_with_opposite_drive_mm'])
        dimensions = dict(gpu_length_mm=size, case_gpu_limit_mm=maximum, gpu_clearance_mm=round(maximum - size, 3))
    if missing:
        return {'status':'unknown','reason':'physical_dimensions_missing','missing':missing, **dimensions}
    seller=any(getattr(part,'source',None)=='upgradelab' for part in parts)
    return {'status':'unknown' if seller else 'compatible','reason':'seller_declared_dimensions' if seller else 'documented_dimensions', **dimensions}
