from dataclasses import dataclass, field
from app.core.constants import GAME_PROFILES
from app.schemas.calculate import AIOption, Bottleneck, CalcMode, GameName
from app.services.performance import cpu_capacity, gpu_capacity, estimate_fps, fps_outlook, cs2_cpu_basis


def meaningful_upgrade(current_fps, after_fps):
    """Do not recommend spending money for rounding noise or tiny sidegrades."""
    return after_fps-current_fps >= max(5, current_fps*.05)


def rank_unlimited_upgrades(options, current_fps):
    """Use the FPS shown to the user. Keep one unpriced option at most."""
    from app.services.automatic_builds import legacy_entry_gpu

    options = [item for item in options if not item.get('platform_only')
               and not (item.get('component') == 'GPU' and legacy_entry_gpu(item['name']))
               and not any(part.get('type') == 'GPU' and legacy_entry_gpu(part.get('name', ''))
                           for part in item.get('parts', []))]
    if current_fps is None:
        return [item for item in options if item.get('technical_only')][:3], None

    def forecast(item):
        return ((item.get('fps_result') or {}).get('after') or {}).get('average_fps')

    def price(item):
        quote = item.get('upgrade_price') or item.get('price_quote') or {}
        if item.get('kind') == 'platform':
            return item.get('price') if item.get('selection_allowed') else None
        return quote.get('avg_price') if quote.get('is_purchase_quote') else None

    candidates = [item for item in options if forecast(item) is not None
                  and meaningful_upgrade(current_fps, forecast(item))]
    priced = sorted((item for item in candidates if price(item)),
                    key=lambda item: (-forecast(item), price(item), item['id']))
    unknown = sorted((item for item in candidates if not price(item)),
                     key=lambda item: (-forecast(item), item['id']))
    if unknown:
        unknown[0]['price_unconfirmed'] = True
    if not priced:
        return unknown[:1], None
    import math
    cheapest_price = min(price(item) for item in priced)
    best = max(priced, key=lambda item: (
        math.log(max(1, forecast(item) - current_fps)) - .45 * math.log(price(item) / cheapest_price),
        -price(item)))
    shown = [best]
    # Avoid padding the list with near duplicates or much slower replacements.
    for item in priced:
        if item is best:
            continue
        fps = forecast(item)
        reaches_goal = fps >= max(forecast(best) + max(5, forecast(best) * .05), current_fps + 5)
        if (reaches_goal or fps - current_fps >= (forecast(best) - current_fps) / 2
                and all(abs(fps - forecast(other)) >= max(5, fps * .05) for other in shown)):
            shown.append(item)
        if len(shown) == 3:
            break
    if unknown and meaningful_upgrade(forecast(best), forecast(unknown[0])):
        shown = [*shown[:2], unknown[0]]
    return shown, best


@dataclass(frozen=True)
class CalculateResult:
    bottleneck: Bottleneck
    current_fps: int
    upgraded_fps: int
    recommendation: str
    avg_price: int
    within_budget: bool = False
    upgrade_component: str | None = None
    ai_warning: str | None = None
    current_component_price: int = 0
    total_budget: int | None = None
    mode: str = "budget_only"
    is_maxed_out: bool = False
    upgrade_id: int | None = None
    upgrade_name: str | None = None
    alternatives: list[dict] = field(default_factory=list)
    limiting_explanation: str = ''


def calculate(
    *,
    cpu_raw: int,
    gpu_raw: int,
    game: GameName,
    mode: CalcMode,
    budget: int | None = None,
    cpu_price: int = 0,
    gpu_price: int = 0,
    cpu_socket: str | None = None,
    cpu_name: str = "",
    gpu_name: str = "",
    gpu_vram: int | None = None,
    ram_type: str | None = None,
    ram_channels: int | None = None,
    all_cpus: list[dict] | None = None,
    all_gpus: list[dict] | None = None,
    all_rams: list[dict] | None = None,
    ai_mode: AIOption = AIOption.OFF,
    sell_mode: str = "budget_only",
    target_fps: int = 60,
    selected_upgrade_id: int | None = None,
) -> CalculateResult:
    profile = GAME_PROFILES[game][mode]

    # RAM affects compatibility and cost, not the FPS model.
    ram_boost = 1.0
    
    # Memory affects CPU throughput; it must not increase a GPU-limited result.
    cpu_cap = cpu_capacity(cpu_raw, cpu_name, game, mode, ram_boost)
    gpu_cap = gpu_capacity(gpu_raw, gpu_name, game, mode)
    bottleneck = Bottleneck.CPU if cpu_cap < gpu_cap else Bottleneck.GPU
    current_fps = estimate_fps(cpu_raw, gpu_raw, gpu_name, game, mode, ram_boost, cpu_name)
    close = max(cpu_cap, gpu_cap) / max(1, min(cpu_cap, gpu_cap)) < 1.15
    limiting_explanation = ('Возможности CPU и GPU близки: ограничение может меняться по сценам. ' if close else '')

    current_component_price = 0
    if sell_mode == "budget_plus_sell":
        current_component_price = (cpu_price if bottleneck is Bottleneck.CPU else gpu_price) or 0
    total_budget = None if budget is None else budget + current_component_price

    compatible_cpus = [c for c in (all_cpus or []) if cpu_socket and "BGA" not in cpu_socket.upper()
                       and c.get("socket") == cpu_socket and cpu_capacity(c.get('raw_score', 0), c.get('name', ''), game, mode, ram_boost) > cpu_cap]
    from app.services.builds import desktop_gpu
    better_gpus = [g for g in (all_gpus or []) if desktop_gpu(g.get("name", "")) and
                   g.get('raw_score', 0) >= gpu_raw * 1.10
                   and gpu_capacity(g.get('raw_score', 0), g.get('name', ''), game, mode) > gpu_cap]
    is_maxed_out = not compatible_cpus and not better_gpus
    upgraded_fps = current_fps

    # 4. Формируем умные рекомендации
    if is_maxed_out:
        rec = (
            f"Для игры {game.value} ({mode.value}) в текущем каталоге нет более быстрых "
            f"комплектующих, подходящих для этой сборки."
        )
    elif bottleneck is Bottleneck.CPU:
        rec = (
            f"По ориентировочной модели в режиме «{mode.value}» для игры {game.value} "
            "производительность ограничивает CPU. Проверьте игровые тесты и загрузку компонентов перед заменой."
        )
    else:
        rec = (
            f"По ориентировочной модели в режиме «{mode.value}» для игры {game.value} "
            "производительность ограничивает GPU. Сначала сравните игровые тесты и снижение графических настроек."
        )

    # 5. Проверка VRAM для нейросетей
    ai_warning = None
    if ai_mode != AIOption.OFF and gpu_vram is not None:
        if ai_mode is AIOption.HEAVY:
            # Training, большие LLM, ComfyUI с большими моделями
            if gpu_vram < 8:
                ai_warning = (
                    "Для тяжёлых ИИ-задач (training, большие LLM, ComfyUI) "
                    f"требуется минимум 8 ГБ VRAM. У вас {gpu_vram} ГБ — "
                    "ожидайте ошибки 'Out of memory' на моделях крупнее 3B параметров. "
                    "Рекомендуется GPU с 12+ ГБ."
                )
            elif gpu_vram < 12:
                ai_warning = (
                    "Для тяжёлых ИИ-задач ваш GPU с {vram} ГБ VRAM "
                    "может быть ограничен. Модели крупнее 7B параметров "
                    "не поместятся в память. Для Stable Diffusion XL и локальных LLM "
                    "рекомендуется 12+ ГБ."
                ).format(vram=gpu_vram)
            else:
                ai_warning = (
                    f"Ваш GPU с {gpu_vram} ГБ VRAM подходит для большинства "
                    "ИИ-задач: Stable Diffusion, локальные LLM до 13B параметров. "
                    "Для training и моделей крупнее 30B рекомендуется 24+ ГБ."
                )
        else:  # LIGHT
            if gpu_vram < 4:
                ai_warning = (
                    "Для работы с нейросетями (Stable Diffusion, локальные LLM) "
                    f"требуется минимум 4 ГБ VRAM. У вас {gpu_vram} ГБ — "
                    "будут ограничения по размеру моделей. "
                    "Рекомендуется GPU с 6+ ГБ VRAM."
                )
            elif gpu_vram < 6:
                ai_warning = (
                    f"Ваш GPU с {gpu_vram} ГБ VRAM — минимальный порог "
                    "для нейросетей. Stable Diffusion запустится, "
                    "но только с базовыми настройками и малым разрешением. "
                    "Для комфортной работы нужно 8+ ГБ."
                )
            elif gpu_vram < 8:
                ai_warning = (
                    f"Ваш GPU с {gpu_vram} ГБ VRAM подходит для лёгких ИИ-задач: "
                    "Stable Diffusion 1.5, малые LLM (до 3B). "
                    "Для SDXL и моделей крупнее — рекомендуется 8+ ГБ."
                )
            else:
                ai_warning = (
                    f"Ваш GPU с {gpu_vram} ГБ VRAM подходит для нейросетей: "
                    "Stable Diffusion 1.5 и XL, локальные LLM до 7B параметров."
                )

    # Evaluate actual replacement outcomes, then apply the cash + resale budget.
    has_budget_limit = budget is not None
    search_budget = total_budget

    def fps_for(item):
        if bottleneck is Bottleneck.CPU:
            return estimate_fps(item['raw_score'], gpu_raw, gpu_name, game, mode, ram_boost, item.get('name', ''))
        return estimate_fps(cpu_raw, item['raw_score'], item['name'], game, mode, ram_boost, cpu_name)

    def fps_limiter_for(item):
        if bottleneck is Bottleneck.CPU:
            cpu_cap = cpu_capacity(item['raw_score'], item.get('name', ''), game, mode, ram_boost)
            gpu_cap = gpu_capacity(gpu_raw, gpu_name, game, mode)
        else:
            cpu_cap = cpu_capacity(cpu_raw, cpu_name, game, mode, ram_boost)
            gpu_cap = gpu_capacity(item['raw_score'], item['name'], game, mode)
        return 'CPU' if cpu_cap <= gpu_cap else 'GPU'

    candidates = [item for item in (compatible_cpus if bottleneck is Bottleneck.CPU else better_gpus)
                  if meaningful_upgrade(current_fps, fps_for(item))]
    if bottleneck is Bottleneck.CPU:
        from app.services.offers import signature
        current_signature = signature(cpu_name, 'CPU')
        unique_candidates = {}
        for item in candidates:
            model_signature = signature(item.get('name', ''), 'CPU')
            if current_signature and model_signature == current_signature:
                continue
            identity = model_signature or f"{item.get('name', '').casefold()}:{item.get('id')}"
            previous = unique_candidates.get(identity)
            if previous is None or (item.get('raw_score', 0), -(item.get('id') or 0)) > (
                    previous.get('raw_score', 0), -(previous.get('id') or 0)):
                unique_candidates[identity] = item
        candidates = list(unique_candidates.values())
    if game == GameName.CS2 and bottleneck is Bottleneck.CPU and cs2_cpu_basis(cpu_name):
        based = [item for item in candidates if cs2_cpu_basis(item.get('name', ''))]
        candidates = based or candidates

    def has_purchase_price(item):
        return bool(item.get('avg_price') and not item.get('price_is_reference'))

    affordable = [item for item in candidates if has_purchase_price(item) and
                  (not has_budget_limit or item['avg_price'] <= search_budget)]
    from app.services.performance_frontier import performance_frontier
    affordable = performance_frontier(affordable, cost=lambda item: item['avg_price'], fps=fps_for)
    unknown = [item for item in candidates if not has_purchase_price(item) and
               (not has_budget_limit or search_budget > 0)]
    stretch = [item for item in candidates if has_purchase_price(item) and
               has_budget_limit and item['avg_price'] > search_budget]
    stretch = performance_frontier(stretch, cost=lambda item: item['avg_price'], fps=fps_for)
    eligible = [*affordable, *unknown]

    def choose(items):
        if not has_budget_limit:
            from math import log
            priced = [item for item in items if has_purchase_price(item)]
            if priced:
                lowest = min(item['avg_price'] for item in priced)
                return max(priced, key=lambda item: (
                    log(max(1, fps_for(item) - current_fps)) - .45 * log(item['avg_price'] / lowest),
                    -item['avg_price']))
            return max(items, key=fps_for)
        reached = [item for item in items if fps_for(item) >= target_fps and has_purchase_price(item)]
        if reached:
            return min(reached, key=lambda item: (item['avg_price'], -fps_for(item), item['raw_score']))
        return max(items, key=lambda item: (fps_for(item), -(item.get('avg_price') or float('inf')),
                                            -item['raw_score']))

    # Unknown-price cards can be explored, but cannot be an automatic budgeted
    # purchase recommendation.
    recommended = choose(affordable) if affordable else choose(unknown) if unknown and not has_budget_limit else None
    chosen = recommended
    if selected_upgrade_id:
        selectable = candidates if sell_mode != 'budget_plus_sell' else [
            item for item in candidates if has_purchase_price(item) and
            (not has_budget_limit or item['avg_price'] <= search_budget)]
        chosen = next((item for item in selectable if item.get('id') == selected_upgrade_id
                       and (sell_mode != 'budget_plus_sell' or has_purchase_price(item))), None)
        if chosen is None:
            from fastapi import HTTPException
            raise HTTPException(400, 'Выбранный вариант больше не доступен для этого расчёта. Повторите расчёт.')

    already_reached = current_fps >= target_fps
    if already_reached and not selected_upgrade_id:
        chosen = None
        rec = f'Текущий прогноз {current_fps} FPS достигает цели {target_fps} FPS. Покупка для этой цели по модели не требуется.'
    elif chosen:
        amount = chosen.get('avg_price')
        label = f" ({amount:,} ₽)" if amount else " (цена неизвестна)"
        rec += f" {'Выбранный' if selected_upgrade_id else 'Рекомендуемый'} апгрейд: {chosen['name']}{label}."
        if has_budget_limit and not amount:
            rec += ' Цена неизвестна: соответствие бюджету не подтверждено.'
        if chosen.get('price_is_reference'):
            rec += ' Указан справочный ориентир PassMark; наличие и текущая цена не подтверждены.'
        after = fps_for(chosen)
        rec += (f' По центральному прогнозу {after} FPS цель {target_fps} FPS достигнута.'
                if after >= target_fps else
                f' Цель {target_fps} FPS не достигнута: прогноз {after} FPS. Показан доступный прирост, а не обещание целевого FPS.')
    else:
        rec += f' Центральный прогноз {current_fps} FPS; цель {target_fps} FPS не достигнута.'
        if stretch:
            cheapest = min(item['avg_price'] for item in stretch)
            rec += f' Известные цены подходящих замен начинаются от {cheapest:,} ₽; после учёта продажи доступно {search_budget:,} ₽.'
        else:
            rec += ' Существенная замена с известной ценой в бюджете не найдена.'
            if unknown:
                if any(item.get('price_is_reference') for item in unknown):
                    rec += ' Есть сохранённые ориентиры PassMark, но текущие предложения и соответствие бюджету не подтверждены.'
                else:
                    rec += ' Для вариантов без цены соответствие бюджету не подтверждено.'

    if ram_type and ram_channels == 1:
        rec += ' Проверьте возможность двухканального режима RAM на вашей плате.'
    if ram_type == 'DDR3':
        rec += ' Замена памяти на DDR4/DDR5 может потребовать новую материнскую плату.'

    # Retain one useful priced option outside the budget, clearly labelled and
    # disabled for selection. Do not make a higher-budget purchase look affordable.
    best = choose(eligible) if eligible else None
    if eligible:
        best = max(eligible, key=lambda item: (fps_for(item), -(item.get('avg_price') or float('inf'))))
    extra = choose(stretch) if stretch else None
    value = max(affordable, key=lambda item: (
        (fps_for(item) - current_fps) / item['avg_price'], fps_for(item)), default=None)
    ordered = [chosen, recommended, extra, value, best, *sorted(eligible, key=lambda item: (
        item.get('avg_price') or float('inf'), -fps_for(item)))]
    alternatives, seen = [], set()
    for item in ordered:
        if item is None:
            continue
        identity = item.get('id') or item['name']
        if identity in seen:
            continue
        seen.add(identity)
        fps = fps_for(item)
        amount = item.get('avg_price')
        reference_only = bool(item.get('price_is_reference'))
        shortfall = max(0, amount - search_budget) if amount and has_budget_limit and not reference_only else None if reference_only else 0
        card_gpu = item['name'] if bottleneck is Bottleneck.GPU else gpu_name
        alternatives.append({
            'id': item.get('id'), 'name': item['name'], 'component': bottleneck.value,
            'price': amount, 'fps': fps, 'fps_outlook': fps_outlook(fps, card_gpu, game, mode),
            'gain': fps-current_fps, 'target_reached': fps >= target_fps,
            'fps_limited_by': fps_limiter_for(item),
            'price_is_reference': reference_only,
            **({'cpu_model_fps': round(cpu_capacity(item['raw_score'], item.get('name', ''), game, mode, ram_boost)
                                  * GAME_PROFILES[game][mode]['overhead'])}
               if bottleneck is Bottleneck.CPU else {}),
            'resale_value': current_component_price,
            'net_cost': max(0, amount-current_component_price) if amount else None,
            'budget_shortfall': shortfall,
            'selection_allowed': not reference_only and not bool(shortfall),
        })
        if len(alternatives) == (3 if has_budget_limit else 8):
            break

    upgraded_fps = fps_for(chosen) if chosen else current_fps
    # Describe the chosen real candidate; a hypothetical +25% score is not an upgrade.
    if chosen:
        predicted_after = fps_for(chosen)
        gain = predicted_after - current_fps
        percent = f" ({gain / current_fps * 100:+.1f}%)" if current_fps > 0 else ''
        component = 'CPU' if bottleneck is Bottleneck.CPU else 'GPU'
        limiting_explanation += (f"Замена {component} на {chosen['name']}: "
            f"{current_fps} → {predicted_after} FPS, изменение {gain:+} FPS{percent}. "
            'Остальной состав сохраняется в рамках расчёта. Это прогноз модели, не игровой замер.')
    else:
        limiting_explanation += 'Конкретная замена не выбрана; прирост FPS для апгрейда не подтверждён.'

    return CalculateResult(
        bottleneck=bottleneck, current_fps=current_fps, upgraded_fps=upgraded_fps,
        recommendation=rec, avg_price=(chosen.get('avg_price') or 0) if chosen and has_purchase_price(chosen) else 0,
        within_budget=bool(chosen and has_purchase_price(chosen) and has_budget_limit),
        upgrade_component=(chosen['name'] + (f" ({chosen['avg_price']:,} ₽)" if has_purchase_price(chosen)
                           else ' (цена неизвестна)')) if chosen else None,
        ai_warning=ai_warning, current_component_price=current_component_price,
        total_budget=total_budget, mode=sell_mode, is_maxed_out=is_maxed_out,
        upgrade_id=chosen.get('id') if chosen else None,
        upgrade_name=chosen['name'] if chosen else None,
        alternatives=alternatives, limiting_explanation=limiting_explanation,
    )
