"""Published VRAM for exact catalogue models, in GB per physical GPU."""
from pathlib import Path
import json
import re
from functools import lru_cache


# Exact retail part numbers. Length, card height and thickness in mm.
# A generic GPU name can represent several boards with different dimensions.
CARD_SPECS = {
    'n50702-12d7-195064n': (250, 116, 41, 12, 'https://www.1fodiscount.com/ressources/site/document/product/fiche-technique-pour-inno3d-rtx-5070-twin-x2_13594.pdf'),
    'vn3606tm82': (242, 130, 40, 8, 'https://www.biostar.com.tw/app/en/vga/introduction.php?S_ID=314'),
    # Board dimensions without bracket, as published by AFOX.
    'afrx5500-8gd6h7': (218, 111, 43, 8, 'https://www.afox-corp.com/show-50-730-1.html'),
    'vga-stx1660s-6g-rtl': (226, 126, 45, 6, 'https://www.regard.ru/product/720863/videokarta-nvidia-geforce-gtx-1660-super-cbr-6gb-vga-stx1660s-6g-rtl'),
    'afrx580-4096d5h6-v2': (200, None, None, 4, 'https://3logic.ru/products/videokarta-afox-rx-580-4gb-gddr5-256bit-dvi-3xdp-hdmi-2fan-rtl-249478/'),
    'af3070ti-8gd6xh7-v2': (290, None, None, 8, 'https://3logic.ru/products/videokarta-afox-rtx3070ti-gaming-8gb-gddr6x-256bit-3xpd-hdmi-3fan-rtl-186090/'),
    'vga-stx2060s-8g-rtl': (228, None, None, 8, 'https://www.regard.ru/product/783915/videokarta-nvidia-geforce-rtx-2060-super-cbr-8gb-vga-stx2060s-8g-rtl/description'),
    'vn3816rmt3': (330, 130, 53, 10, 'https://www.biostar.com.tw/app/en/vga/export/spec_export.php?S_ID=330'),
    '11354-01-20g': (280, 120.25, 51.5, 12, 'https://www.sapphiretech.com/en/consumer/pulse-radeon-rx-9070-gre-12g-gddr6'),
    '11349-01-20g': (330.8, 128.5, 65.68, 16, 'https://www.sapphiretech.com/en/consumer/nitro-radeon-rx-9070-16g-gddr6'),
    'gv-r9070xtgaming oc-16gd': (288, 132, 56, 16, 'https://www.gigabyte.com/us/Graphics-Card/GV-R9070XTGAMING-OC-16GD/sp'),
    'rtx 5060 ti 16g inspire 2x oc': (204, 117, 50, 16, 'https://in.msi.com/Graphics-Card/GeForce-RTX-5060-Ti-16G-INSPIRE-2X-OC/Specification'),
}


@lru_cache(maxsize=2048)
def card_specs(title):
    normalized = ' '.join(title.casefold().split())
    # Accept a standalone SKU or an exact parenthesized vendor code only.
    codes = {normalized, *re.findall(r'\(([^()]+)\)', normalized)} & CARD_SPECS.keys()
    if len(codes) != 1:
        return {}
    code = codes.pop()
    length, height, thickness, vram, url = CARD_SPECS[code]
    spec = {'length_mm': length, 'height_mm': height, 'thickness_mm': thickness,
            'vram_gb': vram, 'source_url': url}
    # INNO3D specifies two PCIe cables, not just two plugs on a shared cable.
    adapter = {'11349-01-20g': 3, 'n50702-12d7-195064n': 2}.get(code)
    if adapter:
        spec.update(native_16pin=True, adapter_8pin_count=adapter)
    return spec


def offer_vram(gpu, offer):
    return card_specs(getattr(offer, 'name', '')).get('vram_gb', gpu.vram)


NVIDIA_GEFORCE = 'https://www.nvidia.com/en-us/geforce/graphics-cards/compare/'
NVIDIA_PRO = 'https://www.nvidia.com/en-us/products/workstations/professional-desktop-gpus/'
RTX_2000_ADA = 'RTX 2000 Ada Generation'
RTX_2000_ADA_SKU = '900-5g192-2240-000'
RTX_2000_ADA_G3D = 16973  # videocardbenchmark.net/gpu.php?id=5014
RTX_2000_ADA_VRAM = 16
RTX_2000_ADA_POWER = 70
AMD_GRAPHICS = 'https://www.amd.com/en/products/specifications/graphics.html'
AMD_RX6000 = 'https://www.amd.com/en/products/graphics/desktops/radeon/6000-series.html'
INTEL_ARC = 'https://www.intel.com/content/www/us/en/ark/products/series/227960/intel-arc-dedicated-graphics-family.html'
INTEL_ARC_PRO = 'https://dgpu-docs.intel.com/overview/architecture/gpu-architecture.html'

# The first value is the exact erroneous legacy value. A None correction
# means the name spans multiple SKUs and needs an exact variant before use.
GPU_VRAM_CORRECTIONS = {
    'GeForce RTX 5090': (28, 32, NVIDIA_GEFORCE),
    'GeForce RTX 5090 D': (28, 32, 'https://rog.asus.com.cn/graphics-cards/graphics-cards/rog-astral/rog-astral-rtx5090d-32g-gaming/spec/'),
    'GeForce RTX 5090 D v2': (28, 24, 'https://www.nvidia.cn/geforce/graphics-cards/50-series/rtx-5090-d-v2/'),
    'GeForce RTX 5070 Ti': (12, 16, NVIDIA_GEFORCE),
    'GeForce RTX 5050': (2, 8, NVIDIA_GEFORCE),
    'GeForce RTX 4080': (12, 16, NVIDIA_GEFORCE),
    'GeForce RTX 3080 Ti': (16, 12, NVIDIA_GEFORCE),
    'GeForce GTX 1630': (2, 4, NVIDIA_GEFORCE),
    'RTX PRO 6000 Blackwell Workstation Edition': (2, 96, NVIDIA_PRO),
    'RTX PRO 6000 Blackwell Max-Q Workstation Edition': (2, 96, NVIDIA_PRO),
    'RTX PRO 6000 Blackwell Server Edition': (2, 96, 'https://www.nvidia.com/en-us/data-center/rtx-pro-6000-blackwell-server-edition/'),
    'RTX PRO 5000 Blackwell': (2, None, NVIDIA_PRO),
    'RTX PRO 4500 Blackwell': (4, 32, NVIDIA_PRO),
    'RTX PRO 4000 Blackwell': (2, 24, NVIDIA_PRO),
    'RTX PRO 4000 Blackwell SFF Edition': (2, 24, NVIDIA_PRO),
    'RTX PRO 2000 Blackwell': (2, 16, NVIDIA_PRO),
    'RTX A1000': (2, 8, NVIDIA_PRO),
    'RTX A400': (2, 4, NVIDIA_PRO),
    'Radeon RX 9070 XT': (2, 16, AMD_GRAPHICS),
    'Radeon RX 9070': (2, 16, AMD_GRAPHICS),
    'Radeon RX 9070 GRE': (2, 12, 'https://www.amd.com/en/support/downloads/drivers.html/graphics/radeon-rx/radeon-rx-9000-series/amd-radeon-rx-9070-gre.html'),
    'Radeon RX 7600 XT': (8, 16, AMD_GRAPHICS),
    'Radeon RX 6950 XT': (2, 16, AMD_RX6000),
    'Radeon RX 6750 XT': (2, 12, AMD_RX6000),
    'Radeon RX 6650 XT': (2, 8, AMD_RX6000),
    'Radeon RX 6400': (2, 4, AMD_RX6000),
    'Radeon PRO W7900 Dual Slot': (16, 48, AMD_GRAPHICS),
    'Radeon AI PRO R9700': (2, 32, AMD_GRAPHICS),
    'Intel Arc B580': (2, 12, 'https://www.intel.com/content/www/us/en/products/sku/241598/intel-arc-b580-graphics/specifications.html'),
    'Intel Arc B570': (2, 10, 'https://download.intel.com/newsroom/2024/client-computing/Intel-Arc-B580-B570-Media-Deck.pdf'),
    'Intel Arc A380': (2, 6, INTEL_ARC),
    'Intel Arc A380E': (2, 6, INTEL_ARC),
    'Intel Arc A310': (2, 4, INTEL_ARC),
    'Intel Arc Pro B50': (2, 16, INTEL_ARC_PRO),
    'Intel Arc Pro B60': (2, 24, INTEL_ARC_PRO),
    'Intel Arc Pro B70': (2, 32, INTEL_ARC_PRO),
}


def unverified_seed_gpu_names():
    """Names with no exact, verified dedicated VRAM in the versioned GPU audit."""
    catalog = Path(__file__).resolve().parents[1] / 'data' / 'gpu_memory_catalog_v1.json'
    if not catalog.is_file():
        return ()
    rows = json.loads(catalog.read_text(encoding='utf-8'))['records']
    return tuple(row['source_name'] for row in rows
                 if row.get('memory', {}).get('dedicated_vram_gb', {}).get('value') is None)
