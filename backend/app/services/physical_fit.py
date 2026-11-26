"""Conservative physical constraints; missing dimensions are not compatibility."""
import json
import re

from app.services.selection_cache import memoized_check

CASE_HEIGHT = 'max_cooler_height_mm'
COOLER_HEIGHT = 'height_mm'
HEIGHT_FIELDS = frozenset({CASE_HEIGHT, COOLER_HEIGHT})

# Exact revisions from manufacturer specifications. Unknown suffixes stay unknown.
_CASE_LIMITS = {
    'exegate baa-403': 140,         # exegate.com/catalogue/case/baa3/ex298159.html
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
_COOLER_HEIGHTS = {
    'id-cooling se-214-xt': 150,       # idcooling.com/product/detail?id=271
    'id-cooling se-214-xt basic': 150, # idcooling.com/product/detail?id=390
    'id-cooling se-214-xt argb': 150,  # idcooling.com/product/detail?id=276
    'deepcool ag300': 129,           # deepcool.com/products/Cooling/cpuaircoolers/AG300-Single-Tower-CPU-Cooler-1700-AM5/2022/16202.shtml
    'deepcool ag400': 150,           # deepcool.com/products/Cooling/cpuaircoolers/GAMMAXX-AG400-Single-Tower-CPU-Cooler/2022/15898.shtml
    'deepcool ag400 plus': 150,      # global.deepcool.com/products/Cooling/cpuaircoolers/AG400-PLUS-Dual-Fan-CPU-Cooler/2022/16123.shtml
    'deepcool ag400 g2': 152,        # deepcool.com/products/Cooling/cpuaircoolers/AG400-G2-Superior-Performance-4-Heatpipe-Single-Tower-CPU-Cooler/2025/22515.shtml
    'deepcool ag400 digital': 152.7, # global.deepcool.com/products/Cooling/cpuaircoolers/AG400-DIGITAL-Temperature-Display-Cooler-1700-AM5/2023/17686.shtml
    'deepcool ag400 bk argb v2': 154, # deepcool.com/products/Cooling/cpuaircoolers/2025/20061.shtml
    'deepcool ak400': 155,           # deepcool.com/products/Cooling/cpuaircoolers/AK400-Performance-CPU-Cooler-1700-AM5/2021/15222.shtml
    'arctic freezer 36': 159,        # arctic.de/en/Freezer-36
    'arctic freezer 36 co': 159,     # support.arctic.de/freezer-36-co
}
_PART_NUMBERS = {
    CASE_HEIGHT: {
        'ex298159': 'exegate baa-403', '4895205180574': 'exegate baa-403',
        'ex287882': 'exegate mevo-9302', 'ex287882rus': 'exegate mevo-9302',
        'r-cc560-bkgaa4-g-2': 'deepcool cc560 v2',
    },
    COOLER_HEIGHT: {
        '6931393304861': 'id-cooling se-214-xt basic',
        'r-ag300-bknnmn-g': 'deepcool ag300', 'r-ag400-bknnmn-g-1': 'deepcool ag400',
        'r-ak400-bknnmn-g-1': 'deepcool ak400',
        'acfre00121a': 'arctic freezer 36', 'acfre00122a': 'arctic freezer 36 co',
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


def _attrs(row):
    try:
        value = json.loads(row.attributes)
    except (ValueError, TypeError, AttributeError):
        return {}
    return value if isinstance(value, dict) else {}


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
        name = re.sub(r'^(?:(?:компьютерный|игровой)\s+)?корпус\s+', '', name)
        name = re.sub(r'\s+(?:black|white|черный|чёрный|белый)$', '', name)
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
    if field == COOLER_HEIGHT and 'liquid' in (data.get('cooling_type'), data.get('cooling')):
        return None  # Radiator support is a separate physical constraint.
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

def physical_fit(board,gpu,case,supply,cooler):
    parts=(board,gpu,case,supply,cooler)
    b,g,c,p=map(_attrs,parts[:4]);missing=[]
    for supported,actual,reason in ((c.get('board_formats'),b.get('form_factor'),'case_board_format'),(c.get('psu_formats'),p.get('form_factor'),'case_psu_format')):
        if supported and actual:
            if actual not in supported:return {'status':'incompatible','reason':reason}
        else:missing.append(reason)
    maximum, size = c.get('max_gpu_length_mm'), g.get('length_mm')
    if type(maximum) is int and type(size) is int:
        if size > maximum:
            return {'status': 'incompatible', 'reason': 'case_gpu_length'}
    else:
        missing.append('case_gpu_length')
    clearance = cooler_case_clearance(case, cooler)
    if clearance is None:
        missing.append('case_cooler_height')
    elif clearance < 0:
        return {'status': 'incompatible', 'reason': 'case_cooler_height'}
    if missing:return {'status':'unknown','reason':'physical_dimensions_missing','missing':missing}
    seller=any(getattr(part,'source',None)=='upgradelab' for part in parts)
    return {'status':'unknown' if seller else 'compatible','reason':'seller_declared_dimensions' if seller else 'documented_dimensions'}
