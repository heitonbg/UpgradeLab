"""Try complete compatible platforms and redistribute budget before giving up."""
from fastapi import HTTPException
from sqlalchemy import select
from app.db.models import Hardware
from app.services.automatic_builds import assemble_auto, board_matches, memory_matches, memory_candidates
from app.services.offers import available_offers


def platform_candidates(payload):
    automatic_socket = payload.socket == "AUTO"
    if automatic_socket:
        configurations = [("AM4", "DDR4"), ("LGA1700", "DDR4"),
                          ("LGA1700", "DDR5"), ("LGA1200", "DDR4"),
                          ("AM5", "DDR5")]
        if payload.budget <= 40000:
            configurations.append(("LGA1151", "DDR4"))
        if payload.ram_type != "AUTO":
            configurations = [pair for pair in configurations if pair[1] == payload.ram_type]
    elif payload.ram_type == "AUTO":
        configurations = [(payload.socket, "DDR4"), (payload.socket, "DDR5")]
    else:
        configurations = [(payload.socket, payload.ram_type)]
        if payload.allow_platform_change and payload.selected_cpu_id is None:
            configurations += [("AM4", "DDR4"), ("LGA1700", "DDR4"),
                               ("LGA1200", "DDR4"), ("AM5", "DDR5")]
            if payload.budget <= 40000:
                configurations.append(("LGA1151", "DDR4"))
        if payload.selection_policy == "target_fps":
            if payload.allow_platform_change and payload.selected_cpu_id is None and payload.ram_type == "DDR5":
                configurations += [("AM5", "DDR5"), ("LGA1700", "DDR5")]
            configurations = [pair for pair in configurations if pair[1] == payload.ram_type]
    return [payload.model_copy(update={"socket": socket, "ram_type": ram})
            for socket, ram in dict.fromkeys(configurations)]


def _target_build_frontier(options, target_fps):
    """Keep only useful price/FPS trade-offs, preferring the stronger build on ties.

    Platform diversity is useful only when the alternative is not strictly worse
    on both total cost and predicted FPS. In particular, a different socket must
    not make an expensive, slower PC look like a meaningful recommendation.
    """
    from app.services.target_selection import target_result_rank

    comparable = [item for item in options
                  if isinstance(item.get("total_price"), (int, float))
                  and isinstance(item.get("fps"), (int, float))]
    if not comparable:
        return []

    # Collapse exact cost/FPS ties deterministically. The ranking uses the same
    # objective policy as the rest of the builder (including CPU/GPU marks).
    tied = {}
    for item in comparable:
        key = (item["total_price"], item["fps"])
        previous = tied.get(key)
        if previous is None or target_result_rank(item, target_fps) > target_result_rank(previous, target_fps):
            tied[key] = item

    ordered = sorted(tied.values(), key=lambda item: (
        item["total_price"], -item["fps"], repr(item.get("_profile_identity"))))
    frontier = []
    best_fps = float("-inf")
    for item in ordered:
        if item["fps"] > best_fps:
            frontier.append(item)
            best_fps = item["fps"]
    return frontier


def solve_profiles(payload, db, allowed_offer_ids, preferred_source=None, observed=False, *, inventory_rows=None):
    last_error = HTTPException(400,'Нужно найти совместимый комплект CPU, платы и памяти либо более доступные детали для полной сборки.')
    if not allowed_offer_ids:
        raise last_error
    inventory_rows = (available_offers(db, payload.price_sources, include_unavailable=observed)
                      if inventory_rows is None else inventory_rows)
    eligible = [row for row in inventory_rows if row.id in allowed_offer_ids]
    cpu_ids = {row.hardware_id for row in eligible if row.category == 'CPU'}
    boards = [row for row in eligible if row.category == 'motherboard']
    memories = [candidate for row in eligible if row.category == 'memory'
                for candidate in memory_candidates([row])]
    if not cpu_ids or not boards or not memories:
        raise last_error
    hardware = {item.id:item for item in db.scalars(select(Hardware))}
    sockets = {hardware[cpu_id].socket for cpu_id in cpu_ids if cpu_id in hardware}
    profiles = [profile for profile in platform_candidates(payload)
                if profile.socket in sockets
                and any(board_matches(board, profile) for board in boards)
                and any(memory_matches(memory, profile) for memory in memories)]
    if not profiles:
        raise last_error
    from app.services.assembly_policy import prefer_office_build
    office_first = prefer_office_build(payload)

    def office_rank(result):
        cpu = next(part for part in result['parts'] if part['type'] == 'CPU')
        return (hardware[cpu['id']].raw_score if payload.objective != 'economy' else 0,
                -result['total_price'])

    all_candidates=[]
    def rank(result):
        if office_first and result.get('integrated_graphics'):
            return (1, office_rank(result))
        if payload.workload=='gaming' and payload.selection_policy=='target_fps':
            from app.services.target_selection import target_result_rank
            return (0, target_result_rank(result,payload.target_fps))
        return (0, (result.get('preferred_parts_count',0) if preferred_source else 0,
                (-result['total_price'] if payload.objective=='economy' else result.get('selection_score',result['fps'])),-result['total_price'],result['actual_config']['socket']==payload.socket))
    if payload.workload == "gaming" and payload.selection_policy == "target_fps":
        platform_variants = []
        for profile in profiles:
            try:
                result = assemble_auto(profile, db, allowed_offer_ids=allowed_offer_ids,
                                       preferred_source=None, flexible=True, observed=observed, inventory_rows=eligible)
            except HTTPException as error:
                if error.status_code != 400:
                    raise
                last_error = error
                continue
            changes = []
            if profile.socket != payload.socket or profile.ram_type != payload.ram_type:
                changes.append(
                    f"Подобрана совместимая платформа {profile.socket} / {profile.ram_type}; "
                    "CPU, материнская плата и комплект памяти показаны вместе.")
            changes.append("Бюджет распределён между всеми деталями; целевой FPS остаётся прогнозом модели.")
            for variant in [result, *result.get("alternatives", [])]:
                item = dict(variant)
                item.pop("alternatives", None)
                item["selection_changes"] = list(dict.fromkeys([*item.get("selection_changes", []), *changes]))
                item["compatibility_notes"] = list(dict.fromkeys([*item.get("compatibility_notes", []), *changes]))
                item["preferred_source"] = None
                item["selection_policy"] = "target_fps"
                parts = item.get("parts", [])
                cpu = next((part for part in parts if part.get("type") == "CPU"), {})
                gpu = next((part for part in parts if part.get("type") == "GPU"), {})
                board = next((part for part in parts if part.get("type") == "motherboard"), {})
                memory = next((part for part in parts if part.get("type") == "memory"), {})
                item["_profile_identity"] = (item.get("actual_config", {}).get("socket"), cpu.get("id"),
                    gpu.get("id"), board.get("offer_id"), memory.get("offer_id"))
                item["_profile_socket"] = profile.socket
                platform_variants.append(item)
        if platform_variants:
            offices = [item for item in platform_variants if item.get('integrated_graphics')] if office_first else []
            if offices:
                choice = max(offices, key=office_rank)
                choice.pop('_profile_identity', None)
                choice.pop('_profile_socket', None)
                return {**choice, 'alternatives': []}
            from app.services.target_selection import balanced_build_choice, target_result_rank
            # Preserve AM5 and economy candidates until the role selection.
            platform_variants.sort(
                key=lambda item: target_result_rank(item, payload.target_fps), reverse=True)
            # Rank by the same displayed FPS used by value_first; fps_result may differ.
            if payload.objective == 'balanced':
                platform_variants.sort(key=lambda item: (item.get('fps') is not None, item.get('fps') or 0, -item['total_price']), reverse=True)
            primary = (balanced_build_choice(platform_variants, payload.target_fps,
                        fps=lambda item: item.get('fps'), cost=lambda item: item['total_price'],
                        cpu_mark=lambda item: (item.get('hardware_metrics') or {}).get('cpu_passmark'),
                        gpu_id=lambda item: item['_profile_identity'][2])
                       if payload.objective == 'balanced' else platform_variants[0])
            if payload.objective == 'performance' and primary.get('fps') is not None:
                def cpu_gpu(item):
                    parts=item.get('parts',[])
                    return (next((p.get('id') for p in parts if p.get('type')=='CPU'),None),
                            next((p.get('id') for p in parts if p.get('type')=='GPU'),None))
                old_cpu,old_gpu=cpu_gpu(primary)
                upgrades=[item for item in platform_variants
                    if cpu_gpu(item)[1]==old_gpu and item['_profile_socket']==primary['_profile_socket']
                    and item.get('fps') is not None and item['fps']>=primary['fps']
                    and item['total_price']<=payload.budget
                    and cpu_gpu(item)[0] in hardware]
                if old_cpu in hardware and upgrades:
                    primary=max([primary,*upgrades],key=lambda item:(hardware[cpu_gpu(item)[0]].raw_score,item.get('fps',0),-item['total_price']))
            primary_identity, primary_socket = primary["_profile_identity"], primary["_profile_socket"]
            remaining = [item for item in platform_variants if item["_profile_identity"] != primary_identity]
            # Avoid near-identical prices for builds with substantially worse gaming FPS.
            if primary.get('fps') is not None and primary['fps'] > 0:
                remaining = [item for item in remaining if item.get('fps') is None
                             or item['fps'] >= primary['fps'] * 0.75
                             or item['total_price'] <= primary['total_price'] * 0.80]
            if payload.objective == 'performance':
                preferred_sockets = {item['_profile_socket'] for item in platform_variants
                                     if target_result_rank(item, payload.target_fps)[1] >= 3}
                remaining = [item for item in remaining if item['_profile_socket'] not in preferred_sockets
                             or target_result_rank(item, payload.target_fps)[1] >= 3]
            selected = [primary]
            other_platform = next((item for item in remaining
                                   if item["_profile_socket"] != primary_socket), None)
            if other_platform:
                selected.append(other_platform)
            best_fps = max((item for item in remaining if item not in selected),
                           key=lambda item: (item.get("fps") is not None, item.get("fps") or 0, -item.get("total_price", 0)),
                           default=None)
            if best_fps:
                selected.append(best_fps)
            for item in remaining:
                if len(selected) >= 3:
                    break
                if item not in selected:
                    selected.append(item)
            from app.services.target_selection import build_component_metrics, choose_build_roles
            roles = choose_build_roles(platform_variants, payload.target_fps,
                fps=lambda item: item.get('fps'), cost=lambda item: item.get('total_price'),
                socket=lambda item: item['_profile_socket'], identity=lambda item: item['_profile_identity'],
                components=build_component_metrics,
                gpu_score=lambda item: (item.get('hardware_metrics') or {}).get('gpu_g3d_mark'),
                primary_identity=primary['_profile_identity'])
            if roles:
                selected = [item for _, item in roles]
                primary = selected[0]
                primary_socket = primary['_profile_socket']
                for role, item in roles:
                    item['build_role'] = role
            primary["alternatives"] = []
            for item in selected[1:]:
                item["title"] = (f"Альтернативная платформа {item['_profile_socket']}"
                                 if item["_profile_socket"] != primary_socket else "Другой вариант сборки")
                item["summary"] = "Полная сборка с совместимыми CPU, платой, памятью и остальными деталями."
                primary["alternatives"].append(item)
            for item in selected:
                item.pop("_profile_identity", None)
                item.pop("_profile_socket", None)
            return primary

    target_search = payload.workload == 'gaming' and payload.selection_policy == 'target_fps'
    # The forecast pass already ran the same flexible solver for every profile.
    if target_search and preferred_source is None:
        raise last_error
    for flexible in ((True,) if target_search else (False, True)):
        candidates = []
        for profile in profiles:
            try:
                result = assemble_auto(profile,db,allowed_offer_ids=allowed_offer_ids,
                                       preferred_source=preferred_source,flexible=flexible,observed=observed,
                                       inventory_rows=eligible)
            except HTTPException as error:
                if error.status_code != 400:raise
                last_error=error
                continue
            changes=[]
            if profile.socket!=payload.socket or profile.ram_type!=payload.ram_type:
                changes.append(f'Платформа изменена с {payload.socket}/{payload.ram_type} на {profile.socket}/{profile.ram_type}: подобраны совместимые CPU, плата и память.')
            if flexible:
                changes.append('Бюджет перераспределён между деталями. CPU и GPU подбираются после учёта стоимости всего остального ПК.')
            for variant in [result,*result.get('alternatives',[])]:
                variant['selection_changes']=changes
                variant['preferred_source']=preferred_source
                if changes:
                    variant['compatibility_notes']=[*changes,*variant['compatibility_notes']]
            candidates.append(result)
        if candidates:
            all_candidates.extend(candidates)
            if not preferred_source or max(result.get('preferred_parts_count',0) for result in candidates)==8:
                return max(all_candidates,key=rank)
    if all_candidates:
        return max(all_candidates,key=rank)
    # A preferred quote can cost more than a non-preferred quote for the same
    # CPU/GPU. If that blocks every PC, retry the full budget with cheaper quotes.
    if preferred_source:
        result=solve_profiles(payload,db,allowed_offer_ids,preferred_source=None,observed=observed,inventory_rows=inventory_rows)
        for variant in [result,*result.get('alternatives',[])]:
            variant['preferred_source']=preferred_source
            variant['preferred_parts_count']=sum(part.get('price_source')=='Avito' for part in variant['parts'])
        return result
    raise last_error
