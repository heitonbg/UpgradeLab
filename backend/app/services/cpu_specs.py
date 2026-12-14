"""Verified Intel hybrid-core layouts used to repair PassMark's core field.

PassMark CPU Mark and Intel's core topology are separate facts. Its source
`cores` field reports the P-core count for a number of hybrid desktop CPUs;
when a SKU is not in this verified table, keep the total unknown instead of
publishing that partial count as the processor's total cores.
"""
import re
from functools import lru_cache

VERIFIED_AM5_MODELS = frozenset({
    'AMD Ryzen 5 7400F', 'AMD Ryzen 5 7500', 'AMD Ryzen 5 7500F',
    'AMD Ryzen 5 7600', 'AMD Ryzen 7 7700X3D', 'AMD Ryzen 9 7900X3D',
    'AMD Ryzen 7 PRO 9755',
    'AMD Ryzen 7 8700F', 'AMD Ryzen 5 8400F', 'AMD Ryzen 7 8700G',
    'AMD Ryzen 5 8600G', 'AMD Ryzen 5 8500G', 'AMD Ryzen 3 8300G',
})


INTEL_HYBRID_LAYOUTS = {
    # 12th Gen Intel Core desktop product brief (12600K/KF: 6P+4E;
    # 12700 family: 8P+4E; 12900 family: 8P+8E).
    'corei512600k': (6, 4), 'corei512600kf': (6, 4),
    'corei712700': (8, 4), 'corei712700f': (8, 4),
    'corei712700k': (8, 4), 'corei712700kf': (8, 4),
    'corei712700t': (8, 4),
    'corei912900': (8, 8), 'corei912900f': (8, 8),
    'corei912900k': (8, 8), 'corei912900kf': (8, 8),
    'corei912900ks': (8, 8), 'corei912900t': (8, 8),
    # Intel product specifications for 13th/14th Gen desktop parts.
    'corei513400': (6, 4), 'corei513400f': (6, 4), 'corei513400t': (6, 4),
    'corei513500': (6, 8), 'corei513500t': (6, 8),
    'corei513600': (6, 8), 'corei513600t': (6, 8),
    'corei513600k': (6, 8), 'corei513600kf': (6, 8),
    'corei713700': (8, 8), 'corei713700f': (8, 8),
    'corei713700k': (8, 8), 'corei713700kf': (8, 8), 'corei713700t': (8, 8),
    'corei913900': (8, 16), 'corei913900f': (8, 16),
    'corei913900k': (8, 16), 'corei913900kf': (8, 16),
    'corei913900ks': (8, 16),
    'corei514400': (6, 4), 'corei514400f': (6, 4), 'corei514400t': (6, 4),
    'corei514500': (6, 8), 'corei514500t': (6, 8), 'corei514600': (6, 8),
    'corei514600k': (6, 8), 'corei514600kf': (6, 8), 'corei514600t': (6, 8),
    'corei714700': (8, 12), 'corei714700f': (8, 12),
    'corei714700k': (8, 12), 'corei714700kf': (8, 12), 'corei714700t': (8, 12),
    'corei914900': (8, 16), 'corei914900f': (8, 16),
    'corei914900k': (8, 16), 'corei914900kf': (8, 16),
    'corei914900ks': (8, 16), 'corei914900t': (8, 16),
    # Intel Core Ultra 200S product briefs/specifications.
    'coreultra5225': (6, 4), 'coreultra5225f': (6, 4),
    'coreultra5225t': (6, 4), 'coreultra5230f': (6, 4),
    'coreultra5235': (6, 8), 'coreultra5235a': (6, 8),
    'coreultra5235t': (6, 8), 'coreultra5245': (6, 8),
    'coreultra5245t': (6, 8), 'coreultra5245k': (6, 8),
    'coreultra5245kf': (6, 8),
    'coreultra5250kplus': (6, 12), 'coreultra5250kfplus': (6, 12),
    'coreultra7265': (8, 12), 'coreultra7265f': (8, 12), 'coreultra7265t': (8, 12),
    'coreultra7265k': (8, 12), 'coreultra7265kf': (8, 12),
    'coreultra7270kplus': (8, 16),
    'coreultra9285': (8, 16), 'coreultra9285t': (8, 16),
    'coreultra9285k': (8, 16),
}

# Intel Core Series 1 desktop 120/120F are homogeneous P-core CPUs. Their
# PassMark core field was also cleared by the hybrid-only correction, so retain
# the exact official 6+0 layout rather than treating the family as hybrid.
INTEL_NON_HYBRID_LAYOUTS = {
    'core5120': (6, 0, 'https://www.intel.com/content/www/us/en/products/sku/245112/intel-core-5-processor-120-18m-cache-up-to-4-50-ghz/specifications.html'),
    'core5120f': (6, 0, 'https://www.intel.com/content/www/us/en/products/sku/245111/intel-core-5-processor-120f-18m-cache-up-to-4-50-ghz/specifications.html'),
    'corei314100': (4, 0, 'https://www.intel.com/content/www/us/en/ark/products/series/236176/intel-core-i3-processors-14th-gen.html'),
    'corei314100f': (4, 0, 'https://www.intel.com/content/www/us/en/products/sku/236786/intel-core-i3-processor-14100f-12m-cache-up-to-4-70-ghz/specifications.html'),
    'corei314100t': (4, 0, 'https://www.intel.com/content/www/us/en/ark/products/series/236176/intel-core-i3-processors-14th-gen.html'),
}

AMD_8000_PRODUCT_BRIEF = 'https://www.amd.com/en/partner/articles/ryzen-8000G-series-processors.html'
AMD_DESKTOP_CPU_LAYOUTS = {
    'ryzen78700f': (8, 16, 'https://www.amd.com/en/products/processors/desktops/ryzen/8000-series/amd-ryzen-7-8700f.html'),
    'ryzen58400f': (6, 12, 'https://www.amd.com/en/products/processors/desktops/ryzen/8000-series/amd-ryzen-5-8400f.html'),
    'ryzen78700g': (8, 16, AMD_8000_PRODUCT_BRIEF),
    'ryzen58600g': (6, 12, AMD_8000_PRODUCT_BRIEF),
    'ryzen58500g': (6, 12, AMD_8000_PRODUCT_BRIEF),
    'ryzen38300g': (4, 8, AMD_8000_PRODUCT_BRIEF),
}

INTEL_CORE_PROVENANCE = {
    'gen12': 'https://cdrdv2-public.intel.com/756601/12th-gen-workstation-product-brief.pdf',
    'gen13': 'https://download.intel.com/newsroom/2022/2022innovation/13th-Gen-Intel-Core-Desktop-Media-presentation.pdf',
    'gen14': 'https://cdrdv2-public.intel.com/844360/Intel-Core-Desktop-Boxed-Processors-HD-GFX-List.pdf',
    'coreultra': 'https://cdrdv2-public.intel.com/844360/Intel-Core-Desktop-Boxed-Processors-HD-GFX-List.pdf',
}


def cpu_model_key(name: str) -> str:
    value = str(name or '').casefold()
    value = re.sub(r'@\s*[\d.]+\s*ghz\b', '', value)
    value = re.sub(r'[^a-z0-9]', '', value)
    return re.sub(r'^(?:intel|amd)', '', value)


@lru_cache(maxsize=4096)
def is_intel_hybrid_cpu(name: str) -> bool:
    value = str(name or '')
    if cpu_model_key(value) in INTEL_NON_HYBRID_LAYOUTS:
        return False
    if re.search(r'\bIntel\s+Core\s+Ultra\s+[3579]\s+\d{3,4}', value, re.I):
        return True
    recent_core = re.search(r'\bIntel\s+Core\s+i([579])[- ]?(\d{4,5})([A-Z]*)', value, re.I)
    if recent_core:
        family, digits, suffix = int(recent_core.group(1)), recent_core.group(2), recent_core.group(3).upper()
        generation = int(digits[:2]) if len(digits) == 5 else int(digits[0])
        model = int(digits)
        if generation in (12, 13, 14) and family in (7, 9):
            return True
        if family == 5 and generation == 12:
            return model == 12600 and bool(re.search(r'K', suffix))
        if family == 5 and generation == 13:
            return model >= 13400
        if family == 5 and generation == 14:
            return model >= 14400
    # The newer non-i Intel Core desktop line has hybrid SKUs, but its exact
    # core layout must come from an explicit source before it is displayed.
    return bool(re.search(r'\bIntel\s+Core\s+[3579]\s+\d{3}', value, re.I))


def intel_hybrid_layout(name: str) -> dict | None:
    if not is_intel_hybrid_cpu(name):
        return None
    key = cpu_model_key(name)
    layout = INTEL_HYBRID_LAYOUTS.get(key)
    if layout is None:
        return {'total': None, 'performance': None, 'efficient': None,
                'source_url': None}
    p_cores, e_cores = layout
    if key.startswith('coreultra'):
        source_url = INTEL_CORE_PROVENANCE['coreultra']
    else:
        match = re.search(r'corei[579](1[234])\d{3}', key)
        source_url = INTEL_CORE_PROVENANCE.get(f'gen{match.group(1)}') if match else None
    return {'total': p_cores + e_cores, 'performance': p_cores,
            'efficient': e_cores, 'source_url': source_url}


def intel_processor_layout(name: str) -> dict | None:
    key = cpu_model_key(name)
    exact = INTEL_NON_HYBRID_LAYOUTS.get(key)
    if exact:
        performance, efficient, source_url = exact
        return {'total': performance + efficient, 'performance': performance,
                'efficient': efficient, 'source_url': source_url}
    return intel_hybrid_layout(name)


def cpu_core_count(name: str, reported: int | None) -> int | None:
    amd = AMD_DESKTOP_CPU_LAYOUTS.get(cpu_model_key(name))
    if amd is not None:
        return amd[0]
    layout = intel_processor_layout(name)
    if layout is None:
        return reported
    return layout['total']
