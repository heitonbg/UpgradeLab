const money = value => Number.isFinite(value) ? value.toLocaleString('ru-RU') + ' ₽' : 'неизвестна'
const basisLabels = {
  recommended_requirements: 'Для сравнения использованы рейтинги CPU и видеокарт из рекомендованных требований. Достижение цели FPS не подтверждено.',
  target_fps_value_in_budget: 'Учитываются цена всей сборки, достижение цели и отдача от доплаты.',
  workload_value: 'Учитываются ресурсы для заявленных задач и полная цена ПК.',
  target_fps_then_complete_cost: 'Варианты, достигшие цели, сравниваются по полной цене.',
  target_fps_platform_tier_and_performance: 'При выборе учитывались класс процессора и прогноз FPS в бюджете.',
  cpu_mark: 'Рабочий подбор по CPU Mark.',
  gpu_work_mark: 'Рабочий подбор с приоритетом G3D Mark.',
}
const exclusionLabels = {
  platform: 'Нет подходящей платы и памяти',
  power_or_cooling: 'Нет подходящего питания или охлаждения',
  budget: 'Полная стоимость превышает бюджет',
  physical_fit: 'Детали не помещаются в корпус',
}
export function RecommendationDetails({ evidence, fpsDetails, hideBudget = false, showExpert = true }) {
  if (!evidence) return null
  const { comparison, budget_remaining: remaining } = evidence
  const search = evidence.search_limits
  const limited = search?.time_limit_reached || search?.profiles?.some(profile=>profile.time_limit_reached)
  return <section className="recommendation-details">
    {!hideBudget && Number.isFinite(remaining) && <p>{remaining >= 0 ? 'Останется в бюджете' : 'Понадобится доплатить'} · {money(Math.abs(remaining))}</p>}
    {comparison && Number.isFinite(comparison.extra_price) && <p>
      {comparison.extra_price === 0 ? 'Цена как у первого варианта' : (comparison.extra_price > 0 ? 'Дороже первого на ' : 'Дешевле первого на ') + money(Math.abs(comparison.extra_price))}
      {Number.isFinite(comparison.fps_delta) && <> · {comparison.fps_delta === 0 || comparison.fps_close ? 'Сопоставимый прогноз FPS' : (comparison.fps_delta > 0 ? '+' : '') + comparison.fps_delta + ' FPS'}</>}
      {comparison.socket && comparison.base_socket && comparison.socket !== comparison.base_socket && <> · {comparison.socket} вместо {comparison.base_socket}</>}
    </p>}
    {evidence.short_reason && <p className="field-hint">{evidence.short_reason}</p>}
    {showExpert&&<details>
      <summary>Подробнее о подборе</summary>
      {basisLabels[evidence.basis] && <p>{basisLabels[evidence.basis]}</p>}
      {evidence.game_requirements?.map(ref => (
        <div key={ref.game}>
          <strong>{ref.game} · рекомендованные требования</strong>
          <ul>
            <li>Процессор · {ref.cpu}</li>
            <li>Видеокарта · {ref.gpu}</li>
            {Number.isFinite(ref.ram_gb) && <li>Оперативная память · {ref.ram_gb} ГБ</li>}
          </ul>
          {/^https:\/\/(store\.steampowered\.com|pcgamebenchmarks\.com)\//i.test(ref.source_url) &&
            <a href={ref.source_url} target="_blank" rel="noopener noreferrer">
              {ref.source_url.includes('steampowered.com') ? 'Требования в Steam' : 'Данные PCGameBenchmarks'}
            </a>}
        </div>
      ))}
      {evidence.limiting_component && <p>Ограничение FPS: {evidence.limiting_component === 'GPU' ? 'видеокарта' : evidence.limiting_component === 'CPU' ? 'процессор' : 'смешанная нагрузка'}.</p>}
      {evidence.modeled_limiting_component&&!evidence.limiting_component&&<p>По модели ограничивает {evidence.modeled_limiting_component==='GPU'?'видеокарта':'процессор'}. Это оценка по профилю игры.</p>}
      {limited && <p>Поиск остановлен по времени. Другие варианты могли остаться вне перебора.</p>}
      <p>Перед покупкой проверьте совместимость, цену и наличие деталей.</p>
      {fpsDetails}
    </details>}
  </section>
}
