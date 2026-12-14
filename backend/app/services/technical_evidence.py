"""Tri-state, provenance-bearing hardware evidence; no lookalike PSU revisions."""
from app.services.selection_cache import memoized_check
import json,re
from pydantic import BaseModel,Field
from typing import Literal
class Slot(BaseModel):
    kind:Literal['M.2','SATA']
    interfaces:list[Literal['NVMe','SATA']]
    sizes:list[int]=Field(default_factory=list)
    available:int=Field(ge=0,le=16)
    sockets:list[str]=Field(default_factory=list)
    model_config={'extra':'forbid'}
class StorageSlots(BaseModel):
    applies_to:str=Field(min_length=2,max_length=300)
    slots:list[Slot]=Field(max_length=16)
    basis:str=Field(min_length=3,max_length=500)
    source_url:str=Field(min_length=3,max_length=1000)
    model_config={'extra':'forbid'}
class Connectors(BaseModel):
    applies_to:str=Field(min_length=2,max_length=300)
    atx24:bool
    eps_4plus4:int=Field(ge=0,le=8)
    pcie_6plus2:int=Field(ge=0,le=8)
    basis:str=Field(min_length=3,max_length=500)
    source_url:str=Field(min_length=3,max_length=1000)
    model_config={'extra':'forbid'}

def slots(board):
    try:
        evidence=StorageSlots.model_validate(json.loads(board.attributes).get('storage_slots'))
        return evidence if ' '.join(evidence.applies_to.casefold().split())==' '.join(board.name.casefold().split()) else None
    except (ValueError,TypeError):return None

@memoized_check
def storage_status(board,drive):
    from app.services.component_quality import quality_check
    from app.services.storage_compatibility import nvme_board_evidence
    quality=quality_check(drive)[0]
    if not quality:return {'status':'unknown','reason':'storage_model_unknown'}
    data=slots(board);interface=quality['interface'];size=2280 if interface=='NVMe' else None
    if data is None and 'storage_slots' in json.loads(board.attributes):return {'status':'unknown','reason':'invalid_storage_slot_evidence'}
    if data:
        candidates=[s for s in data.slots if interface in s.interfaces and (size is None or s.kind=='M.2' and size in s.sizes)]
        if not candidates:return {'status':'incompatible','reason':'storage_interface_or_size_mismatch'}
        if not any(s.available>0 for s in candidates):return {'status':'incompatible','reason':'no_free_storage_slot'}
        from app.services.builds import board_socket
        if not any(not s.sockets or board_socket(board.name) in s.sockets for s in candidates):return {'status':'incompatible','reason':'storage_platform_restriction'}
        return {'status':'compatible','reason':'documented_slot','evidence':data.model_dump()}
    raw=json.loads(board.attributes)
    if interface=='NVMe' and raw.get('nvme_2280') is False:return {'status':'incompatible','reason':'nvme_explicitly_unsupported'}
    if interface=='NVMe' and nvme_board_evidence(board):return {'status':'compatible','reason':'existing_reviewed_nvme_evidence'}
    return {'status':'unknown','reason':'storage_slot_evidence_missing'}

@memoized_check
def psu_status(offer, cpu=None, gpu=None, *, gpu_offer=None):
    from app.services.component_quality import quality_check
    from app.services.assembly_policy import psu_requirement
    from app.services.physical_fit import manufacturer_fit_spec

    required = psu_requirement(cpu, gpu, gpu_offer=gpu_offer) if cpu is not None and gpu is not None else None
    result = {'required_watts': required} if required is not None else {}
    quality, reason = quality_check(offer)
    if not quality:
        revision = bool(re.search(r'\b(?:V[2-9]|REV[. ]*[2-9])\b', offer.name, re.I))
        return {**result, 'status': 'unknown',
                'reason': 'psu_revision_unknown' if revision else 'psu_model_unknown', 'detail': reason}
    result['watts'] = quality['watts']
    if required is not None and quality['watts'] < required:
        return {**result, 'status': 'incompatible', 'reason': 'psu_insufficient_power'}

    from app.services.gpu_specs import card_specs
    card = card_specs(getattr(gpu_offer, 'name', ''))
    # MSI's A650BN specification lists two PCI-E 6+2 plugs and no native 16-pin.
    if quality['model'] == 'MSI MAG A650BN' and card.get('adapter_8pin_count', 0) > 2:
        return {**result, 'status': 'incompatible', 'reason': 'psu_connectors_insufficient'}
    attributes = json.loads(offer.attributes)
    try:
        connectors = Connectors.model_validate(attributes.get('power_connectors'))
    except (ValueError, TypeError):
        connectors = None
    gpu_fact = manufacturer_fit_spec(gpu_offer, 'gpu') if gpu_offer is not None else None
    gpu_connectors = (gpu_fact or {}).get('values', {}).get('power_connectors')
    if connectors is None and gpu_connectors:
        supply_fact = manufacturer_fit_spec(offer, 'psu')
        supply = (supply_fact or {}).get('values', {})
        pcie = gpu_connectors.get('pcie_8pin')
        if type(pcie) is int and type(supply.get('pcie_6plus2_count')) is int and supply['pcie_6plus2_count'] < pcie:
            return {**result, 'status': 'incompatible', 'reason': 'psu_connectors_insufficient'}
    if connectors is None:
        return {**result, 'status': 'unknown', 'reason': 'psu_connectors_unknown'}
    if ' '.join(connectors.applies_to.casefold().split()) != ' '.join(offer.name.casefold().split()):
        return {**result, 'status': 'unknown', 'reason': 'psu_connector_profile_model_mismatch'}
    if not connectors.atx24 or connectors.eps_4plus4 < 1:
        return {**result, 'status': 'incompatible', 'reason': 'psu_connectors_insufficient'}

    requirements = attributes.get('system_connector_requirements')
    if card.get('native_16pin') or gpu_connectors and '16pin' in gpu_connectors:
        return {**result, 'status': 'unknown', 'reason': 'gpu_16pin_cable_requires_check'}
    if gpu_connectors and 'pcie_8pin' in gpu_connectors:
        if connectors.pcie_6plus2 < gpu_connectors['pcie_8pin']:
            return {**result, 'status': 'incompatible', 'reason': 'psu_connectors_insufficient'}
    if not isinstance(requirements, dict) or not requirements.get('basis'):
        return {**result, 'status': 'unknown', 'reason': 'gpu_connector_requirements_unknown'}
    if gpu is not None and (requirements.get('gpu_model') != gpu.name
                            or requirements.get('gpu_vram') != getattr(gpu, 'vram', None)):
        return {**result, 'status': 'unknown', 'reason': 'gpu_connector_requirements_unknown'}
    pcie = requirements.get('pcie_6plus2')
    eps = requirements.get('eps_4plus4', 1)
    if type(pcie) is not int or pcie < 0 or type(eps) is not int or eps < 1:
        return {**result, 'status': 'unknown', 'reason': 'gpu_connector_requirements_unknown'}
    if connectors.pcie_6plus2 < pcie or connectors.eps_4plus4 < eps:
        return {**result, 'status': 'incompatible', 'reason': 'psu_connectors_insufficient'}
    return {**result, 'status': 'compatible', 'reason': 'documented_power_and_connectors',
            'evidence': connectors.model_dump()}
