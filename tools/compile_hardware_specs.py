"""Compile manufacturer evidence offline. Dry run by default."""
import argparse
from collections import Counter
from datetime import date
from hashlib import file_digest
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'backend/app/data/manufacturer_specs_v1.json'
SCHEMA = 'upgradelab-hardware-research-v1'
CATEGORIES = {'case', 'cooler', 'gpu', 'motherboard', 'psu', 'cpu', 'ram', 'ssd', 'hdd'}


def require(condition, description):
    if not condition:
        raise ValueError(description)


def valid_value(field, value):
    if field.endswith(('_mm', '_w', '_gb', '_a')) and not isinstance(value, (list, dict)):
        return type(value) in (int, float) and math.isfinite(value) and 0 < value < 3000
    if isinstance(value, str):
        return 0 < len(value) <= 500
    if type(value) is bool:
        return True
    if type(value) in (int, float):
        return math.isfinite(value) and value >= 0
    if isinstance(value, list):
        return bool(value) and all(valid_value(field, v) for v in value)
    if isinstance(value, dict):
        return bool(value) and all(valid_value(k, v) for k, v in value.items())
    return False


def compile_snapshot(data):
    metadata = data['metadata']
    require(metadata['schema_version'] == SCHEMA, 'Unsupported staging schema')
    version = date.fromisoformat(metadata['generated_on']).isoformat()
    facts, identities, fields = {}, {}, Counter()
    for key, fact in data['manufacturer_facts'].items():
        require(fact['category'] in CATEGORIES and fact['evidence_level'] == 'manufacturer', key)
        url = urlsplit(fact['source_url'])
        require(url.scheme == 'https' and url.hostname and not url.username, key)
        date.fromisoformat(fact['checked_on'])
        require(all(isinstance(fact[name], str) and fact[name].strip() for name in ('brand', 'model')), key)
        identity = (fact['category'], fact['brand'].casefold(), fact['model'].casefold())
        require(identity not in identities, f'Conflicting exact model: {identity}')
        identities[identity] = key
        values = {name: value for name, value in fact['values'].items() if value is not None}
        require(all(valid_value(name, value) for name, value in values.items()), f'Invalid value: {key}')
        fields.update((fact['category'], name) for name in values)
        facts[key] = {**fact, 'values': values}
    offers, review, seen = {}, {}, set()
    for offer in data['offers']:
        key = offer['offer_key']
        store, product_id = offer['store'], offer['store_product_id']
        category = offer['category']
        require(store in ('regard', 'e2e4') and isinstance(product_id, str)
                and key == f'{store}:{product_id}' and key not in seen and category in CATEGORIES, key)
        seen.add(key)
        links = offer['official_fact_ids']
        require(isinstance(links, list) and len(links) <= 1, key)
        if not links:
            require(not offer['verified_fields'], key)
            review[key] = 'missing_manufacturer_evidence'
            continue
        fact = facts[links[0]]
        require(fact['category'] == category and fact['values'] == offer['verified_fields'], key)
        brand = offer.get('brand_raw')
        if brand and brand.casefold() != fact['brand'].casefold():
            review[key] = 'brand_conflict'
            continue
        require(isinstance(offer['name'], str) and offer['name'].strip(), key)
        offers[key] = {'fact': links[0], 'title': offer['name'], 'pn': offer.get('pn'),
                       'pn_status': offer.get('pn_status'), 'clearance': offer['clearance_or_used']}
    return {'version': version, 'schema': SCHEMA, 'facts': facts, 'offers': offers}, review, fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('staging', type=Path)
    parser.add_argument('--prices', type=Path, help='Directory with both original XLSX files')
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--output', type=Path, default=TARGET)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--audit-db', type=Path, help='Read-only matching against an isolated SQLite copy')
    args = parser.parse_args()
    data = json.loads(args.staging.read_bytes())
    snapshot, review, fields = compile_snapshot(data)
    checksums = {}
    for source in data['metadata']['sources']:
        filename = source['file']
        require(Path(filename).name == filename, 'Invalid source file name')
        path = args.prices / filename if args.prices else None
        if path and path.is_file():
            with path.open('rb') as stream:
                require(file_digest(stream, 'sha256').hexdigest() == source['sha256'], f'SHA-256 mismatch: {filename}')
            checksums[filename] = 'verified'
        else:
            checksums[filename] = 'unavailable'
    rendered = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + '\n'
    previous = json.loads(args.output.read_bytes()) if args.output.is_file() else {'facts': {}, 'offers': {}}
    existing_conflicts = {}
    for key, old in previous['facts'].items():
        new = snapshot['facts'].get(key, {})
        if (any(new.get(field) != old[field] for field in ('category', 'brand', 'model'))
                or any(new.get('values', {}).get(field) != value for field, value in old['values'].items())):
            existing_conflicts[key] = 'existing_manufacturer_evidence_requires_review'
    for key, old in previous['offers'].items():
        new = snapshot['offers'].get(key)
        if new and new['fact'] != old['fact']:
            existing_conflicts[key] = 'existing_source_identity_requires_review'
    review.update(existing_conflicts)
    if previous.get('version'):
        require(snapshot['version'] >= previous['version'], 'Staging version is older than the snapshot')
    diff = {}
    for section in ('facts', 'offers'):
        old, new = previous[section], snapshot[section]
        diff[section] = dict(added=sorted(new.keys() - old.keys()), removed=sorted(old.keys() - new.keys()),
                             changed=sorted(key for key in old.keys() & new.keys() if old[key] != new[key]))
    report = dict(version=snapshot['version'], manufacturer_models=len(snapshot['facts']),
                  mapped_offers=len(snapshot['offers']), review_counts=dict(Counter(review.values())),
                  xlsx_sha256=checksums, fields={f'{cat}.{field}': n for (cat, field), n in sorted(fields.items())})
    if args.audit_db:
        sys.path.insert(0, str(ROOT / 'backend'))
        from app.services.manufacturer_specs import match_offer

        schema_category = {'GPU': 'gpu', 'CPU': 'cpu'}
        resolved = {}
        with sqlite3.connect(args.audit_db.resolve().as_uri() + '?mode=ro', uri=True) as db:
            for source, category, name, attributes in db.execute(
                "SELECT source, category, name, attributes FROM store_offers WHERE source IN ('regard', 'e2e4')"
            ):
                attrs = json.loads(attributes)
                imported, product = attrs.get('catalog_import', {}), attrs.get('catalog_product', {})
                product_id = imported.get('external_product_id')
                offer_key = f'{source}:{product_id}'
                if offer_key not in snapshot['offers']:
                    continue
                fact = match_offer(snapshot, schema_category.get(category, category), source, product_id,
                                   attrs.get('raw_title') or name, product.get('brand'), product.get('vendor_code'))
                resolved[offer_key] = 'matched' if fact else 'identity_conflict'
        report['db_audit'] = {'counts': dict(Counter(resolved.values()) | {
            'not_in_archive': len(snapshot['offers'].keys() - resolved.keys())
        }), 'conflicts': sorted(key for key, status in resolved.items() if status == 'identity_conflict')}
    if args.report:
        args.report.write_text(json.dumps({**report, 'diff': diff, 'review': review}, indent=2) + '\n', encoding='utf-8')
    if args.write:
        require(not existing_conflicts, 'Review conflicting or removed manufacturer facts before replacing the snapshot')
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=args.output.parent,
                                         delete=False) as out:
            out.write(rendered)
        Path(out.name).replace(args.output)
    print(json.dumps({**report, 'diff_counts': {key: {k: len(v) for k, v in val.items()}
                                               for key, val in diff.items()}}))


if __name__ == '__main__':
    main()
