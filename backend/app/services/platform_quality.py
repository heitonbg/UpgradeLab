"""Published specifications for exact models used by the new-PC builder."""
import re
from functools import lru_cache


BOARD_SPECS = {
    # VRM heatsink: https://pricetool.ru/en/city/moskva/products/maxsun-b660m-gaming-wifi-ice
    'maxsun b660m gaming wifi ice': (2, 1, True, 'https://www.maxsun.com/products/b660m-gaming-wifi-ice'),
    # DIMM slots, M.2 slots for SSDs, documented VRM heatsink, specification.
    'msi pro h610m-s ddr4 ii': (2, 1, None, 'https://www.msi.com/Motherboard/PRO-H610M-S-DDR4-II/Specification'),
    'msi pro b760m-a ddr4 ii': (4, 2, True, 'https://www.msi.com/Motherboard/PRO-B760M-A-DDR4-II/'),
    'msi pro b760m-a wifi ddr4': (4, 2, True, 'https://www.msi.com/Motherboard/PRO-B760M-A-WIFI-DDR4'),
    'maxsun challenger h810m-r': (2, 3, None, 'https://www.maxsun.com/products/ms-challenger-h810m-r'),
    'basetech a520m-k': (2, 1, None, 'https://comepart.ru/product/materinskaya-plata-basetech-a520m-k-socketam4-matx-retail-bt-a520m-k'),
    'msi mag b550m mortar': (4, 2, True, 'https://www.msi.com/Motherboard/MAG-B550M-Mortar.html'),
    'msi b550m pro-vdh wifi': (4, 2, True, 'https://www.msi.com/Motherboard/B550M-PRO-VDH-WIFI/Specification'),
    'asus prime b550m-a': (4, 2, True, 'https://www.asus.com/us/motherboards-components/motherboards/prime/prime-b550m-a/'),
    'asus prime b650m-r': (2, 2, None, 'https://www.asus.com/motherboards-components/motherboards/prime/prime-b650m-r/techspec/'),
    'asrock b650m-hdv/m.2': (2, 2, True, 'https://www.asrock.com/mb/AMD/B650M-HDVM.2/'),
    'msi pro b650-s wifi': (4, 2, True, 'https://www.msi.com/Motherboard/PRO-B650-S-WIFI/'),
    'msi pro b650-p wifi': (4, 2, True, 'https://www.msi.com/Motherboard/PRO-B650-P-WIFI'),
    'gigabyte b860 gaming x wifi6e': (4, 3, True, 'https://www.gigabyte.com/Motherboard/B860-GAMING-X-WIFI6E'),
}
VRM_TESTS = {
    'msi mag b550m mortar': 'https://www.techspot.com/review/2044-amd-b550-motherboard-vrm/',
    'asrock b650m-hdv/m.2': 'https://www.techspot.com/review/2828-amd-b650-motherboard-budget/',
    'msi pro b650-s wifi': 'https://www.techspot.com/review/2861-amd-b650-motherboards-part-3/',
}
# Precaution for new combinations, not a claim of socket incompatibility.
# H610MHC 2.0: https://www.biostar.com.tw/app/en/mb/export/spec_export.php?S_ID=1175
# B650M Gaming WiFi under Ryzen 9: https://www.techspot.com/review/2861-amd-b650-motherboards-part-3/
BOARDS_WITHOUT_CONFIRMED_HIGH_POWER = frozenset({
    'gigabyte h610m k ddr4', 'biostar h610mhc 2.0', 'biostar h610mhp 2.0', 'msi pro h610m-s ddr4 ii',
    'msi b650m gaming wifi', 'asus prime b650m-r', 'basetech a520m-k',
})
ATX_BOARD_MODELS = frozenset(('msi pro b650-s wifi', 'msi pro b650-p wifi', 'gigabyte b860 gaming x wifi6e'))

CASE_SPECS = {
    # GPU, cooler and PSU limits in mm, installed fans, ventilated front, E-ATX, source.
    'deepcool cc560 v2': (370, 165, 170, 4, True, False, 'https://www.deepcool.com/products/Cases/CC560-V2-Mid-Tower-Airflow-Case/2023/17782.shtml'),
    'deepcool cc560 mesh v2': (370, 165, 170, 4, True, False, 'https://www.deepcool.com/products/Cases/2024/19088.shtml'),
    'deepcool cc560 argb v3': (370, 165, 170, 4, True, False, 'https://global.deepcool.com/products/Cases/CC560-ARGB-V3-Mid-Tower-ATX-Case/2026/23325.shtml'),
    'deepcool ch510': (380, 175, 170, 1, False, True, 'https://www.deepcool.com/products/Cases/fulltowercases/CH510-Mid-Tower-ATX-Case/2022/15764.shtml'),
    'montech air 903 base': (400, 180, 240, 3, True, True, 'https://www.montechpc.com/air-903-base'),
    'aerocool skribble-g-bk-v1': (362, 167, 186, 3, True, False, 'https://aerocool.io/product/skribble/'),
    'zalman p40 prism white': (420, 165, 150, 1, False, False, 'https://www.zalman.com/EN/Product/ProductDetail.do?productSeq=1603'),
    'powercase alisio micro z3b argb v2': (330, 175, 170, 3, False, False, 'https://www.pc-arena.ru/catalog/korpus_powercase_alisio_micro_z3b_argb_v2_camzb_a3_v2.html'),
    'aerocool menace saturn rgb': (317, 157, 160, 2, True, False, 'https://aerocool.io/product/menace-saturn-rgb/'),
}


def model_name(title, prefix):
    return ' '.join(title.casefold().split()).removeprefix(prefix)


@lru_cache(maxsize=1024)
def board_profile(title):
    model = model_name(title, 'материнская плата ')
    if model.startswith('maxsun b660m gaming wifi ice, socket1700,') and model.endswith('(ms-b660m gaming wifi ice)'):
        model = 'maxsun b660m gaming wifi ice'
    if model.startswith('basetech a520m-k,') and model.endswith('(bt-a520m-k)'):
        model = 'basetech a520m-k'
    if model.startswith('msi pro b760m-a wifi ddr4, socket1700,') and model.endswith('matx, retail') and 'rev' not in model:
        model = 'msi pro b760m-a wifi ddr4'
    spec = BOARD_SPECS.get(model)
    if not spec:
        return None
    dimms, m2, heatsink, source = spec
    claims = [f'{dimms} слота DIMM', f'{m2} слота M.2 для SSD']
    if heatsink:
        claims.append('Радиатор подсистемы питания')
    return {'model': model, 'label': 'Оснащение платы', 'source_url': source, 'claims': claims,
            # https://www.msi.com/Motherboard/PRO-B760M-A-WIFI-DDR4/Specification
            'max_ram_gb': 128 if model == 'msi pro b760m-a wifi ddr4' else None,
            'ram_type': 'DDR4' if model in ('msi pro b760m-a wifi ddr4', 'maxsun b660m gaming wifi ice') else None,
            'dimm_slots': dimms, 'm2_slots': m2, 'vrm_heatsink': heatsink,
            'form_factor': 'ATX' if model in ATX_BOARD_MODELS else 'Micro-ATX',
            'vrm_test_url': VRM_TESTS.get(model),
            'basis': 'Спецификация модели. Поддержку CPU в BIOS и длительную нагрузку проверяют отдельно.'}


@lru_cache(maxsize=1024)
def allows_high_power_cpu(title):
    model = re.sub(r'\bh610m\s*-\s*k\b', 'h610m k', ' '.join(title.casefold().split()))
    return not any(re.search(rf'\b{re.escape(reviewed)}\b', model)
                   for reviewed in BOARDS_WITHOUT_CONFIRMED_HIGH_POWER)


@lru_cache(maxsize=1024)
def case_profile(title):
    model = model_name(title, 'корпус ')
    if model.startswith('zalman p40 prism,') and model.endswith('(p40 prism white)'):
        model = 'zalman p40 prism white'
    if model.startswith('aerocool menace saturn rgb,') and model.endswith('(rgb-g-bk-v1/4710562754186)'):
        model = 'aerocool menace saturn rgb'
    if model not in CASE_SPECS:
        model = re.sub(r' (?:black|white|ч[её]рный|белый)$', '', model)
    model = re.sub(r'^deepcool cc 560\b', 'deepcool cc560', model)
    spec = CASE_SPECS.get(model)
    if not spec:
        return None
    gpu_length, cooler_height, psu_length, fans, ventilated, extended_atx, source = spec
    if model in {'aerocool skribble-g-bk-v1', 'aerocool menace saturn rgb'}:
        claims = [f'Видеокарта до {gpu_length} мм без переднего радиатора, кулер до {cooler_height} мм',
                  f'ATX БП до {psu_length} мм с кабелями']
        if model == 'aerocool menace saturn rgb':
            claims[-1] = 'Для подбора используется ориентир ATX БП до 160 мм с учётом положения корзины дисков'
    else:
        claims = [f'Видеокарта до {gpu_length} мм, кулер до {cooler_height} мм', f'ATX БП до {psu_length} мм']
    claims.append(f'Вентиляторы в комплекте · {fans}')
    if ventilated:
        claims.append('Вентилируемая передняя панель')
    board_formats = ('Mini-ITX', 'Micro-ATX')
    if model != 'powercase alisio micro z3b argb v2':
        board_formats += ('ATX', 'E-ATX') if extended_atx else ('ATX',)
    return {'model': model, 'label': 'Габариты и вентиляция корпуса', 'source_url': source, 'claims': claims,
            'gpu_length_mm': gpu_length, 'cooler_height_mm': cooler_height, 'psu_length_mm': psu_length,
            'ventilated': ventilated,
            'room_priority': 1 + (int(cooler_height >= 170) + int(ventilated) if gpu_length >= 350 else 0),
            'board_formats': board_formats,
            'psu_formats': ('ATX',),
            'basis': 'Конструкция и комплектность по спецификации модели.'}


def board_priority(spec, sustained):
    if spec is None:
        return 0
    heatsink = 3 if spec['vrm_heatsink'] and sustained else int(bool(spec['vrm_heatsink']))
    return heatsink + int(spec['dimm_slots'] >= 4) + int(spec['m2_slots'] >= 2) + int(sustained and bool(spec['vrm_test_url']))


def platform_priority(socket, ram_type, budget):
    if budget < 60_000:
        return 0
    if budget < 100_000:
        return int(socket in ('AM4', 'LGA1700', 'AM5'))
    if budget < 150_000:
        return int(socket in ('AM5', 'LGA1700', 'LGA1851'))
    return 2 if ram_type == 'DDR5' and socket in ('AM5', 'LGA1851') else int(socket == 'LGA1700')
