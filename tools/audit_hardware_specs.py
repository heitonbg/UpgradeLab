"""Export an offline audit of every bundled hardware record with its evidence."""
import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from app.services.cpu_specs import AMD_DESKTOP_CPU_LAYOUTS, cpu_model_key, intel_processor_layout
from app.services.gpu_specs import AMD_GRAPHICS, GPU_VRAM_CORRECTIONS, INTEL_ARC, NVIDIA_GEFORCE


# Exact entries already correct in the seed. Explicit capacity suffixes are
# kept for GPUs sold in multiple memory configurations.
VERIFIED_GPU_VRAM = {
    **{f'GeForce {family}': (size, NVIDIA_GEFORCE)
       for size, names in {
           24: ('RTX 4090', 'RTX 3090 Ti', 'RTX 3090'),
           16: ('RTX 5080', 'RTX 5060 Ti 16GB', 'RTX 4080 SUPER', 'RTX 4070 Ti SUPER', 'RTX 4060 Ti 16GB'),
           12: ('RTX 5070', 'RTX 4070 Ti', 'RTX 4070 SUPER', 'RTX 4070', 'RTX 3080 12GB',
                'RTX 3060 12GB', 'RTX 2060 12GB'),
           11: ('RTX 2080 Ti',),
           8: ('RTX 5060 Ti 8GB', 'RTX 5060', 'RTX 4060', 'RTX 3070 Ti', 'RTX 3070', 'RTX 3060 Ti',
               'RTX 3060 8GB', 'RTX 2080 SUPER', 'RTX 2080', 'RTX 2070 SUPER', 'RTX 2070', 'RTX 2060 SUPER'),
           6: ('GTX 1660 Ti', 'GTX 1660 SUPER', 'GTX 1660'),
           4: ('GTX 1650 SUPER', 'GTX 1650', 'GTX 1630'),
       }.items() for family in names},
    **{f'Radeon {family}': (size, AMD_GRAPHICS)
       for size, names in {
           24: ('RX 7900 XTX',),
           20: ('RX 7900 XT',),
           16: ('RX 9060 XT 16GB', 'RX 7900 GRE', 'RX 7800 XT', 'RX 6900 XT', 'RX 6800 XT', 'RX 6800'),
           12: ('RX 7700 XT', 'RX 6700 XT'),
           10: ('RX 6700',),
           8: ('RX 9060 XT 8GB', 'RX 7600', 'RX 6600 XT', 'RX 6600'),
       }.items() for family in names},
    'Intel Arc A750': (8, INTEL_ARC),
    'Intel Arc A580': (8, INTEL_ARC),
}


def gpu_record(row):
    evidence = GPU_VRAM_CORRECTIONS.get(row['name'])
    if evidence:
        _, expected, source = evidence
        if row.get('vram') != expected:
            raise ValueError(f"{row['name']} differs from its documented specification")
        status = 'official' if expected is not None else 'needs_exact_variant'
    elif row['name'] in VERIFIED_GPU_VRAM:
        expected, source = VERIFIED_GPU_VRAM[row['name']]
        if row.get('vram') != expected:
            raise ValueError(f"{row['name']} differs from its documented specification")
        status = 'official'
    else:
        source = None
        status = row.get('vram_status') or ('legacy_unverified' if row.get('vram') else 'unknown')
    return {'name': row['name'], 'g3d_mark': row['score'], 'vram_gb': row.get('vram'),
            'status': status, 'source': source}


def cpu_record(row):
    amd = AMD_DESKTOP_CPU_LAYOUTS.get(cpu_model_key(row['name']))
    intel = intel_processor_layout(row['name'])
    verified = ({'total': amd[0], 'threads': amd[1], 'source_url': amd[2]} if amd
                else (intel or {}))
    cores, threads, url = verified.get('total'), verified.get('threads'), verified.get('source_url')
    if cores is not None and row.get('cores') != cores:
        raise ValueError(f"{row['name']} differs from its documented number of cores")
    return {'name': row['name'], 'cpu_mark': row['score'], 'socket': row.get('socket'),
            'cores': row.get('cores'), 'official_cores': cores, 'official_threads': threads,
            'status': 'official_core_count' if url else 'benchmark_catalog_unverified',
            'source': url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / '.artifacts/hardware-spec-audit')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    seed = json.loads((ROOT / 'backend/seed_data.json').read_text('utf-8'))
    for category, record in [('gpus', gpu_record), ('cpus', cpu_record)]:
        rows = [record(row) for row in seed[category]]
        with (args.output / f'{category}.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        print(category, len(rows), dict(Counter(row['status'] for row in rows)))


if __name__ == '__main__':
    main()
