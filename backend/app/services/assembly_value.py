"""Value policy for the automatic builder. Scores describe purchasing priorities."""
import math
import re

from app.services.workload_rules import active_workload_text, detect_workloads


def task_profile(payload):
    labels = [rule.label for rule in detect_workloads(payload.task_description)]
    text = active_workload_text(payload.task_description)
    cpu_render = bool(re.search(r'cpu\s*[- ]?рендер|рендер\w*\s+на\s+cpu|cpu[- ]render|render\w*\s+on\s+cpu', text))
    modeling = bool(re.search(r'моделирован|modeling|modelling', text))
    gpu_render = payload.purpose == 'rendering' or '3D-моделирование и рендеринг' in labels
    editing = payload.purpose == 'editing' or 'Видеомонтаж и эффекты' in labels
    cloud = bool(re.search(r'облачн\w+\s+(?:ии|сервис\w+)|cloud\s+(?:ai|llm)', text))
    # A backend name is also used by editors and renderers. It constrains
    # compatibility but does not by itself identify an AI workload.
    ai_labels = [rule.label for rule in detect_workloads(re.sub(r'\b(?:cuda|rocm)\b', '', text))]
    ai = (payload.purpose == 'local_ai' and not cloud) or any(label.startswith((
        'Локальные языковые', 'Генерация изображений', 'Генерация видео', 'Обучение моделей'
    )) for label in ai_labels)
    software = next((name for pattern, name in ((r'\boptix\b', 'OptiX'), (r'\bcuda\b', 'CUDA'),
                                                (r'\brocm\b', 'ROCm'), (r'\bhip\b', 'HIP'),
                                                (r'\boneapi\b', 'oneAPI')) if re.search(pattern, text)), None)
    containers = any(label.startswith(('Контейнеры', 'Мобильная разработка')) for label in labels)
    heavy_containers = containers and bool(re.search(
        r'\b(?:vm|vms|kubernetes|k8s|proxmox)\b|виртуальн\w+\s+машин|'
        r'\b64\s*(?:gb|гб)\b|\d+\s+контейнер', text))
    gpu_passthrough = bool(re.search(r'\bgpu\s+pass[ -]?through\b|\bпроброс\w*\s+(?:gpu\b|видеокарт\w*)', text))
    training = bool(re.search(r'обучени|дообуч|training|fine tuning|qlora', text))
    ai_tasks = [kind for prefix, kind in (('Локальные языковые', 'llm'),
                                         ('Генерация изображений', 'image'),
                                         ('Генерация видео', 'video'))
                if any(label.startswith(prefix) for label in ai_labels)]
    if training:
        ai_tasks.append('fine_tuning' if re.search(r'дообуч|fine tuning|qlora', text) else 'training')
    premiere = bool(re.search(r'premiere|премьер\s+про', text))
    after_effects = bool(re.search(r'after effects|афтер эффектс', text))
    cycles = bool(re.search(r'\bcycles\b', text))
    dev_game = 'Разработка игр' in labels
    vram_values = re.findall(r'(?<![\d.,])(\d{1,3})\s*(?:гб|gb)\s*(?:vram|видеопамят\w*)\b', text)
    vram_values += re.findall(r'\b(?:vram|видеопамят\w*)\s*(?::|от)?\s*(\d{1,3})\s*(?:гб|gb)\b', text)
    ram_values = re.findall(r'(?<![\d.,])(\d{1,3})\s*(?:гб|gb)\s*(?:ram|озу|оперативн\w*)\b', text)
    ram_values += re.findall(r'\b(?:ram|озу)\s*(?::|от)?\s*(\d{1,3})\s*(?:гб|gb)\b', text)
    vram_need = max(map(int, vram_values), default=0) or None
    parameters = re.search(r'(?<!\d)(\d+(?:\.\d+)?)\s*(?:b|млрд)\b', text)
    quantization = re.search(r'\b(4|8|16)\s*[- ]?\s*(?:бит\w*|bit)\b', text)
    weight_gb = float(parameters[1]) * int(quantization[1]) / 8 if ai and parameters and quantization else None
    work = payload.workload == 'cpu_work' or payload.purpose != 'gaming' or bool(labels)
    return {'labels': labels, 'work': work, 'ai': ai, 'training': training, 'software': software,
            'gpu_render': (gpu_render or cycles) and not cpu_render and not (
                modeling and not cycles and 'рендер' not in text and 'render' not in text),
            'cpu_render': cpu_render, 'modeling': modeling, 'editing': editing, 'containers': containers,
            'gpu_passthrough': gpu_passthrough, 'heavy_containers': heavy_containers,
            'cycles': cycles, 'dev_game': dev_game, 'after_effects': after_effects,
            'ram_need': max(map(int, ram_values), default=0), 'vram_need': vram_need, 'weight_gb': weight_gb, 'cloud': cloud, 'ai_tasks': ai_tasks,
            'adobe_video': premiere or after_effects,
            'quick_sync': (premiere or after_effects) and bool(re.search(r'h\s*\.?\s*26[45]|hevc|quick\s*sync', text)),
            'video_4k': editing and bool(re.search(r'\b4\s*[kк]\b|2160p|uhd', text)),
            'office': payload.workload == 'cpu_work' and (
                payload.purpose == 'office' or labels == ['Офис и учёба'])}


def gpu_backend(gpu):
    name = gpu.name if gpu else ''
    if re.search(r'\b(?:RTX|GTX)\b', name, re.I):
        return 'CUDA'
    # These families have entries in a Radeon ROCm compatibility matrix.
    # The installed ROCm release, model and operating system still matter.
    if re.search(r'\bRX\s*(?:7900\s*(?:XTX?|GRE)|7800\s*XT|7700(?:\s*XT)?|90[67]0(?:\s*(?:XT|GRE))?)\b', name, re.I):
        return 'ROCm'
    return None


def supports_backend(gpu, software):
    if software in ('CUDA', 'ROCm'):
        return gpu_backend(gpu) == software
    if software == 'OptiX':
        return bool(re.search(r'\bRTX\b', gpu.name, re.I))
    if software == 'HIP':
        return bool(re.search(r'\bRX\s*[679]\d{3}\b', gpu.name, re.I))
    return software == 'oneAPI' and bool(re.search(r'\bArc\s+[AB]\d{3}\b', gpu.name, re.I))


def quick_sync_available(cpu):
    # Recent desktop Core iGPUs with Quick Sync. Exclude F/KF models and
    # leave unrecognized SKUs unknown rather than assuming media support.
    return bool(re.search(r'\b(?:Core\s+i[3579][ -]+1[1-4]\d{3}(?:K|T)?|Core\s+Ultra\s+[579]\s+2\d{2}(?:K|T)?)\b',
                          cpu.name, re.I))


def work_fit(profile, cpu, gpu, ram, storage, storage_interface=None, *, offer_vram_gb=None):
    """Relative utility with diminishing returns, based on known hardware."""
    backend = gpu_backend(gpu)
    vram = offer_vram_gb or (gpu.vram if gpu and gpu.vram else None)
    cpu_mark = max(0, cpu.raw_score)
    cpu_target = (35000 if profile['cpu_render'] else 26000 if profile['containers']
                  else 18000 if profile['ai'] else 22000)
    storage_target = 500 if profile['office'] else 2000 if profile['video_4k'] or profile['dev_game'] else 1000
    vram_target = profile['vram_need'] or (12 if profile['video_4k'] or profile['cycles'] or profile['dev_game'] else 8)
    ram_target = 64 if profile['video_4k'] or profile['training'] or profile['after_effects'] or profile.get('heavy_containers') else 32
    cpu_weight = .12 if profile['ai'] else .28 if profile['editing'] or profile['gpu_render'] else .65
    cpu_fit = math.log1p(cpu_mark / cpu_target) if profile['cpu_render'] else min(1.0, cpu_mark / cpu_target)
    score = cpu_weight * cpu_fit + .16 * min(1.0, storage / storage_target) + .12 * min(1.0, ram / ram_target)
    if profile['ai']:
        useful_vram = min(vram or 0, vram_target) if profile['vram_need'] else (vram or 0)
        score += .62 * math.log1p(useful_vram / 8)
        if gpu:
            score += .55 * math.log1p(gpu.raw_score / 18000)
        score += .09 if backend in ('CUDA', 'ROCm') and not profile['software'] else 0
    elif profile['gpu_render'] or profile['editing'] or profile['software']:
        ratio = (vram or 0) / vram_target
        score += .36 * min(1, ratio) - .45 * max(0, 1 - ratio) + .36 * math.log1p(max(0, ratio - 1))
        if gpu:
            # A broad compute proxy with diminishing returns. No application
            # runtime or encoding throughput can be inferred from this score.
            score += .50 * math.log1p(gpu.raw_score / 18000)
    notes = []
    quick_sync = profile.get('adobe_video', profile['quick_sync']) and quick_sync_available(cpu)
    if quick_sync:
        if profile['quick_sync']:
            score += .06  # Relevant codec capability, not a measured speedup.
        notes.append('Intel Quick Sync доступен для поддерживаемых форматов. Проверьте кодек, драйвер и включение iGPU.')
    if profile['editing'] and storage_interface == 'NVMe':
        score += .04
    if profile['cycles'] and gpu and supports_backend(gpu, 'OptiX'):
        score += .04  # Availability of an additional Cycles backend.
        notes.append('Blender Cycles может использовать OptiX на этой серии GPU.')
    vram_met = None if not profile['vram_need'] or vram is None else vram >= profile['vram_need']
    if profile['vram_need']:
        state = 'ориентир выполнен' if vram_met else 'ориентир не подтверждён' if vram_met is None else 'видеопамяти недостаточно'
        notes.append(f'Заявлено {vram_target} ГБ VRAM • {state}. Фактический расход зависит от проекта и программы.')
    if profile['containers']:
        notes.append(f'Контейнеры и ВМ • {ram} ГБ RAM; проверьте поддержку и включение виртуализации в BIOS.')
    if profile.get('gpu_passthrough'):
        notes.append('Для проброса GPU проверьте IOMMU, группы устройств, гипервизор и вывод изображения хостом.')
    elif cpu.cores:
        notes.append(f'Процессор • {cpu.cores} ядер и {ram} ГБ RAM для параллельных задач.')
    if profile['ai']:
        ai_tasks = profile.get('ai_tasks') or []
        if not ai_tasks or 'llm' in ai_tasks:
            notes.append('Для LLM расход памяти зависит от размера модели, квантования и длины контекста. Учтите KV-кеш и буферы.')
        if 'image' in ai_tasks:
            notes.append('Для генерации изображений расход VRAM зависит от модели, разрешения, размера пакета и узлов процесса.')
        if 'video' in ai_tasks:
            notes.append('Для генерации видео расход VRAM зависит от модели, разрешения, длины клипа и режима выгрузки в RAM.')
        if profile['weight_gb'] is not None:
            notes.append(f"Теоретический объём весов — около {profile['weight_gb']:.1f} ГБ. Кеш контекста и память среды считают отдельно.")
        notes.append('Выгрузка части модели в системную память зависит от программы и увеличивает требования к RAM.')
        if 'fine_tuning' in ai_tasks:
            notes.append('Для дообучения учитывайте метод, размер пакета и память оптимизатора.')
        elif profile['training']:
            notes.append('Для обучения учитывайте градиенты, состояния оптимизатора, активации и размер пакета.')
    if profile['gpu_render']:
        notes.append('Для GPU-рендеринга важны память видеокарты и поддержка вычислительного режима конкретным приложением.')
    if profile['cpu_render']:
        notes.append('Для CPU-рендеринга приоритет у многоядерной производительности.')
    if profile['modeling']:
        notes.append('Для моделирования учитываются CPU и объём памяти сцены; производительность вьюпорта не измерялась.')
    if profile['editing']:
        notes.append('Для монтажа проверьте аппаратное декодирование и кодирование ваших форматов в используемой версии приложения.')
    if backend and (profile['ai'] or profile['gpu_render']):
        notes.append(f'Вычислительная платформа • {backend}; проверьте конкретную модель GPU, ОС и версию приложения.')
    if (profile['ai'] or profile['gpu_render'] or profile['editing']) and vram is None:
        notes.append('Объём видеопамяти не подтверждён.')
    elif (profile['gpu_render'] or profile['editing']) and vram < vram_target:
        notes.append(f'Видеопамять • {vram} ГБ при ориентире {vram_target} ГБ для этого рабочего профиля.')
    if storage < storage_target:
        notes.append(f'SSD • {storage} ГБ. Для проектов, образов или кеша профиль предполагает {storage_target} ГБ.')
    meets_work_profile = bool((profile['gpu_render'] or profile['editing']) and vram is not None
                              and vram >= vram_target and ram >= 32 and storage >= storage_target
                              and cpu_mark >= cpu_target)
    return {'score': score, 'notes': notes, 'vram_gb': vram, 'ram_gb': ram,
            'storage_gb': storage, 'storage_preference_gb': storage_target,
            'cpu_cores': cpu.cores, 'backend': backend, 'meets_work_profile': meets_work_profile,
            'vram_requirement_met': vram_met, 'quick_sync': quick_sync}


ROLE_TITLES = {
    'recommended': 'Рациональный выбор',
    'minimum': 'Минимально достаточная',
    'balanced': 'Сбалансированная сборка',
    'performance': 'Производительная сборка',
    'economy': 'Экономичная сборка',
    'performance_alternative': 'Более высокий прогноз FPS',
    'maximum': 'Максимальный прогноз FPS',
    'future': 'Задел на апгрейд',
    'work': 'Преимущество для рабочих задач',
    'environment': 'Другая вычислительная среда',
}


def forecast_margin(fps):
    return max(2, fps * .05)


def useful_forecast_gain(baseline, forecast, price_ratio):
    gain = forecast - baseline
    return gain >= forecast_margin(baseline) and gain >= baseline * .45 * max(0, price_ratio - 1)


def cpu_reserve(cpu_limit, gpu_limit, target):
    """Reserve for CPU load in the game model, capped to limit overprovisioning."""
    demand = max(gpu_limit, min(target, gpu_limit * 1.5))
    return min(1.0, max(0.0, (cpu_limit / max(1, demand) - 1) / 1.2))


def cpu_headroom_value(candidate, initial, *, price_ratio, fps, initial_fps, target):
    reserve = candidate.get('cpu_reserve')
    initial_reserve = initial.get('cpu_reserve')
    extra_cpu = reserve - initial_reserve if reserve is not None and initial_reserve is not None else 0
    extra_ram = min(32, candidate.get('ram_gb') or 0) - min(32, initial.get('ram_gb') or 0)
    base_mark = initial.get('cpu_mark') or 0
    mark_gain = ((candidate.get('cpu_mark') or 0) / base_mark - 1
                 if base_mark and initial_fps < target else 0)
    if extra_cpu < .10 and extra_ram < 8 and mark_gain < .20:
        return 0
    return (.14 * extra_cpu + .045 * extra_ram / 16 + .10 * min(.50, max(0, mark_gain))
            + .4 * math.log(max(1, fps) / max(1, initial_fps)) - .60 * math.log(price_ratio))


def preserves_build_resources(candidate, baseline):
    """Test whether a peer preserves the known non-FPS benefits of a build."""
    for key in ('cpu_reserve', 'cpu_mark', 'ram_gb', 'ram_speed_rank', 'vram_gb',
                'storage_gb', 'platform_quality', 'upgrade_cpu_mark'):
        required = baseline.get(key)
        if required is not None and (candidate.get(key) is None or candidate[key] < required):
            return False
    if baseline.get('storage_interface') == 'NVMe' and candidate.get('storage_interface') != 'NVMe':
        return False
    return not any(candidate.get(key) is True and baseline.get(key) is not True
                   for key in ('weak_cpu_pair', 'vrm_unverified'))


def requirement_fit(references, cpu, gpu, ram, vram):
    """Minimum observed ratio, with incomplete evidence kept separate."""
    ratios = [1.0]
    incomplete = False
    for ref in references:
        incomplete |= bool(ref.get('partial'))
        # Different cards may carry different amounts of VRAM. A single
        # universal threshold cannot confirm all of those variants.
        variants = ref.get('vram_gb_values') or []
        if len(variants) > 1:
            if vram and vram < min(variants):
                ratios.append(vram / min(variants))
            elif not vram or vram < max(variants):
                incomplete = True
        for key, actual in (('cpu_mark', cpu), ('gpu_mark', gpu), ('ram_gb', ram), ('vram_gb', vram)):
            required = ref.get(key)
            if required and actual:
                ratios.append(actual / required)
            elif required or key != 'vram_gb':
                incomplete = True
    ratio = min(ratios)
    return ratio, 'below' if ratio < 1 else 'unknown' if incomplete else 'meets_reference'


def value_choices(options, target, *, cost, fps, socket, fit, objective, unlimited=False, work_only=False,
                  resources=lambda item: {}):
    """Choose from compatible priced builds, using comparable FPS or work utility."""
    if not options:
        return []
    options = sorted(options, key=cost)
    if any(resources(item).get('vram_requirement_met') is True for item in options):
        options = [item for item in options if resources(item).get('vram_requirement_met') is True]
    if not work_only and not any(fps(item) is not None for item in options):
        # Compare the weaker dimension across platforms before breaking ties by cost.
        best = max((resources(item).get('recommended_fit', 0) for item in options), default=0)
        if best:
            options = [item for item in options if resources(item).get('recommended_fit') == best]
    if any(resources(item).get('weak_cpu_pair') or resources(item).get('vrm_unverified') for item in options):
        by_gpu = {}
        for item in options:
            by_gpu.setdefault(resources(item).get('gpu_id'), []).append(item)

        def outweighed(item):
            current = resources(item)
            if not current.get('gpu_id') or not (current.get('weak_cpu_pair') or current.get('vrm_unverified')):
                return False
            # Sustained power is a property of the CPU and board. A comparable
            # complete build can resolve the concern with a different GPU.
            peers = options if current.get('vrm_unverified') and fps(item) is not None else by_gpu[current['gpu_id']]
            for peer in peers:
                if cost(peer) > cost(item) * 1.10:
                    break
                candidate = resources(peer)
                if (candidate.get('weak_cpu_pair') or candidate.get('vrm_unverified')
                        or (fit(peer) or 0) < (fit(item) or 0) - .025
                        or (candidate.get('ram_gb') or 0) < (current.get('ram_gb') or 0)):
                    continue
                old_fps, new_fps = fps(item), fps(peer)
                if (old_fps is None or new_fps is not None
                        and new_fps >= old_fps - forecast_margin(old_fps)
                        and (old_fps < target or new_fps >= target
                             or current.get('vrm_unverified') and current.get('target_uncertain'))):
                    return True
            return False

        options = [item for item in options if not outweighed(item)]
    measured = [item for item in options if fps(item) is not None]
    achieved = [item for item in measured if fps(item) >= target]
    eligible = achieved or measured or options
    has_work = any(fit(item) for item in eligible)
    primary_role = 'recommended'

    def fps_margin(item):
        return forecast_margin(fps(item) or 0)

    def value(item):
        price_ratio = cost(item) / cost(eligible[0])
        work_score = fit(item) or 0
        if not measured and not work_only and resources(item).get('resolution_gpu_mark'):
            # Reuse the price penalty of the unmet gaming goal. Do not trade
            # away the reference floor or rank the proxy as a measured FPS.
            return (math.log(resources(item)['resolution_gpu_mark']) - .30 * math.log(price_ratio), -cost(item))
        if work_only or not measured:
            return (work_score - (.23 if objective == 'performance' else .35) * math.log(price_ratio), -cost(item))
        if achieved:
            return (.45 * work_score - .45 * math.log(price_ratio), -cost(item))
        price_weight = .24 if unlimited and objective == 'performance' else .48 if unlimited else .30
        return (math.log(max(1, fps(item))) + .35 * work_score - price_weight * math.log(price_ratio), -cost(item))

    if (objective == 'economy' and (achieved or not measured)
            or achieved and not has_work and objective != 'performance'):
        primary = eligible[0]
        primary_role = 'minimum' if achieved else 'economy' if work_only else 'recommended'
        if objective == 'balanced' and achieved:
            baseline = primary
            # Beyond the original small-upgrade band require an improvement
            # in FPS per whole-build ruble even after the existing model margin.
            def worth_upgrade(item):
                ratio = cost(item) / cost(baseline)
                old, new = resources(baseline), resources(item)
                if any((new.get(key) or 0) < (old.get(key) or 0)
                       for key in ('ram_gb', 'vram_gb', 'storage_gb', 'platform_quality')):
                    return False
                if any(new.get(k) and not old.get(k) for k in ('vrm_unverified', 'weak_cpu_pair')):
                    return False
                return ratio <= 1.12 or fps(item) - fps_margin(item) > fps(baseline) * ratio
            stronger = [item for item in achieved if fps(item) >= fps(baseline) * 1.20
                        and worth_upgrade(item)
                        and useful_forecast_gain(fps(baseline), fps(item), cost(item) / cost(baseline))]
            if stronger:
                primary = max(stronger, key=lambda item: (fps(item) / cost(item), -cost(item)))
                primary_role = 'balanced'
    elif objective == 'performance' and measured and not unlimited:
        top = max(measured, key=fps)
        tied = [item for item in eligible if fps(item) >= fps(top) - fps_margin(top)]
        primary = max(tied or [top], key=value)
        primary_role = 'performance'
    else:
        if measured and not achieved and not has_work:
            frontier = []
            for item in eligible:
                # Replace fractional model gains with a single opportunity
                # at the lower total cost. The tolerance scales with FPS.
                if not frontier or fps(item) >= fps(frontier[-1]) + fps_margin(frontier[-1]):
                    frontier.append(item)
            primary = max(frontier, key=value)
            if objective == 'performance':
                primary_role = 'performance'
        else:
            primary = max(eligible, key=value)
            if has_work:
                primary_role = 'performance' if objective == 'performance' else 'balanced'

    if objective == 'balanced' and measured:
        initial = primary
        initial_resources = resources(initial)
        comparison_fps = fps(initial)
        def reserve_value(item):
            candidate = resources(item)
            if (candidate.get('gpu_id') != initial_resources.get('gpu_id')
                    or fps(item) < comparison_fps - fps_margin(initial)
                    or (fit(item) or 0) < (fit(initial) or 0) - .03):
                return 0
            if (unlimited and initial_resources.get('gpu_bound')
                    and fps(item) < comparison_fps + fps_margin(initial)
                    and (candidate.get('cpu_reserve') or 0) <= (initial_resources.get('cpu_reserve') or 0)):
                return 0
            return cpu_headroom_value(candidate, initial_resources,
                                      price_ratio=cost(item) / cost(initial),
                                      fps=fps(item), initial_fps=comparison_fps, target=target)

        more_balanced = max(eligible, key=reserve_value)
        if reserve_value(more_balanced) > 0:
            primary = more_balanced
            primary_role = 'balanced'

    if objective == 'balanced':
        initial = primary
        initial_resources = resources(initial)
        initial_quality = initial_resources.get('platform_quality') or 0
        initial_fps = fps(initial)
        initial_fit = fit(initial) or 0

        def platform_value(item):
            ratio = cost(item) / cost(initial)
            spec = resources(item)
            if initial_resources.get('resolution_gpu_mark') and (
                    (spec.get('resolution_gpu_mark') or 0) < initial_resources['resolution_gpu_mark']
                    or (spec.get('vram_gb') or 0) < (initial_resources.get('vram_gb') or 0)):
                return 0
            if (ratio > 1.10 or (fit(item) or 0) < initial_fit - .025
                    or spec.get('vrm_unverified') and not initial_resources.get('vrm_unverified')
                    or (spec.get('cpu_mark') or 0) < .85 * (initial_resources.get('cpu_mark') or 0)
                    or (spec.get('ram_gb') or 0) < (initial_resources.get('ram_gb') or 0)
                    or (spec.get('storage_gb') or 0) < .96 * (initial_resources.get('storage_gb') or 0)
                    or (initial_fps is not None and (fps(item) is None or fps(item) < initial_fps - fps_margin(initial)))):
                return 0
            gain = (spec.get('platform_quality') or 0) - initial_quality
            # Reuse the 5% supporting-parts allowance for moving from a
            # small system drive to the 1 TB planning tier. Compare whole
            # builds and preserve the GPU, RAM volume and close FPS.
            storage_upgrade = (
                (initial_fps is not None or spec.get('recommended_fit') == 1) and spec.get('gpu_id') is not None
                and spec.get('gpu_id') == initial_resources.get('gpu_id')
                and 0 < (initial_resources.get('storage_gb') or 0) <= 512
                and (spec.get('storage_gb') or 0) >= 960 and (spec.get('storage_interface') == 'NVMe' or initial_resources.get('storage_interface') == 'SATA')
                and (initial_resources.get('ram_speed_rank') is None or
                     (spec.get('ram_speed_rank') or 0) >= initial_resources['ram_speed_rank'])
                and not (spec.get('vrm_unverified') or spec.get('weak_cpu_pair')))
            allowance = max(gain * .025, math.log(1.05) if storage_upgrade else 0)
            return allowance - max(0, math.log(ratio))

        better_platform = max(eligible, key=platform_value)
        if platform_value(better_platform) > 0:
            primary = better_platform
            primary_role = 'balanced'

    roles = [(primary_role, primary)]
    baseline_fps, baseline_work = fps(primary), fit(primary) or 0
    platform = socket(primary)
    baseline_resources = resources(primary)
    candidates = {}
    economy_peers = []
    performance_peers = []
    for item in options:
        if item is primary:
            continue
        price_ratio = cost(item) / cost(primary)
        forecast = fps(item)
        comparable = baseline_fps is not None and forecast is not None
        gain = forecast - baseline_fps if comparable else 0
        work_gain = (fit(item) or 0) - baseline_work
        item_resources = resources(item)
        base_gpu_index = baseline_resources.get('gpu_work_index') or 0
        gpu_gain = (item_resources.get('gpu_work_index') or 0) / base_gpu_index - 1 if base_gpu_index else 0
        useful_work_gpu = (gpu_gain >= .25 and price_ratio <= 1 + min(.25, .65 * gpu_gain)
                           and (item_resources.get('vram_gb') or 0) >= (baseline_resources.get('vram_gb') or 0) > 0
                           and all((item_resources.get(key) or 0) >= (baseline_resources.get(key) or 0)
                                   for key in ('ram_gb', 'storage_gb'))
                           and work_gain >= .02 and not item_resources.get('vrm_unverified'))
        if (comparable and item_resources.get('weak_cpu_pair') and not baseline_resources.get('weak_cpu_pair')
                and cost(item) >= cost(primary) and (baseline_fps >= target or forecast < target)):
            speed, base_speed = item_resources.get('ram_speed_rank'), baseline_resources.get('ram_speed_rank')
            less_memory = 0 < (item_resources.get('ram_gb') or 0) < (baseline_resources.get('ram_gb') or 0)
            slower_memory = speed is not None and base_speed is not None and speed < base_speed
            less_storage = 0 < (item_resources.get('storage_gb') or 0) < (baseline_resources.get('storage_gb') or 0)
            if less_memory or (slower_memory and less_storage):
                continue
        useful_work_saving = (item_resources.get('meets_work_profile') and price_ratio <= .85
                              and (fit(item) or 0) >= baseline_work * price_ratio)
        more_memory = (item_resources.get('ram_gb') or 0) >= (baseline_resources.get('ram_gb') or 0) + 16
        upgrade_peak = item_resources.get('upgrade_cpu_mark') or 0
        base_peak = baseline_resources.get('upgrade_cpu_mark') or 0
        better_upgrade = base_peak > 0 and upgrade_peak >= 1.18 * base_peak
        capacity_loss = any(0 < (item_resources.get(key) or 0) < (baseline_resources.get(key) or 0)
                            for key in ('ram_gb', 'storage_gb'))
        if comparable and capacity_loss and cost(primary) >= 120_000 and gain < baseline_fps * .20:
            continue
        if comparable and (useful_forecast_gain(baseline_fps, forecast, price_ratio)
                           or gain >= fps_margin(primary) and baseline_fps < target <= forecast):
            role = 'performance_alternative'
            order = (gain / max(1.0, price_ratio), -cost(item))
            performance_peers.append((order, item))
        elif (useful_work_gpu or work_gain >= .08 and work_gain >= .25 * max(0, math.log(price_ratio))) and (
                work_only or comparable and forecast >= baseline_fps * .9):
            role = 'work'
            order = (work_gain / max(1.0, price_ratio), -cost(item))
        elif price_ratio <= .94 and ((comparable and forecast >= baseline_fps * max(
                                         .70 if unlimited and baseline_fps < target and price_ratio <= .70 else .80,
                                         price_ratio) and
                                     (baseline_fps < target or forecast >= target)) or
                                    (work_only and (work_gain >= -.16 or useful_work_saving))):
            role = 'economy'
            order = (-cost(item), forecast or 0)
            if unlimited and comparable and baseline_fps < target:
                economy_peers.append(item)
        elif platform != socket(item) and (better_upgrade or more_memory) and price_ratio <= 1.18 and (
                work_only and work_gain >= -.05 or comparable and
                forecast >= baseline_fps - fps_margin(primary) and (baseline_fps < target or forecast >= target)):
            role = 'future'
            order = (better_upgrade, more_memory, value(item), -cost(item))
        elif (work_only and item_resources.get('compare_backends') and baseline_resources.get('compare_backends')
                and {item_resources.get('backend'), baseline_resources.get('backend')} == {'CUDA', 'ROCm'}
                and (item_resources.get('vram_gb') or 0) >= (baseline_resources.get('vram_gb') or 0) > 0
                and not (item_resources.get('vrm_unverified') or item_resources.get('weak_cpu_pair'))
                and work_gain >= -.05 and price_ratio <= 1.18):
            role = 'environment'
            order = (-cost(item), work_gain)
        else:
            continue
        if role not in candidates or order > candidates[role][0]:
            candidates[role] = (order, item)
    if performance_peers and objective == 'balanced':
        _, fast = candidates['performance_alternative']
        spec = resources(fast)
        if 0 < (spec.get('storage_gb') or 0) <= 512:
            roomy = [(order, item) for order, item in performance_peers
                     if cost(item) <= cost(fast) * 1.05 and fps(item) >= fps(fast) - fps_margin(fast)
                     and (fps(fast) < target or fps(item) >= target)
                     and (resources(item).get('storage_gb') or 0) >= 960
                     and (resources(item).get('ram_gb') or 0) >= (spec.get('ram_gb') or 0)
                     and (fit(item) or 0) >= (fit(fast) or 0)
                     and not resources(item).get('vrm_unverified')]
            if roomy:
                candidates['performance_alternative'] = max(roomy, key=lambda pair: pair[0])
    if economy_peers:
        order, cheapest = candidates['economy']
        cheap_resources = resources(cheapest)

        def economy_headroom(item):
            candidate = resources(item)
            price_ratio = cost(item) / cost(cheapest)
            if (not cheap_resources.get('gpu_id') or candidate.get('gpu_id') != cheap_resources['gpu_id']
                    or socket(item) != socket(cheapest)
                    or (candidate.get('ram_gb') or 0) < (cheap_resources.get('ram_gb') or 0)
                    or (fit(item) or 0) < (fit(cheapest) or 0)
                    or not useful_forecast_gain(fps(cheapest), fps(item), price_ratio)):
                return 0
            return cpu_headroom_value(candidate, cheap_resources, price_ratio=price_ratio,
                                      fps=fps(item), initial_fps=fps(cheapest), target=target)

        stronger = max(economy_peers, key=lambda item: (economy_headroom(item), -cost(item)))
        if economy_headroom(stronger) > 0:
            candidates['economy'] = (order, stronger)
    for role in ('performance_alternative', 'work', 'environment', 'future', 'economy'):
        if role not in candidates:
            continue
        _, item = candidates[role]
        if any(other is not item and cost(other) <= cost(item)
               and (fps(other) or 0) >= (fps(item) or 0)
               and (fit(other) or 0) >= (fit(item) or 0)
               and socket(other) == socket(item)
               and preserves_build_resources(resources(other), resources(item))
               and (role != 'environment' or resources(other).get('backend') == resources(item).get('backend'))
               and (cost(other) < cost(item) or (fps(other) or 0) > (fps(item) or 0)
                    or (fit(other) or 0) > (fit(item) or 0)) for other in options):
            continue
        roles.append((role, item))
    return roles[:3]
