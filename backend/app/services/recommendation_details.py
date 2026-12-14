"""Evidence attached to an already evaluated configuration."""

def explain(parts, fps, *, total=None, budget=None, basis=None, compatibility=None, retained=()):
    components = {part.get('type'): part for part in parts}
    hardware = {kind: components[kind]['name'] for kind in ('CPU', 'GPU', 'motherboard', 'memory')
                if kind in components}
    gpu_price = components.get('GPU', {}).get('price')
    return {
        'hardware': hardware,
        'gpu_budget_share_pct': round(100 * gpu_price / total) if total and gpu_price is not None else None,
        'basis': basis,
        'fps_kind': (fps or {}).get('result_type'),
        'fps': (fps or {}).get('average_fps'),
        'limiting_component': (fps or {}).get('limiting_component'),
        'modeled_limiting_component': ((fps or {}).get('technical_details') or {}).get('modeled_limiting_component'),
        'total': total,
        'budget': budget,
        'budget_remaining': budget - total if budget is not None and total is not None else None,
        'compatibility': compatibility,
        'replace': [part['name'] for part in parts if part.get('name')],
        'retain': [part['name'] for part in retained if part.get('name')],
    }


def supporting_advantages(current, baseline):
    metrics = current.get('hardware_metrics') or {}
    base = baseline.get('hardware_metrics') or {}
    gains = []
    for key, label in (('ram_capacity_gb', 'больше оперативной памяти'),
                       ('storage_capacity_gb', 'больше места на SSD')):
        if metrics.get(key) and base.get(key) and metrics[key] > base[key]:
            gains.append(label)
    if (metrics.get('storage_interface') == 'NVMe' and base.get('storage_interface') == 'SATA'
            and (metrics.get('storage_capacity_gb') or 0) >= (base.get('storage_capacity_gb') or 0)):
        gains.append('NVMe вместо SATA')
    return gains


def useful_build_alternative(current, baseline):
    from app.services.target_selection import FPS_DECISION_MARGIN, meaningful_saving

    delta = compare_builds(current, baseline)['fps_delta']
    if supporting_advantages(current, baseline) or (delta is not None and delta > FPS_DECISION_MARGIN):
        return True
    # Cheaper candidates are shown when the comparison establishes a trade-off.
    return delta is not None and meaningful_saving(current['total_price'], baseline['total_price'])


def describe_build_choice(variant, baseline, details, target):
    from app.services.assembly_value import forecast_margin
    from app.services.target_selection import FPS_DECISION_MARGIN

    platform = details.get('platform') or {}
    socket = platform.get('socket')
    memory = platform.get('ram_type')
    platform_name = ' / '.join(item for item in (socket, memory) if item and item != 'AUTO')
    comparison = details.get('comparison') or {}
    delta = comparison.get('fps_delta')
    extra_cost = comparison.get('extra_price')
    fps = details.get('fps')
    role = variant.get('build_role')
    if variant.get('gaming_fallback'):
        return None
    if details.get('game_requirements'):
        if details.get('reference_status') == 'unknown':
            return 'Подбор по доступной части рекомендованных требований. Полное соответствие не подтверждено.'
        if details['below_recommended_reference']:
            return 'По части характеристик сборка ниже ориентира из рекомендованных требований игры.'
        return 'При выборе CPU и видеокарты учтены рекомендованные требования игры и полная цена сборки.'
    if role and variant is baseline:
        if role == 'balanced' and fps is not None and not variant.get('work_assessment'):
            reason = (f'Цель {target} FPS достигнута по прогнозу. Учтены цена и запас CPU или RAM.'
                      if fps >= target else 'Учтены цена и запас CPU или RAM при сопоставимом прогнозе FPS.')
            if details.get('modeled_limiting_component') == 'GPU':
                reason += ' По игровой модели результат ограничивает видеокарта.'
            return reason
        if role == 'performance' and fps is not None:
            return 'Приоритет у производительности в выбранной игре в пределах доступных предложений.'
        if fps is None:
            return ('Учтены ресурсы для заявленных задач и полная цена.' if variant.get('work_assessment')
                    else 'Состав подобран по доступным ценам и совместимости.')
        if fps >= target:
            return ('Учтены рабочие задачи и стоимость достижения цели.' if variant.get('work_assessment')
                    else f'Цель {target} FPS по прогнозу при низкой полной стоимости.')
        peak = variant.get('best_comparable_fps')
        if peak is not None and peak >= fps + forecast_margin(fps):
            return 'Доплата за более быстрые варианты велика относительно прироста FPS.'
        return f'До цели по прогнозу около {max(1, round(target - fps))} FPS.'
    if role == 'future':
        resources = variant.get('_selection_resources') or {}
        base_resources = baseline.get('_selection_resources') or {}
        if (resources.get('ram_gb') or 0) >= (base_resources.get('ram_gb') or 0) + 16:
            return 'У этой платформы в найденном комплекте больше RAM.'
        return 'Для этой платы рассмотрен комплект с процессором с более высоким CPU Mark. Сверьте BIOS и питание перед апгрейдом.'
    if role == 'work':
        work, base_work = variant.get('work_assessment') or {}, baseline.get('work_assessment') or {}
        changes = [label for key, label in (('vram_gb', 'больше видеопамяти'), ('cpu_cores', 'больше ядер'),
                                            ('ram_gb', 'больше RAM'), ('storage_gb', 'больше места на SSD'))
                   if work.get(key) and base_work.get(key) and work[key] > base_work[key]]
        return 'Для рабочих задач • ' + ', '.join(changes) + '.' if changes else 'Выше приоритет для заявленной рабочей нагрузки.'
    if role == 'environment':
        backend = (variant.get('work_assessment') or {}).get('backend')
        return f'Вариант для {backend}. Проверьте поддержку GPU, драйвера и версии программы.' if backend else None
    if role == 'economy' and variant.get('work_assessment'):
        work, base_work = variant['work_assessment'], baseline.get('work_assessment') or {}
        if work.get('vram_gb') and base_work.get('vram_gb') and work['vram_gb'] < base_work['vram_gb']:
            return f"Меньше затрат. Видеопамять {work['vram_gb']} ГБ ограничивает размер проекта."
        return 'Меньше затрат при близких возможностях для заявленной нагрузки.'
    if variant is baseline:
        if details.get('basis') != 'target_fps_value_in_budget':
            return None
        if fps is None:
            reason = 'Подбор по мощности комплектующих.'
        elif fps >= target:
            reason = f'Достигает цели {target} FPS по прогнозу при минимальной цене среди рассмотренных сборок.'
        else:
            reason = f'В пределах бюджета. До цели по прогнозу не хватает {max(1, round(target - fps))} FPS.'
        if (details.get('limiting_component') or details.get('modeled_limiting_component')) == 'GPU':
            reason += ' По модели здесь в первую очередь важна видеокарта.'
    else:
        gains = supporting_advantages(variant, baseline)
        if gains:
            reason = 'Преимущество: ' + ', '.join(gains) + '.'
        elif delta is not None and delta > FPS_DECISION_MARGIN:
            reason = 'Более высокий прогноз FPS.'
        elif extra_cost is not None and extra_cost < 0 and delta is not None:
            reason = ('Сопоставимый прогноз FPS за меньшую сумму.' if abs(delta) <= FPS_DECISION_MARGIN
                      else 'Подойдёт, если важнее сэкономить и устраивает меньший FPS.')
        else:
            return None
    return f'{reason} Платформа: {platform_name}.' if platform_name else reason


def compare_builds(current, baseline):
    from app.services.adaptive_fps import compare_adaptive_results
    from app.services.assembly_value import forecast_margin
    from app.services.target_selection import FPS_DECISION_MARGIN

    price, base_price = current.get('total_price'), baseline.get('total_price')
    fps, base_fps = current.get('fps_result') or {}, baseline.get('fps_result') or {}
    delta = compare_adaptive_results(base_fps, fps)['gain_fps']
    if current.get('build_role') and 'fps_difference' in current and current.get('game_forecasts'):
        # Multi-game comparisons use the minimum across the same game set.
        delta = current['fps_difference']
    margin = forecast_margin(base_fps.get('average_fps') or 0) if current.get('build_role') else FPS_DECISION_MARGIN
    def capacity(build):
        return next(((part.get('quality') or {}).get('capacity_gb')
                     for part in build.get('parts', []) if part.get('type') == 'storage'), None)

    storage, base_storage = capacity(current), capacity(baseline)
    return {'extra_price': price - base_price if price is not None and base_price is not None else None,
            'fps_delta': round(delta) if delta is not None and current.get('build_role') else delta,
            'fps_kind': fps.get('result_type') if delta is not None else None,
            'fps_close': delta is not None and abs(delta) < margin,
            'storage_gb': storage, 'base_storage_gb': base_storage,
            'socket': (current.get('actual_config') or {}).get('socket'),
            'base_socket': (baseline.get('actual_config') or {}).get('socket')}
