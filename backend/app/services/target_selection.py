"""Select feasible complete PCs using explicit, uncalibrated FPS estimates."""
from app.services.performance_frontier import performance_frontier


def prefer_platform_headroom(options, target):
    """Prefer a stronger CPU with the same GPU if it preserves the gaming result."""
    from app.services.gaming_selection import cpu_preference

    strongest = {}
    for option in options:
        cpu, gpu, _, fps = option[:4]
        key = gpu.id, fps >= target
        rank = cpu_preference(cpu), cpu.raw_score
        previous = strongest.get(key)
        if previous is None or rank > previous[0]:
            strongest[key] = rank, fps
        elif rank == previous[0] and fps > previous[1]:
            strongest[key] = rank, fps
    return [option for option in options if
            (cpu_preference(option[0]), option[0].raw_score) >= strongest[option[1].id, option[3] >= target][0]
            or option[3] > strongest[option[1].id, option[3] >= target][1]]


# Small differences in model output are treated as a presentation and ranking tie.
# This is a product policy, not a statistical error bound.
FPS_DECISION_MARGIN = 3


def gaming_build_rank(fps, gpu_mark, cpu_mark, cost, target):
    reached = fps is not None and fps >= target
    return (fps is not None, reached, -cost if reached else (fps or 0),
            (fps or 0) if reached else -cost, gpu_mark or 0, cpu_mark or 0)


def value_first(ordered, target, *, fps, cost):
    available = [item for item in ordered if fps(item) is not None]
    if not available:
        return ordered[0] if ordered else None
    reached = [item for item in available if fps(item) >= target]
    if reached:
        return min(reached, key=lambda item: (cost(item), -fps(item)))
    best = max(fps(item) for item in available)
    comparable = [item for item in available if fps(item) >= best - FPS_DECISION_MARGIN]
    return min(comparable, key=lambda item: (cost(item), -fps(item)))


def balanced_build_choice(ordered, target, *, fps, cost, cpu_mark, gpu_id):
    first = value_first(ordered, target, fps=fps, cost=cost)
    if first is None or fps(first) is None or fps(first) >= target or gpu_id(first) is None:
        return first
    # For nearly identical forecasts, a modest CPU premium can buy useful
    # headroom. Keep major CPU spends for options where they improve gaming.
    baseline = fps(first)
    mark = cpu_mark(first) or 0
    premium_limit = cost(first) * 1.08
    upgrades = [item for item in ordered if gpu_id(item) == gpu_id(first)
                and fps(item) is not None
                and fps(item) >= baseline
                and cost(item) <= premium_limit
                and (cpu_mark(item) or 0) > mark]
    if not upgrades:
        return first
    strongest = max(cpu_mark(item) or 0 for item in upgrades)
    material = [item for item in upgrades if (cpu_mark(item) or 0) >= strongest * 0.98]
    return min(material, key=lambda item: (cost(item), -fps(item)))


def meaningful_saving(cost, baseline):
    return baseline - cost >= max(1000, round(baseline * .03))


def balanced_shortfall(options, baseline, *, fps, cost, components):
    """Find a cheaper GPU in a nearby tier that pays for useful hardware."""
    base_gpu, base_gpu_price, base_cpu, base_ram, base_ssd = components(baseline)
    base_fps = fps(baseline)
    if not base_gpu or not base_gpu_price or not base_fps:
        return None

    candidates = []
    for item in options:
        gpu, gpu_price, cpu, ram, ssd = components(item)
        if not gpu or not gpu_price or gpu_price >= base_gpu_price:
            continue
        if not 0.8 * base_gpu <= gpu <= 1.2 * base_gpu:
            continue
        if fps(item) is None or fps(item) < 0.9 * base_fps:
            continue
        stronger_cpu = bool(base_cpu and cpu and cpu >= base_cpu * 1.10)
        more_ram = bool(base_ram and ram and ram > base_ram)
        more_ssd = bool(base_ssd and ssd and ssd > base_ssd)
        if stronger_cpu or more_ram or more_ssd:
            candidates.append((item, sum((stronger_cpu, more_ram, more_ssd))))
    best = max(candidates, key=lambda pair: (pair[1], fps(pair[0]), -cost(pair[0])), default=None)
    return best[0] if best else None


def build_component_metrics(item):
    metrics = item.get('hardware_metrics') or {}
    gpu = next((part for part in item.get('parts', []) if part.get('type') == 'GPU'), {})
    return (metrics.get('gpu_g3d_mark'), gpu.get('price'), metrics.get('cpu_passmark'),
            metrics.get('ram_capacity_gb'), metrics.get('storage_capacity_gb'))


def choose_build_roles(options, target, *, fps, cost, socket, identity, preferred_socket=None, gpu_score=None, components=None, primary_identity=None, prefer_cpu_headroom=False):
    """Select roles from complete, priced candidates with known system forecasts."""
    usable = [item for item in options if fps(item) is not None and cost(item) is not None]
    # Compare only feasible builds. A low-end GPU should not win on an
    # inverted FPS estimate or on platform preference.
    if usable and gpu_score is not None:
        strongest_gpu = max(gpu_score(item) or 0 for item in usable)
        if strongest_gpu:
            usable = [item for item in usable
                      if not gpu_score(item) or gpu_score(item) * 2 >= strongest_gpu]
    usable.sort(key=lambda item: (-fps(item), cost(item), repr(identity(item))))
    distinct, seen = [], set()
    for item in usable:
        key = identity(item)
        if key not in seen:
            seen.add(key)
            distinct.append(item)
    if not distinct:
        return []
    if prefer_cpu_headroom:
        from app.services.gaming_selection import cpu_preference
        first = distinct[0]
        candidates = [item for item in distinct
                      if item[1].id == first[1].id
                      and fps(item) >= fps(first) - FPS_DECISION_MARGIN]
        if candidates:
            primary_identity = identity(max(candidates, key=lambda item: (
                cpu_preference(item[0]), item[0].raw_score, -cost(item))))
    best_fps = fps(distinct[0])
    primary = next((item for item in distinct if identity(item) == primary_identity), None)
    if primary is None or fps(primary) < best_fps - FPS_DECISION_MARGIN or (
            best_fps >= target and fps(primary) < target):
        primary = value_first(distinct, target, fps=fps, cost=cost)
    selected = [('maximum', primary)]

    def meaningful(candidate, baseline):
        if meaningful_saving(cost(candidate), cost(baseline)):
            return True
        if fps(candidate) >= fps(baseline) + FPS_DECISION_MARGIN:
            return True
        if components is None:
            return False
        _, _, _, ram, ssd = components(candidate)
        _, _, _, base_ram, base_ssd = components(baseline)
        return bool((ram and base_ram and ram > base_ram) or
                    (ssd and base_ssd and ssd >= 1.25 * base_ssd))

    achieved = [item for item in distinct if fps(item) >= target]
    if achieved:
        economy = min(achieved, key=lambda item: (cost(item), -fps(item)))
        if identity(economy) != identity(primary) and meaningful_saving(cost(economy), cost(primary)):
            selected.append(('economy', economy))
        future = [item for item in achieved if socket(item) == 'AM5' and socket(primary) != 'AM5'
                  and all(identity(item) != identity(chosen) for _, chosen in selected)
                  and meaningful(item, primary)]
        if future:
            selected.append(('future', min(future, key=lambda item: (cost(item), -fps(item)))))
    elif components is not None:
        balanced = balanced_shortfall(distinct, primary, fps=fps, cost=cost, components=components)
        if balanced is not None:
            selected.append(('balanced_shortfall', balanced))
    for item in distinct:
        if len(selected) == 3:
            break
        if any(identity(item) == identity(chosen) for _, chosen in selected):
            continue
        if any(not meaningful(item, chosen) and not meaningful(chosen, item) for _, chosen in selected):
            continue
        if any(cost(chosen) <= cost(item) and fps(chosen) >= fps(item)
               and not meaningful(item, chosen) for _, chosen in selected):
            continue
        best_cost = cost(distinct[0])
        if fps(item) < 0.65 * best_fps:
            continue
        if fps(item) < 0.80 * best_fps and cost(item) > 0.80 * best_cost:
            continue
        if fps(item) < 0.90 * best_fps and not meaningful_saving(cost(item), best_cost):
            if components is None:
                continue
            _, _, cpu, ram, ssd = components(item)
            _, _, best_cpu, best_ram, best_ssd = components(distinct[0])
            if fps(item) < 0.80 * best_fps or not (
                (cpu and best_cpu and cpu >= 1.10 * best_cpu)
                or (ram and best_ram and ram > best_ram)
                or (ssd and best_ssd and ssd > best_ssd)
            ):
                continue
        selected.append(('performance_alternative', item))
    return selected

def target_variants(options,target,prefer_cpu_headroom=False,*,balanced=False):
    if not options:return []
    if prefer_cpu_headroom:
        options = prefer_platform_headroom(options, target)
    balance=lambda o:o[9] if len(o)>9 else 1
    reached=[o for o in options if o[3]>=target]
    first=(min(reached,key=lambda o:(o[2],-balance(o),-o[3],o[0].id,o[1].id)) if reached else
           max(options,key=lambda o:(o[3],-o[2],balance(o),-o[0].id,-o[1].id)))
    if balanced:
        def rank(option):
            cpu, gpu, cost, fps = option[:4]
            return gaming_build_rank(fps, getattr(gpu, 'raw_score', 0), cpu.raw_score, cost, target)

        first = balanced_build_choice(sorted(options, key=rank, reverse=True), target,
                                      fps=lambda o: o[3], cost=lambda o: o[2],
                                      cpu_mark=lambda o: o[0].raw_score, gpu_id=lambda o: o[1].id)
    if prefer_cpu_headroom:
        from app.services.gaming_selection import cpu_preference
        pool = reached or options
        # Prefer a stronger platform among builds meeting the target. If none
        # meets it, keep the highest available FPS as the first criterion.
        def rank(option):
            return (cpu_preference(option[0]) if reached else 0,
                    option[3], balance(option), getattr(option[1], "raw_score", 0), option[0].raw_score, -option[2])
        first = max(pool, key=rank)
    chosen=[('recommended',('Цель в бюджете' if reached else 'Рациональный вариант в бюджете') if balanced else 'Цель по модели' if reached else 'Ближе всего к цели в бюджете',
             'Учтены цель FPS и полная цена сборки.' if balanced else 'Подбор учитывает класс процессора, прогноз FPS и стоимость полной сборки.' if prefer_cpu_headroom else 'Минимальная сумма среди рассмотренных полных сборок, достигающих целевого прогноза FPS.' if reached else
             'Лучший найденный прогноз FPS в бюджете; целевой FPS не достигнут.',first)]
    frontier = performance_frontier(options, cost=lambda o: o[2], fps=lambda o: o[3])
    remaining=[o for o in frontier if (o[0].id,o[1].id)!=(first[0].id,first[1].id)]
    if balanced:
        remaining = [option for option in remaining
                     if option[3] - first[3] > FPS_DECISION_MARGIN
                     or meaningful_saving(option[2], first[2])]
    if remaining:
        best=max(remaining,key=lambda o:(o[3],-o[2],balance(o)))
        chosen.append(('performance','Больше FPS в бюджете','Другой вариант с максимальным найденным прогнозом FPS.',best))
        remaining=[o for o in remaining if (o[0].id,o[1].id)!=(best[0].id,best[1].id)]
    if remaining:
        value=max(remaining,key=lambda o:(o[3]/max(1,o[2]),o[3],-o[2],balance(o)))
        chosen.append(('value','FPS на рубль','Альтернатива с высоким расчётным FPS на рубль.',value))
    return chosen

def target_result_rank(result,target):
    forecast = result.get('fps_result')
    fps = forecast.get('average_fps') if forecast is not None else result.get('fps')
    cost = result['total_price']
    if result.get('objective') == 'balanced':
        metrics = result.get('hardware_metrics') or {}
        return gaming_build_rank(fps, metrics.get('gpu_g3d_mark'), metrics.get('cpu_passmark'), cost, target)
    fps = fps or 0
    if result.get('objective') == 'performance':
        from types import SimpleNamespace
        from app.services.gaming_selection import cpu_preference
        cpu = next((part['name'] for part in result.get('parts', []) if part.get('type') == 'CPU'), '')
        tier = cpu_preference(SimpleNamespace(name=cpu)) if fps >= target else 0
        metrics = result.get('hardware_metrics') or {}
        return (fps >= target, tier, fps, metrics.get('gpu_g3d_mark') or 0, -cost)
    return (fps>=target,-cost if fps>=target else fps,fps if fps>=target else -cost)
