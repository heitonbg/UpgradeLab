"""Standalone staging-file integrity checks; not an UpgradeLab integration test."""
import json
from pathlib import Path
from collections import Counter
p=Path(__file__).with_name('hardware_specs_2026-12-07.json')
d=json.loads(p.read_text(encoding='utf-8')); offers=d['offers']; facts=d['manufacturer_facts']; s=d['summary']
assert len(offers)==s['offers']==len({o['offer_key'] for o in offers})
assert len(facts)==s['official_model_facts']
assert sum(bool(o['official_fact_ids']) for o in offers)==s['offers_with_official_facts']
assert dict(Counter(o['status'] for o in offers))==s['by_status']
for o in offers:
    assert o['category'] in d['required_fields_by_category']
    assert len(o['official_fact_ids'])<=1
    expected={}
    for i in o['official_fact_ids']:
        f=facts[i]; assert f['category']==o['category']; assert f['source_url'].startswith('https://')
        expected.update({k:v for k,v in f['values'].items() if v is not None})
    assert expected==o['verified_fields']
    assert set(o['missing_verified_fields'])==set(d['required_fields_by_category'][o['category']])-set(expected)
    for key,value in expected.items():
        if key.endswith('_mm') and isinstance(value,(int,float)): assert 0<value<3000,(key,value,o['offer_key'])
    if o['status']=='partial_official': assert expected
    if o['status']!='partial_official': assert not expected
    assert 'compatible' not in o['status']
byid={o['offer_key']:o for o in offers}
case=byid['regard:719813']['verified_fields']; cooler=byid['regard:654703']['verified_fields']; gpu=byid['regard:769916']['verified_fields']
assert case['max_cpu_cooler_height_mm']==140<cooler['height_mm']==150
assert gpu['length_mm']==200<=case['max_gpu_length_mm']==240
assert facts['ex_baa-308m']['values']['max_cpu_cooler_height_mm']==140<facts['arctic_freezer36_black']['values']['height_mm']==159
assert facts['palit_5080_gamingpro_oc_v1']['values']['length_mm']>240
assert facts['ex_baa-403']['values']['max_gpu_length_mm']==250
assert facts['dc_cc560_argb_v3']['values']['max_cpu_cooler_height_mm']==165
assert not byid['regard:1057734']['verified_fields'].get('vrm_power_design')
print(f'OK: {len(offers)} offer records; {len(facts)} manufacturer fact groups; {s["offers_with_official_facts"]} mapped offers. Structure and fixture facts checked; not full compatibility certification.')
