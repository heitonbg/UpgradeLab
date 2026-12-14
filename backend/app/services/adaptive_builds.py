"""Try complete compatible platforms and redistribute budget before giving up."""
import math
from fastapi import HTTPException
from app.services.automatic_builds import assemble_auto, board_matches, memory_matches, memory_candidates
from app.services.offers import assembly_hardware, available_offers


def label_strategy_choice(roles, strategy, candidate):
    """Keep strategy labels within the alternatives that add useful value."""
    eligible_roles = {'economy': {'economy'}, 'performance': {'performance_alternative', 'work'}}
    for index, (role, item) in enumerate(roles[1:], 1):
        if item is candidate and role in eligible_roles[strategy]:
            roles[index] = (strategy, item)
            break


def platform_candidates(payload):
    automatic_socket = payload.socket == "AUTO"
    if automatic_socket:
        configurations = [("AM4", "DDR4"), ("LGA1700", "DDR4"),
                          ("LGA1700", "DDR5"), ("LGA1200", "DDR4"),
                          ("AM5", "DDR5"), ("LGA1851", "DDR5")]
        if payload.budget <= 40000:
            configurations.append(("LGA1151", "DDR4"))
        if payload.ram_type != "AUTO":
            configurations = [pair for pair in configurations if pair[1] == payload.ram_type]
    elif payload.ram_type == "AUTO":
        from app.services.builds import SOCKET_MEMORY
        configurations = [(payload.socket, ram_type)
                          for ram_type in SOCKET_MEMORY.get(payload.socket, ())]
    else:
        configurations = [(payload.socket, payload.ram_type)]
        if payload.allow_platform_change and payload.selected_cpu_id is None:
            configurations += [("AM4", "DDR4"), ("LGA1700", "DDR4"),
                               ("LGA1200", "DDR4"), ("AM5", "DDR5"),
                               ("LGA1851", "DDR5")]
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


def solve_profiles(payload, db, allowed_offer_ids, preferred_source=None, observed=False, *,
                   inventory_rows=None, search_diagnostics=None):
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
    hardware_rows = assembly_hardware(db)
    hardware = {item.id:item for item in hardware_rows}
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
    from app.services.assembly_value import ROLE_TITLES, task_profile, value_choices

    tasks = task_profile(payload)
    price_maps = {}
    if payload.selection_policy == "target_fps" or tasks['work']:
        from app.services.adaptive_fps import compare_adaptive_results

        candidates = []
        diagnostics = search_diagnostics if search_diagnostics is not None else []
        for profile in profiles:
            try:
                result = assemble_auto(profile, db, allowed_offer_ids=allowed_offer_ids,
                                       preferred_source=preferred_source, flexible=True, observed=observed,
                                       inventory_rows=eligible, search_diagnostics=diagnostics,
                                       hardware_rows=hardware_rows, price_maps=price_maps, tasks=tasks)
            except HTTPException as error:
                if error.status_code != 400:
                    raise
                last_error = error
                continue
            changes = []
            if profile.socket != payload.socket or profile.ram_type != payload.ram_type:
                changes.append(f"Подобрана платформа {profile.socket} / {profile.ram_type}.")
            for variant in (result.get('alternatives') or [result]):
                item = {key: value for key, value in variant.items() if key != 'alternatives'}
                item.update(selection_changes=changes, preferred_source=preferred_source)
                candidates.append(item)
        if not candidates:
            raise last_error

        discrete = [item for item in candidates if not item.get('integrated_graphics')]
        integrated = [item for item in candidates if item.get('integrated_graphics')]
        if integrated and (tasks['office'] or not discrete and payload.workload == 'gaming'):
            primary = min(integrated, key=lambda item: (
                not item.get('display_output_confirmed'), item['total_price']))
            if tasks['office'] and payload.objective != 'economy':
                mark = office_rank(primary)[0]
                stronger = [item for item in integrated
                            if item.get('display_output_confirmed') == primary.get('display_output_confirmed')
                            and item['total_price'] <= primary['total_price'] * 1.35
                            and office_rank(item)[0] >= mark * 1.25]
                primary = max(stronger, key=office_rank, default=primary)
            return {**primary, 'alternatives': [],
                    'solver_diagnostics': {'profiles': diagnostics, 'global_optimum_proven': False}}

        cohorts = []
        for item in discrete:
            predictions = item.get('_selection_forecasts')
            if not predictions or item.get('fps') is None:
                continue
            for reference, group in cohorts:
                if all(compare_adaptive_results(left, right)['gain_fps'] is not None
                       for left, right in zip(reference, predictions)):
                    group.append(item)
                    break
            else:
                cohorts.append((predictions, [item]))
        # Rank portfolios within one evidence cohort. If a distinct cohort
        # can assess a goal the larger cohort misses, consider its result.
        def cohort_rank(entry):
            evidence, group = entry
            memory_fit = [item for item in group if (item.get('work_assessment') or {}).get('vram_requirement_met') is True]
            reached = [item['total_price'] for item in (memory_fit or group) if item['fps'] >= payload.target_fps]
            strongest_evidence = all(item.get('result_type') == 'measured_system_fps' for item in evidence)
            return (bool(memory_fit), bool(reached), -min(reached) if reached else len(memory_fit or group), strongest_evidence)

        ranked = (max(cohorts, key=cohort_rank)[1] if cohorts else
                  candidates if payload.workload == 'cpu_work' else discrete)
        if payload.workload == 'cpu_work' and tasks['containers'] and integrated:
            def has_integrated_peer(item):
                assessment = item.get('work_assessment') or {}
                if item.get('integrated_graphics') or not assessment:
                    return False
                for peer in integrated:
                    work = peer.get('work_assessment') or {}
                    if (work and peer['total_price'] <= 1.05 * item['total_price']
                            and work['score'] >= .97 * assessment['score']
                            and work['ram_gb'] >= assessment['ram_gb']
                            and work['storage_gb'] >= .96 * assessment['storage_gb']):
                        return True
                return False

            ranked = [item for item in ranked if not has_integrated_peer(item)]
        roles = value_choices(ranked, payload.target_fps, cost=lambda item: item['total_price'],
                              fps=lambda item: item['fps'] if cohorts else None,
                              socket=lambda item: item['actual_config']['socket'],
                              fit=lambda item: (item.get('work_assessment') or {}).get('score'),
                              objective=payload.objective, unlimited=payload._unlimited_selection,
                              work_only=payload.workload == 'cpu_work',
                              resources=lambda item: item.get('_selection_resources') or {})
        if payload.objective == 'balanced' and roles:
            for strategy in ('economy', 'performance'):
                candidate = value_choices(
                    ranked, payload.target_fps, cost=lambda item: item['total_price'],
                    fps=lambda item: item['fps'] if cohorts else None,
                    socket=lambda item: item['actual_config']['socket'],
                    fit=lambda item: (item.get('work_assessment') or {}).get('score'),
                    objective=strategy, unlimited=payload._unlimited_selection,
                    work_only=payload.workload == 'cpu_work',
                    resources=lambda item: item.get('_selection_resources') or {})
                if candidate:
                    label_strategy_choice(roles, strategy, candidate[0][1])
            roles[1:] = sorted(roles[1:], key=lambda entry: entry[0] != 'economy')
        if not roles:
            raise last_error
        primary = roles[0][1]
        if (tasks['heavy_containers'] and payload.objective == 'balanced'
                and primary.get('integrated_graphics') and primary['actual_config']['ram_capacity_gb'] < 64):
            def non_memory(item):
                return [(p['type'], p.get('offer_id'), p['name']) for p in item['parts'] if p['type'] != 'memory']
            upgrade = next((v for v in ranked if v.get('integrated_graphics')
                            and v['actual_config']['ram_capacity_gb'] >= 64
                            and non_memory(v) == non_memory(primary)), None)
            if upgrade and all(item is not upgrade for _, item in roles):
                roles.append(('work', upgrade))
        if (payload.budget >= 150_000 and primary['actual_config']['socket'] == 'AM4'
                and not primary.get('integrated_graphics')):
            work_score = (primary.get('work_assessment') or {}).get('score', 0)
            comparable_platforms = [
                item for item in ranked if item['actual_config']['socket'] in ('AM5', 'LGA1700', 'LGA1851')
                and (item.get('work_assessment') or {}).get('score', 0) >= work_score - .025
                and (not cohorts or item['fps'] >= primary['fps'] - max(2, primary['fps'] * .05))
                and (primary.get('work_assessment') or {}).get('vram_requirement_met')
                == (item.get('work_assessment') or {}).get('vram_requirement_met')
            ]
            alternative_cost = min((item['total_price'] for item in comparable_platforms), default=None)
            if alternative_cost is not None and alternative_cost >= primary['total_price'] * 1.06:
                savings = f"{alternative_cost - primary['total_price']:,}".replace(',', ' ')
                primary['compatibility_notes'] = [
                    *primary.get('compatibility_notes', []),
                    f'AM4 экономит {savings} ₽ относительно ближайшего варианта на другой платформе с сопоставимой оценкой задач.',
                ]
        if cohorts:
            comparable = [item for item in ranked if (item.get('work_assessment') or {}).get('vram_requirement_met') is True]
            peak = max(comparable or ranked, key=lambda item: (item['fps'], -item['total_price']))
            primary['best_comparable_fps'] = peak['fps']
            primary['best_comparable_price'] = peak['total_price']
            # Keep the actual performance ceiling available for an unlimited
            # request when it crosses a material threshold, with its price.
            relative_gain = (peak['fps'] - primary['fps']) / primary['fps'] if primary['fps'] > 0 else 0
            price_ratio = peak['total_price'] / primary['total_price']
            if (payload._unlimited_selection and peak['fps'] >= primary['fps'] + 3
                    and relative_gain >= max(.15, .20 * math.log(price_ratio))
                    and all(item is not peak for _, item in roles)):
                roles = [*roles[:2], ('maximum', peak)]
        selected = []
        for index, (role, item) in enumerate(roles):
            if index == 0 and payload.objective == 'balanced':
                role = 'balanced'
            item.update(variant_key='recommended' if index == 0 else f'alternative-{index}',
                        build_role=role, selection_outcome=role)
            if index or not item.get('integrated_graphics'):
                item['title'] = ROLE_TITLES[role]
            if role == 'future':
                item['title'] += f" · {item['actual_config']['socket']}"
            if index:
                item['price_difference_rub'] = item['total_price'] - primary['total_price']
                if cohorts:
                    item['fps_difference'] = round(item['fps'] - primary['fps'])
            selected.append(item)
        primary['alternatives'] = selected[1:]
        primary['solver_diagnostics'] = {
            **(primary.get('solver_diagnostics') or {}), 'profiles': diagnostics, 'evidence_cohorts': len(cohorts),
            'global_optimum_proven': False,
        }
        return primary

    for flexible in (False, True):
        candidates = []
        for profile in profiles:
            try:
                result = assemble_auto(profile,db,allowed_offer_ids=allowed_offer_ids,
                                       preferred_source=preferred_source,flexible=flexible,observed=observed,
                                       inventory_rows=eligible, hardware_rows=hardware_rows,
                                       price_maps=price_maps, tasks=tasks)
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
