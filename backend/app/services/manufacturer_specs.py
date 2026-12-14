"""Read the compact offline evidence snapshot by exact model or source identity."""
import json
import re
from functools import lru_cache
from pathlib import Path


_PATH = Path(__file__).resolve().parents[1] / 'data/manufacturer_specs_v1.json'
_PREFIX = {
    'case': r'^(?:(?:компьютерный|игровой) )?корпус ',
    'cooler': r'^кулер(?: для процессора)? ',
    'gpu': r'^видеокарта ',
    'motherboard': r'^материнская плата ',
}


def _normalized(text):
    return ' '.join(text.casefold().split())


@lru_cache(maxsize=1)
def _catalog():
    if not _PATH.is_file():
        return {'version': None, 'facts': {}, 'offers': {}}, {}
    data = json.loads(_PATH.read_bytes())
    models = {
        (fact['category'], _normalized(f"{fact['brand']} {fact['model']}")): fact_id
        for fact_id, fact in data['facts'].items()
    }
    return data, models


def snapshot_version():
    return _catalog()[0]['version']


@lru_cache(maxsize=4096)
def exact_model(category, title):
    data, models = _catalog()
    name = _normalized(title or '')
    name = re.sub(_PREFIX.get(category, r'(?!)'), '', name)
    if category == 'case':
        name = re.sub(r' (?:black|white|черный|чёрный|белый)$', '', name)
    fact_id = models.get((category, name))
    return data['facts'].get(fact_id)


@lru_cache(maxsize=4096)
def offer_model(category, source, product_id, title, brand, pn):
    data, _ = _catalog()
    return match_offer(data, category, source, product_id, title, brand, pn)


def match_offer(data, category, source, product_id, title, brand, pn):
    record = data['offers'].get(f'{source}:{product_id}')
    if not record or _normalized(record['title']) != _normalized(title):
        return None
    fact = data['facts'][record['fact']]
    if fact['category'] != category or brand and _normalized(brand) != _normalized(fact['brand']):
        return None
    if record['pn_status'] == 'store_pn_column' and record['pn'] and (
        not pn or _normalized(pn) != _normalized(record['pn'])
    ):
        return None
    return fact


def imported_reference(row):
    data, _ = _catalog()
    category = {'GPU': 'gpu', 'CPU': 'cpu'}.get(row['category'], row['category'])
    source, product_id = row['source'], row.get('external_product_id')
    if match_offer(data, category, source, product_id, row['title'], row.get('brand'), row.get('vendor_code')):
        return {'id': data['offers'][f'{source}:{product_id}']['fact'], 'version': data['version']}
    return None


def referenced_fact(reference, category):
    data, _ = _catalog()
    if not isinstance(reference, dict) or reference.get('version') != data['version']:
        return None
    fact = data['facts'].get(reference.get('id'))
    return fact if fact and fact['category'] == category else None


def provenance(fact):
    return {key: fact[key] for key in ('brand', 'model', 'source_url', 'checked_on', 'evidence_level')} | {
        'version': snapshot_version(), 'conditions': fact.get('note'),
    }
