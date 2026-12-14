"""Continue a PC search across stores; retain usable results when a store fails."""
import json
import time
from fastapi import HTTPException
from sqlalchemy import select
from app.core.config import settings
from app.db.models import Hardware
from app.schemas.offers import LABELS, SearchOffers
from app.services.assembly_policy import search_queries, part_limit, prefer_office_build
from app.services.automatic_builds import board_matches, display_output, memory_matches, memory_candidates, part, office_apu, legacy_entry_gpu
from app.services.search_budget import checkpoint
from app.services.selection_cache import read_offer_attributes
from app.services.assembly_value import task_profile
from app.services.adaptive_builds import platform_candidates, solve_profiles
from app.services.component_quality import quality_check
from app.services.gaming_selection import gaming_cases, roomy_cases
from app.services.offers import available_offers, fresh, search_offers as default_search, batch_search_offers
from app.services.price_verification import pending_build_prices, recent_check, verify_build_prices
from app.services.store_providers import search_url, source_blocked
from app.services.assembly_draft import draft_build, observed_rows, quote_evidence
from app.services.search_jobs import report_progress

SEARCH_SECONDS = 45
CATEGORIES = ('CPU', 'GPU', 'motherboard', 'memory', 'storage', 'psu', 'case', 'cooler')
PART_LABELS = dict(zip(CATEGORIES, ('Процессор', 'Видеокарта', 'Материнская плата',
                                  'Память', 'SSD', 'Блок питания', 'Корпус', 'Кулер')))
# Readable retail pages first; each failure moves the request to another shop.
STORE_ORDER = ('upgradelab', 'regard', 'kns', 'oldi', 'xcom', 'e2e4', 'compday', 'citilink', 'onlinetrade', 'nix',
               'dns', 'yandex', 'ozon', 'wb', 'avito')


def confirmed(row):
    if row.origin == 'feed':
        return fresh(row)
    check = read_offer_attributes(row.attributes).get('price_verification', {})
    return check.get('status') == 'verified' and fresh(row) and recent_check(check)


def queries_for(payload):
    profiles = platform_candidates(payload)
    seed_profile = profiles[0] if profiles else payload
    queries = search_queries(payload.budget, seed_profile.socket)
    boards = {
        'AM4': ['B450M', 'MSI B450M-A PRO MAX', 'ASRock B450M-HDV R4.0', 'MSI B550M PRO-VDH'],
        'AM5': ['MSI PRO B650M-B', 'ASRock A620M'],
    }
    def board_queries(profile):
        if profile.socket == 'LGA1700':
            return [f'Gigabyte H610M K {profile.ram_type}', f'MSI PRO H610M-E {profile.ram_type}',
                    f'Gigabyte B760M {profile.ram_type}', f'MSI PRO B760M {profile.ram_type}']
        if profile.socket == 'LGA1851':
            return ['ASUS PRIME B860M-A DDR5', 'MSI PRO B860M-A DDR5',
                    'ASUS PRIME Z890-P DDR5', 'Gigabyte B860M DDR5']
        return boards.get(profile.socket, []) + [f'материнская плата {profile.socket} {profile.ram_type}']
    queries['CPU'] = list(dict.fromkeys([query for index in range(8) for profile in profiles
        for query in search_queries(payload.budget,profile.socket)['CPU'][index:index+1]]))
    queries['motherboard'] = list(dict.fromkeys([query for index in range(4) for profile in profiles
        for query in board_queries(profile)[index:index+1]]))
    preferred = next((profile for profile in profiles if profile.socket == payload.socket
                      and profile.ram_type == payload.ram_type), None)
    if preferred:
        queries['motherboard'] = list(dict.fromkeys([*board_queries(preferred)[:2], *queries['motherboard']]))
    queries['memory'] = list(dict.fromkeys([query for ram in dict.fromkeys(profile.ram_type for profile in profiles)
        for query in [f'{ram} 2x{payload.ram_capacity_gb//2}GB KIT',
                      f'{ram} 2x{payload.ram_capacity_gb//2}GB',
                      f'{ram} {payload.ram_capacity_gb}GB KIT',
                      f'{ram} {payload.ram_capacity_gb//2}GB']]))
    queries['case'] = {'any': ['корпус ATX', 'корпус Micro ATX'], 'gaming': ['DeepCool CC560', 'Montech X3 Mesh'],
                       'minimal': ['DeepCool CH510', 'Montech AIR 100'],
                       'budget': ['корпус ATX', 'DeepCool CC560']}[payload.case_style]
    return {category: queries[category] for category in CATEGORIES}


def inventory(payload, db, excluded, observed=False, *, for_reference=False):
    from app.services.builds import desktop_gpu
    hardware = {item.id: item for item in db.scalars(select(Hardware))}
    pool = {category: [] for category in CATEGORIES}
    profiles = platform_candidates(payload)
    sockets = {profile.socket for profile in profiles}
    for index, row in enumerate(available_offers(db, payload.price_sources,include_unavailable=observed)):
        if index % 256 == 0:
            checkpoint()
        if row.id in excluded or row.category not in pool:
            continue
        if row.category in ('CPU', 'GPU'):
            hw = hardware.get(row.hardware_id)
            if not hw or row.category == 'CPU' and hw.socket not in sockets:
                continue
            if row.category == 'GPU' and not desktop_gpu(hw.name):
                continue
        else:
            if not for_reference and row.price_rub > payload.budget:
                continue
            if row.category in ('storage', 'psu', 'cooler'):
                quality = next((evidence for socket in sockets
                                if (evidence := quality_check(row, socket)[0])), None)
                if quality is None or (row.category == 'storage'
                                       and quality['capacity_gb'] < (payload.minimum_storage_gb or 0)):
                    continue
            if row.category == 'motherboard' and not any(board_matches(row, profile) for profile in profiles):
                continue
            if row.category == 'memory' and not any(memory_matches(candidate, profile)
                                                    for candidate in memory_candidates([row]) for profile in profiles):
                continue
            if row.category == 'case' and not gaming_cases(
                    [row], max(payload.budget, row.price_rub) if for_reference else payload.budget,
                    payload.case_style, flexible=True, whole_budget=payload.selection_policy == 'target_fps'):
                continue
        pool[row.category].append(row)
    if for_reference or payload.selection_policy == 'target_fps' or payload.purpose != 'gaming':
        return pool
    from app.services.partial_budget import planning_reserves
    reserves = planning_reserves(pool, payload.budget,
        {profile.ram_type for profile in profiles}, payload.ram_capacity_gb)
    for category in ('CPU', 'GPU'):
        limit = payload.budget
        if payload.geo_mode != 'local':
            limit -= sum(value for key, value in reserves.items() if key != category)
        pool[category] = [row for row in pool[category] if row.price_rub <= limit]
    return pool


def assemble_resilient(payload, db, search):
    browser_enabled = settings.offers_browser_enabled
    started=time.monotonic()
    deadline = started + SEARCH_SECONDS
    http_deadline = deadline - min(16, SEARCH_SECONDS / 3)
    phase_deadline=deadline
    profile_diagnostics = []
    selected = list(dict.fromkeys(payload.price_sources or LABELS))
    # The official Regard XLSX and UpgradeLab marketplace are local inventory
    # sources. When the user explicitly selects only these two, return the
    # honest preliminary draft directly instead of spending the live-search
    # deadline probing unrelated stores or rechecking the same unconfirmed data.
    from app.core.stores import PUBLIC_CATALOG_SOURCES
    public_local = payload.catalog_only and selected and set(selected) <= set(PUBLIC_CATALOG_SOURCES)
    legacy_local = selected and set(selected) <= {'regard', 'upgradelab'}
    without_confirmation = (public_local or legacy_local) and not any(
        confirmed(row) for row in available_offers(db, selected))
    if public_local or without_confirmation:
        local_draft = draft_build(payload, db, search_diagnostics=profile_diagnostics) if without_confirmation else None
        if local_draft:
            return {**local_draft, 'status': 'draft', 'purchase_ready': False,
                    'prices_confirmed': False,
                    'search_report': {'selected_sources': selected, 'searched_sources': selected,
                                      'additional_sources': [], 'rejected_offers': 0,
                                      'sources': [], 'preferred_source': None, 'elapsed_seconds': 0}}
        # With only local sources selected, missing categories are a useful
        # partial result; there is no external store search to wait for.
        deadline = started
        http_deadline = started
        phase_deadline = started
    preferred = 'avito' if 'avito' in selected else None
    # If Avito was selected, its outage must not prevent a complete search on
    # the other configured stores. The user's explicit request is to keep
    # trying alternatives when a marketplace cannot provide offers.
    allow_fallback = not public_local and (payload.allow_store_fallback or preferred == 'avito')
    active = ['avito'] if preferred and payload.selected_cpu_id is None else list(selected)
    excluded, attempted, statuses = set(), set(), {}
    queries = queries_for(payload)
    last_reason = 'Пока не найден полный совместимый комплект в бюджете.'
    verification_batches = 0
    failed_http,failed_browser=set(),set()
    failure_counts={}

    def request_payload():
        return payload.model_copy(update={'price_sources': list(active)})

    def report():
        return {'selected_sources': selected, 'searched_sources': list(active),
                'additional_sources': [source for source in active if source not in selected],
                'rejected_offers': len(excluded), 'sources': list(statuses.values()),'preferred_source':preferred,
                'elapsed_seconds':round(time.monotonic()-started)}

    def finish(result,mode='complete'):
        data = {**report(),'selection_changes':result.get('selection_changes',[]),
                'preferred_parts_count':result.get('preferred_parts_count',0),
                'actual_config':result.get('actual_config'),'result_mode':mode,
                'price_note':result.get('price_note')}
        for variant in result.get('alternatives', []):
            variant['search_report'] = data
            variant['status'] = mode
        return {**result, 'status': mode, 'search_report': data,'purchase_ready':mode=='complete'}

    def settle(batches=1):
        nonlocal verification_batches, last_reason
        for attempt in range(batches + 1):
            rows = [row for row in available_offers(db, active) if row.id not in excluded]
            checked_ids = {row.id for row in rows if confirmed(row)}
            try:
                # A ready PC must survive an unavailable alternative or a cheaper
                # unverified ad. Rebuild alternatives from confirmed quotes only.
                return solve_profiles(request_payload(), db, allowed_offer_ids=checked_ids, preferred_source=preferred,
                                      inventory_rows=rows, search_diagnostics=profile_diagnostics)
            except HTTPException as error:
                if error.status_code != 400:
                    raise
                last_reason = str(error.detail)
            if attempt == batches or time.monotonic() >= phase_deadline or verification_batches >= 8:
                return None
            try:
                candidate = solve_profiles(request_payload(), db, allowed_offer_ids={row.id for row in rows}, preferred_source=preferred, inventory_rows=rows)
            except HTTPException as error:
                if error.status_code != 400:
                    raise
                last_reason = str(error.detail)
                return None
            # Verify one complete option first. Extra cards cannot prevent a
            # working recommended build from being returned.
            primary = {'parts': candidate['parts']}
            pending = pending_build_prices(db, primary)
            if not pending:
                return candidate
            verify_build_prices(db, primary, browser_sources={'avito'} if preferred and settings.offers_browser_enabled
                                and 'avito' not in failed_browser else None,deadline=phase_deadline)
            verification_batches += 1
            excluded.update(row.id for row in pending if json.loads(row.attributes).get('price_verification',{}).get('status')=='unavailable')
        return None

    def record_sources(items, method):
        for item in items:
            statuses[(item['source'], method)] = item
            if item['status'] in ('unavailable', 'timeout'):
                source = item['source']
                failure_counts[source] = failure_counts.get(source, 0) + 1
                message = item.get('message', '').lower()
                denied = any(word in message for word in ('401', '403', '429', '439', 'captcha',
                    'запрет доступа', 'ограничила доступ', 'доступ ограничен'))
                # A query with no matching products says nothing about whether
                # a different category can be read from the same store.
                if method == 'http' and (denied or item['status'] == 'timeout' and failure_counts[source] >= 2):
                    failed_http.add(source)
                if method != 'http' and denied:
                    failed_browser.add(source)

    def lookup(category, query, sources, method='http'):
        feeds = json.loads(settings.offers_feed_urls)
        sources = [source for source in sources if (method!='http' or source not in failed_http and
                   (not source_blocked(source) or source in feeds)) and (method=='http' or source not in failed_browser)]
        sources.sort(key=lambda source: (source not in feeds, STORE_ORDER.index(source)))
        limit=min(phase_deadline,http_deadline if method=='http' else deadline)
        if not sources or time.monotonic() >= limit:
            return False
        report_progress(f'Ищем {PART_LABELS[category].lower()}: {query}')
        key = category, query, tuple(sources), method
        if key in attempted:
            return False
        attempted.add(key)
        try:
            request=SearchOffers(category=category, query=query[:160], sources=sources, method=method,city_id=payload.city_id,geo_mode=payload.geo_mode,max_price=payload.max_price,limit=payload.limit)
            request._deadline=limit
            response = search(db, request)
            record_sources((response or {}).get('sources', []), method)
        except (HTTPException, RuntimeError) as error:
            for source in sources:
                statuses[(source, method)] = {'source': source, 'label': LABELS[source],
                    'status': 'unavailable', 'method': method, 'message': str(getattr(error, 'detail', error))[:250]}
        return True

    result = settle(batches=0)
    if result:
        # A confirmed office PC cannot satisfy a gaming request. Check the
        # wider local inventory before accepting it as the only option.
        if public_local and result.get('gaming_fallback') and payload.selection_policy == 'target_fps':
            draft = draft_build(request_payload(), db, search_diagnostics=profile_diagnostics)
            if draft and not draft.get('integrated_graphics'):
                return finish(draft, mode='draft')
        return finish(result)

    # Keep the full request window: browser startup and an Avito challenge can
    # take longer than a direct HTTP request. Preliminary offers remain clearly
    # marked while live sources get their allotted attempt.
    # Avito has its own complete search phase before any ready retail PC can
    # short-circuit the request. Search other platforms and cheaper GPU/CPU
    # models here as well, not only replacements for a fixed shopping list.
    if preferred and payload.selected_cpu_id is None:
        # Give Chromium time to start and render at least one Avito search page,
        # while reserving the end of the request for alternative stores.
        preferred_deadline = min(deadline - 20, time.monotonic() + 6)
        phase_deadline=preferred_deadline
        for index in range(3):
            pool=inventory(request_payload(),db,excluded)
            for category in sorted(CATEGORIES,key=lambda category:bool(pool[category])):
                if index < len(queries[category]) and (index==0 or category in ('CPU','GPU','motherboard','memory','storage')):
                    lookup(category,queries[category][index],['avito'])
                    result=settle()
                    if result:return finish(result)
                if time.monotonic()>=preferred_deadline:break
            if time.monotonic()>=preferred_deadline:break
        if browser_enabled:
            failures=0
            pool=inventory(request_payload(),db,excluded)
            categories=sorted(CATEGORIES,key=lambda category:bool(pool[category]))
            for category in categories:
                if time.monotonic()>=preferred_deadline:break
                lookup(category,queries[category][0],['avito'],'browser')
                result=settle()
                if result:return finish(result)
                status=statuses.get(('avito','browser'),{})
                failures=failures+1 if status.get('status')=='unavailable' else 0
                if failures>=2:break

    phase_deadline=deadline
    active.extend(source for source in selected if source not in active)
    result = settle(batches=0)
    if result:
        return finish(result)

    # Obtain a first quote for every missing category before spending the whole
    # request on retries for one CPU/GPU. Network requests are concurrent, SQL
    # writes run on this request's thread. Explicit source restrictions apply.
    if search is default_search and time.monotonic() < http_deadline - 5:
        candidates = list(dict.fromkeys([*selected, *STORE_ORDER])) if allow_fallback else selected
        fast_sources = [source for source in STORE_ORDER if source in candidates and
                        source not in failed_http and not source_blocked(source)][:2]
        if fast_sources:
            active.extend(source for source in fast_sources if source not in active)
            result = settle(batches=0)
            if result:
                return finish(result)
            pool = inventory(request_payload(), db, excluded)
            ordered = [category for category in CATEGORIES if not pool[category]]
            if not ordered:
                ordered = ['CPU', 'GPU', 'motherboard', 'memory']
            batch_deadline = min(http_deadline - 5, time.monotonic() + 22)
            jobs = []
            for category, index in [(category, index) for index in range(2) for category in ordered]:
                if index >= len(queries[category]):
                    continue
                request = SearchOffers(category=category, query=queries[category][index][:160], sources=fast_sources,city_id=payload.city_id,geo_mode=payload.geo_mode,max_price=payload.max_price,limit=payload.limit)
                request._deadline = batch_deadline
                request._source_timeout = 4
                jobs.append(request)
                attempted.add((category, request.query, tuple(fast_sources), 'http'))
            for response in batch_search_offers(db, jobs):
                record_sources(response.get('sources', []), 'http')
            report_progress('Сопоставляем найденные детали, совместимость и общий бюджет')
            result = settle()
            if result:
                return finish(result)

    # Reuse a complete, freshly confirmed fallback before waiting on a blocked
    # preferred shop again. The user's fallback setting still controls expansion.
    all_sources = list(dict.fromkeys([*selected, *STORE_ORDER]))
    if allow_fallback and len(all_sources) > len(selected):
        fallback_rows = available_offers(db, all_sources)
        checked_ids = {row.id for row in fallback_rows if row.id not in excluded and confirmed(row)}
        try:
            ready = solve_profiles(payload.model_copy(update={'price_sources': all_sources}), db,
                                   allowed_offer_ids=checked_ids, preferred_source=preferred, inventory_rows=fallback_rows)
        except HTTPException as error:
            if error.status_code != 400:
                raise
        else:
            active[:] = all_sources
            return finish(ready)

    # Search selected stores first, then expand automatically instead of asking
    # the user to restart the same request with a different set of checkboxes.
    stages = [selected]
    other_stores = [source for source in STORE_ORDER if source not in selected]
    if allow_fallback and other_stores:
        stages.append(other_stores)
    for sources in stages:
        if time.monotonic() >= http_deadline:
            break
        active.extend(source for source in sources if source not in active)
        result = settle()
        if result:
            return finish(result)
        missing = inventory(request_payload(), db, excluded)
        ordered = sorted(CATEGORIES, key=lambda category: bool(missing[category]))
        for category in ordered:
            lookup(category, queries[category][0], sources)
            result = settle()
            if result:
                return finish(result)
            if time.monotonic() >= http_deadline:
                break
        if time.monotonic() >= http_deadline:
            break

    # Try other models too: switching only stores would keep looking for the
    # same unavailable SSD/cooler. Round-robin avoids spending the whole request
    # on one component or one brand.
    for index in range(1, max(map(len, queries.values()))):
        if time.monotonic() >= http_deadline:
            break
        pool = inventory(request_payload(), db, excluded)
        for category in sorted(CATEGORIES, key=lambda category: bool(pool[category])):
            if index < len(queries[category]):
                lookup(category, queries[category][index], active)
                result = settle()
                if result:
                    return finish(result)
            if time.monotonic() >= http_deadline:
                break
        if time.monotonic() >= http_deadline:
            break

    if allow_fallback:
        active.extend(source for source in other_stores if source not in active)
    if search is default_search and time.monotonic() < deadline-5:
        pool = inventory(request_payload(), db, excluded)
        missing = [category for category in CATEGORIES if not pool[category]]
        if missing:
            web_sources = list(dict.fromkeys((['avito'] if preferred else [])+
                [source for source in STORE_ORDER if source in active]))[:3]
            phase_deadline = min(deadline-4, time.monotonic()+10)
            lookup(missing[0], queries[missing[0]][0], web_sources, 'web')
            result = settle()
            if result:
                return finish(result)
            phase_deadline = deadline
    if browser_enabled and time.monotonic() < deadline:
        pool = inventory(request_payload(), db, excluded)
        missing = [category for category in CATEGORIES if not any(confirmed(row) for row in pool[category])]
        # Browser discovery reads product pages; search snippets are only links.
        browser_order = (['avito'] if preferred else []) + list(STORE_ORDER)
        browser_sources = list(dict.fromkeys(source for source in browser_order if source in active and source not in failed_browser))
        for index, source in enumerate(browser_sources):
            category = (missing or list(CATEGORIES))[index % len(missing or CATEGORIES)]
            lookup(category, queries[category][0], [source], 'browser')
            result = settle()
            if result:
                return finish(result)
            if time.monotonic() >= deadline:
                break

    # A local-only draft already searched the unchanged inventory above.
    # No store lookup or verification can add evidence between those attempts.
    if not (public_local and without_confirmation):
        result = settle(batches=0)
        if result:
            return finish(result)

        draft = draft_build(request_payload(), db, preferred_source=preferred, search_diagnostics=profile_diagnostics)
        if draft:
            return finish(draft, mode='draft')

    # An outage still has a useful response. These are individual offers, never
    # a claim that an incomplete or incompatible PC is ready to purchase.
    tasks = task_profile(payload)
    value_policy = payload.selection_policy == 'target_fps' or tasks['work']
    pool = inventory(request_payload(), db, set(), observed=True, for_reference=value_policy)
    observed_ids={row.id for row in observed_rows(db,active)}
    from app.services.partial_budget import partial_budget_plan
    from app.services.physical_fit import cooler_case_clearance
    budget_pool = {category: [row for row in pool[category] if row.id in observed_ids] for category in CATEGORIES}
    low_budget = prefer_office_build(payload)
    if low_budget:
        budget_pool['GPU'] = [row for row in budget_pool['GPU'] if not legacy_entry_gpu(row.name)]
    profiles = platform_candidates(payload)
    hardware = {item.id: item for item in db.scalars(select(Hardware))}
    if value_policy:
        for category, selected_hardware in (('CPU', payload.selected_cpu_id), ('GPU', payload.selected_gpu_id)):
            budget_pool[category] = [row for row in budget_pool[category] if
                (selected_hardware is None or row.hardware_id == selected_hardware)
                and (category != 'GPU' or selected_hardware is not None or not legacy_entry_gpu(row.name))]
        if payload.selected_case_offer_id is not None:
            budget_pool['case'] = [row for row in budget_pool['case'] if row.id == payload.selected_case_offer_id]
    if payload.workload == 'gaming' and payload.selected_case_offer_id is None:
        budget_pool['case'] = roomy_cases(budget_pool['case'])
    apu_plan = (tasks['office'] and payload.selected_gpu_id is None and any(
        row.hardware_id in hardware and office_apu(hardware[row.hardware_id])
        for row in budget_pool['CPU']))
    if apu_plan:
        budget_pool['CPU'] = [row for row in budget_pool['CPU'] if office_apu(hardware[row.hardware_id])]
        budget_pool['motherboard'] = [row for row in budget_pool['motherboard'] if display_output(row) is not False]
    required_categories = tuple(category for category in CATEGORIES if category != 'GPU' or not apu_plan)
    eligibility = {}
    for rows in budget_pool.values():
        for row in rows:
            memory_options = memory_candidates([row]) if row.category == 'memory' else ()
            eligibility[row.id] = {index for index, profile in enumerate(profiles) if (
                hardware.get(row.hardware_id) is not None and hardware[row.hardware_id].socket == profile.socket
                if row.category == 'CPU' else board_matches(row, profile)
                if row.category == 'motherboard' else any(memory_matches(candidate,profile)
                    for candidate in memory_options)
                if row.category == 'memory' else True)}
    city_only = payload.geo_mode == 'local' and payload.city_id is not None

    def partial_compatible(rows, candidate):
        common = set(range(len(profiles)))
        for row in [*rows, candidate]:
            common.intersection_update(eligibility[row.id])
        if not common:
            return False
        from app.services.automatic_builds import cpu_board_matches
        combined = {row.category: row for row in [*rows, candidate]}
        if value_policy:
            from app.services.assembly_policy import cooling_requirement, psu_requirement
            from app.services.physical_fit import physical_fit
            from app.services.technical_evidence import psu_status
            cpu_row, gpu_row = combined.get('CPU'), combined.get('GPU')
            cpu = hardware.get(cpu_row.hardware_id) if cpu_row else None
            gpu = hardware.get(gpu_row.hardware_id) if gpu_row else None
            supply, cooler = combined.get('psu'), combined.get('cooler')
            cooler_quality = quality_check(cooler, cpu.socket)[0] if cpu and cooler else None
            if cpu and cooler and (not cooler_quality or cooler_quality['cooling_class'] < cooling_requirement(cpu)):
                return False
            if cpu and gpu and supply and (quality_check(supply)[0]['watts'] < psu_requirement(cpu, gpu)
                                          or psu_status(supply, cpu, gpu)['status'] == 'incompatible'):
                return False
            if combined.get('case') and physical_fit(combined.get('motherboard'), gpu_row, combined['case'],
                                                    supply, cooler)['status'] == 'incompatible':
                return False
        if 'case' in combined and 'cooler' in combined:
            clearance = cooler_case_clearance(combined['case'], combined['cooler'])
            if clearance is not None and clearance < 0:
                return False
        if 'CPU' in combined and 'motherboard' in combined:
            if not cpu_board_matches(hardware[combined['CPU'].hardware_id], combined['motherboard'], for_new_pair=True):
                return False
        if 'motherboard' in combined and 'storage' in combined:
            from app.services.storage_compatibility import nvme_board_evidence
            quality = quality_check(combined['storage'])[0]
            if quality and quality.get('interface') == 'NVMe' and not nvme_board_evidence(combined['motherboard']):
                return False
        return True
    from app.services.fps_engine_v4 import supported_profile
    partial_profile = supported_profile(payload.game)

    def partial_rank(rows):
        pair={row.category:hardware.get(row.hardware_id) for row in rows if row.category in ('CPU','GPU')}
        if not pair.get('CPU') or not pair.get('GPU'):return (0,)
        from app.services.performance import estimate_fps
        cpu,gpu=pair['CPU'],pair['GPU']
        fps=estimate_fps(cpu.raw_score,gpu.raw_score,gpu.name,partial_profile,payload.mode,1.0,cpu.name)
        return (min(fps,payload.target_fps),)
    selected_rows, budget_plan = partial_budget_plan(budget_pool, payload.budget, preferred, partial_compatible,
        ranker=partial_rank if partial_profile and payload.workload=='gaming' and not value_policy else None,
        ram_types={profile.ram_type for profile in profiles}, ram_capacity_gb=payload.ram_capacity_gb,
        require_missing_reserves=not city_only, categories=required_categories, observed_only=value_policy)
    from app.services.offer_geography import delivery_reference_scope, offer_scope, filter_geography, geo_details
    delivery_payload = request_payload().model_copy(update={'geo_mode': 'delivery'})
    delivery_pool = {}
    office_plan = None
    office_references = {}
    if city_only:
        with delivery_reference_scope(request_payload()):
            delivery_pool = inventory(request_payload(), db, set(), observed=True, for_reference=True)
        if payload.workload == 'gaming' and payload.selected_case_offer_id is None:
            delivery_pool['case'] = roomy_cases(delivery_pool['case'])
        selected_gpu = next((row for row in selected_rows if row.category == 'GPU'), None)
        if payload.selected_gpu_id is None and (
                low_budget or selected_gpu is None or legacy_entry_gpu(selected_gpu.name)):
            local_rows = [row for row in selected_rows if row.category != 'GPU']
            local_categories = {row.category for row in local_rows}
            mixed = [*local_rows, *(row for category, rows in delivery_pool.items()
                                   if category not in local_categories for row in rows)]
            has_apu = any(row.category == 'CPU' and row.hardware_id in hardware
                          and office_apu(hardware[row.hardware_id]) for row in mixed)
            if has_apu:
                from app.services.planning_prices import inventory_scope
                try:
                    with delivery_reference_scope(request_payload()), inventory_scope(mixed):
                        candidate = solve_profiles(delivery_payload, db, {row.id for row in mixed},
                                                   observed=True, inventory_rows=mixed)
                except HTTPException as error:
                    if error.status_code != 400:
                        raise
                else:
                    if candidate.get('integrated_graphics'):
                        chosen_ids = {part.get('offer_id') for part in candidate['parts']}
                        chosen = {row.category: row for row in mixed if row.id in chosen_ids}
                        if set(chosen) == set(CATEGORIES) - {'GPU'}:
                            office_plan = candidate
                            selected_rows = [row for row in local_rows if row.id in chosen_ids]
                            office_references = {category: row for category, row in chosen.items()
                                                 if category not in local_categories}
                            subtotal = sum(row.price_rub for row in selected_rows)
                            budget_plan.update(known_parts_subtotal=subtotal,
                                               budget_remaining=payload.budget - subtotal)
    found = []
    for row in selected_rows:
        quality = next((evidence for index in eligibility[row.id]
                        if (evidence := quality_check(row, profiles[index].socket)[0])), None)
        found.append({**part(row, quality),**quote_evidence(row)})
    planned_categories = [category for category in required_categories if not office_plan or category != 'GPU']
    gaps = [category for category in planned_categories if not any(item['type'] == category for item in found)]
    platform_rows = [row for row in selected_rows if row.category in ('CPU', 'motherboard', 'memory')]
    compatible_profiles = [profile for index, profile in enumerate(profiles)
                           if all(index in eligibility[row.id] for row in platform_rows)]
    sockets = {profile.socket for profile in compatible_profiles}
    ram_types = {profile.ram_type for profile in compatible_profiles}
    socket = next(iter(sockets)) if len(sockets) == 1 else ''
    ram_type = next(iter(ram_types)) if len(ram_types) == 1 else ''
    missing_queries = {category: queries[category][0] for category in gaps}
    if socket or ram_type:
        platform_label = ' '.join(filter(None, (socket, ram_type)))
        if 'CPU' in gaps and payload.selected_cpu_id is None:
            missing_queries['CPU'] = f'Процессор {socket}' if socket else f'Процессор для платформы с {ram_type}'
        if 'motherboard' in gaps:
            missing_queries['motherboard'] = f'Материнская плата {platform_label}'
        if 'memory' in gaps and ram_type:
            missing_queries['memory'] = f'{ram_type} комплект {payload.ram_capacity_gb} ГБ'
    from app.services.partial_budget import planning_reserves
    from app.services.search_links import web_search_links
    reserves = (dict.fromkeys(CATEGORIES, 0) if value_policy else planning_reserves(
        budget_pool, payload.budget, {profile.ram_type for profile in profiles}, payload.ram_capacity_gb))
    allocations = {category: office_references[category].price_rub if office_plan else reserves[category]
                   for category in gaps}
    if allocations:
        total = sum(allocations.values())
        if total > budget_plan['budget_remaining']:
            allocations = {category: value * budget_plan['budget_remaining'] // total
                           for category, value in allocations.items()}
    budget_plan['category_budgets'] = allocations
    web_source = preferred or next(iter(active), 'avito')
    from app.services.assembly_diagnostics import missing_diagnostic
    raw_candidates={category:[] for category in CATEGORIES}
    with offer_scope(payload.model_copy(update={'geo_mode':'all','max_price':None,'condition':'any'})):
        raw_rows=observed_rows(db,active)
    for row in raw_rows:
        if row.category in raw_candidates:raw_candidates[row.category].append(row)
    planning_advice = {
        'CPU': 'Сверьте сокет и задачу; для игр оставьте бюджету видеокарты достаточный приоритет.',
        'GPU': 'Подбирайте видеокарту под игру и разрешение; игровой FPS остаётся ориентиром модели без совпадающих измерений.',
        'motherboard': 'Проверьте сокет выбранного CPU, тип памяти и форм-фактор корпуса.',
        'memory': 'Ищите комплект из двух модулей (например, 2×8 или 2×16 ГБ); одинаковая ёмкость отдельных планок не гарантирует комплект.',
        'storage': 'Сверьте интерфейс и формат накопителя со спецификацией платы.',
        'psu': 'Проверьте точную модель, мощность и разъёмы питания видеокарты.',
        'case': 'Проверьте длину видеокарты, высоту кулера и форм-фактор платы.',
        'cooler': 'Проверьте крепление под сокет и допустимую высоту кулера в корпусе.'}
    missing = [{'type': category, 'label': PART_LABELS[category], 'query': missing_queries.get(category, queries[category][0]),
                'planning_reserve_rub': allocations.get(category, 0),
                'planning_advice': planning_advice[category],
                'budget_limit': None if value_policy else allocations.get(category),
                **missing_diagnostic(category, raw_candidates[category], budget_pool[category],
                    budget_plan['budget_remaining'] if value_policy else allocations.get(category,0),
                    lambda row:partial_compatible(selected_rows,row),
                    board=next((r for r in selected_rows if r.category=='motherboard'),None)),
                'web_links': web_search_links(web_source, missing_queries.get(category, queries[category][0])),
                'links': [{'source': source, 'label': LABELS[source], 'url': search_url(source, missing_queries.get(category, queries[category][0]))}
                          for source in active]} for category in (gaps if office_plan or value_policy else gaps or CATEGORIES)]
    if city_only:
        from app.services.partial_budget import local_planning_reserve
        reference_rows = list(selected_rows)
        for gap in missing:
            category = gap['type']
            if office_plan:
                row = office_references[category]
                gap.update(query=row.name, blocking_reason='no_local_offers', observed_min_price=None,
                           links=[], web_links=[], delivery_reference_price_rub=row.price_rub,
                           delivery_cost_unknown=geo_details(row, delivery_payload)['delivery_cost_unknown'])
                if category == 'CPU':
                    gap['planning_advice'] = 'Встроенная графика подходит для учёбы и повседневной работы.'
                continue
            required_model = {'CPU': payload.selected_cpu_id, 'GPU': payload.selected_gpu_id}.get(category)
            if any((required_model is None or row.hardware_id == required_model)
                   and partial_compatible(selected_rows, row) for row in budget_pool[category]):
                continue
            gap.update(blocking_reason='no_local_offers', observed_min_price=None, links=[], web_links=[])
            candidates = []
            for row in delivery_pool[category]:
                hw = hardware.get(row.hardware_id)
                if category == 'CPU' and payload.selected_cpu_id is not None and row.hardware_id != payload.selected_cpu_id:
                    continue
                if category == 'GPU' and (
                        (payload.selected_gpu_id is not None and row.hardware_id != payload.selected_gpu_id)
                        or (low_budget and legacy_entry_gpu(row.name))):
                    continue
                memory_options = memory_candidates([row]) if category == 'memory' else ()
                eligibility[row.id] = {index for index, profile in enumerate(profiles) if (
                    hw is not None and hw.socket == profile.socket if category == 'CPU'
                    else board_matches(row, profile) if category == 'motherboard'
                    else any(memory_matches(kit, profile) for kit in memory_options) if category == 'memory'
                    else True)}
                if partial_compatible(reference_rows, row):
                    candidates.append(row)
            if not candidates:
                continue
            allocation = allocations.get(category, 0)
            affordable = [row for row in candidates if local_planning_reserve(row.price_rub, allocation) is not None]
            if affordable and category in ('CPU', 'GPU'):
                choice = max(affordable, key=lambda row: (hardware[row.hardware_id].raw_score, -row.price_rub))
            else:
                choice = min(affordable or candidates, key=lambda row: (row.price_rub, row.id))
            reference_rows.append(choice)
            gap.update(query=choice.name, delivery_reference_price_rub=choice.price_rub,
                       delivery_cost_unknown='_costed_delivery' not in json.loads(choice.attributes)
                       and geo_details(choice, payload.model_copy(update={'geo_mode': 'delivery'}))['delivery_cost_unknown'])
            if affordable:
                gap['planning_reserve_rub'] = allocations[category] = choice.price_rub

    for gap in missing:
        if gap.get('blocking_reason') == 'no_local_offers':
            continue
        raw = raw_candidates[gap['type']]
        if payload.geo_mode!='all' and raw and not filter_geography(raw,payload):
            gap['blocking_reason']='delivery_unknown' if payload.geo_mode=='delivery' else 'availability_unknown'
            gap['geography_filtered_count']=len(raw)
        if value_policy and raw and not budget_pool[gap['type']] and (
                payload.condition != 'any' and all(row.condition != payload.condition for row in raw)
                or payload.max_price is not None and all(row.price_rub > payload.max_price for row in raw)):
            gap['blocking_reason'] = 'filtered_by_request'
    budget_plan['reserved_for_missing'] = sum(allocations.values())
    budget_plan['unallocated_budget'] = max(0, budget_plan['budget_remaining'] - sum(allocations.values()))
    partial_report={**report(),'preferred_parts_count':sum(item['price_source']==LABELS.get(preferred) for item in found)}
    lower_bound = sum(min((row.price_rub for row in budget_pool[category]), default=0)
                      for category in required_categories)
    reasons = {gap['blocking_reason'] for gap in missing}
    if lower_bound > payload.budget:
        reason_code = 'insufficient_budget'
    elif any(entry['time_limit_reached'] or entry['cpu_candidates'] < entry['original_cpu_candidates']
             or entry['gpu_candidates'] < entry['original_gpu_candidates'] for entry in profile_diagnostics):
        reason_code = 'search_limited'
    elif reasons & {'no_local_offers', 'delivery_unknown', 'availability_unknown', 'filtered_by_request'}:
        reason_code = 'request_filters'
    elif 'no_offers' in reasons:
        reason_code = 'insufficient_offers'
    elif reasons & {'insufficient_characteristics', 'model_unconfirmed', 'quality_rejected'}:
        reason_code = 'insufficient_characteristics'
    else:
        reason_code = 'compatible_build_not_found'
    return {'scenario': 'build', 'status': 'partial', 'alternatives': [], 'parts': found,
            'budget_plan': budget_plan, 'integrated_graphics': bool(office_plan or apu_plan),
            'reason_code': reason_code,
            'solver_diagnostics': {'profiles': profile_diagnostics, 'global_optimum_proven': False},
            'gaming_fallback': bool(office_plan and office_plan.get('gaming_fallback')),
            'found_parts_count': len(found), 'missing_parts': missing, 'search_report': partial_report,
            'message': 'Площадки не дали завершить проверку цен. Ниже сохранены найденные предложения; их текущие цены и наличие требуют проверки.',
            'reason': last_reason,
            'note': 'Найденные предложения показаны отдельно. Их совместимость в составе полного ПК и итоговая стоимость ещё не подтверждены.'}
