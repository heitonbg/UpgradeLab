import { buildTrust, distinctBuilds, variantHeading, buildMetric, buildTargetSummary, compactPart } from '../../lib/buildPresentation'
import { Button } from '../ui/Button'

const labels = { CPU: 'CPU', GPU: 'GPU', memory: 'RAM', storage: 'SSD' }
const money = value => value.toLocaleString('ru-RU') + ' ₽'

export function BuildChoices({ choices: rawChoices, targetFps, onSelect, stretchChoices = [], onBudget, selected }) {
  const choices = distinctBuilds(rawChoices)
  const stretchCards = stretchChoices.map((choice, index) =>
    <BuildCard key={'stretch-' + index} choice={choice} targetFps={targetFps} onBudget={onBudget}/>)
  return <section className="build-choice-content" aria-label="Варианты сборки">
    {choices[0]?.gaming_fallback && <p role="status">Игровая сборка в заданном бюджете не найдена. Ниже — компьютер для повседневных задач.</p>}
    {choices[0]?.workload === 'gaming' && !choices[0]?.gaming_fallback && <p className="field-hint">Игровая цель · {targetFps} FPS</p>}
    <div className="build-choice-grid">
      {choices.map((choice, index) => <BuildCard key={choice.variant_key || index} choice={choice} targetFps={targetFps}
        recommended={index === 0 && !choice.gaming_fallback} selected={selected === choice.variant_key} onSelect={onSelect}/>)}
      {choices.length < 3 && stretchCards}
    </div>
    {choices.length === 3 && stretchCards.length > 0 &&
      <div className="build-choice-grid build-stretch-grid" aria-label="Вариант с доплатой">{stretchCards}</div>}
  </section>
}

function BuildCard({ choice, targetFps, recommended, selected, onSelect, onBudget }) {
  const metric = buildMetric(choice)
  const gaming = !choice.gaming_fallback && choice.workload === 'gaming' && Number.isFinite(targetFps)
  const reason = choice.recommendation_details?.short_reason
  const comparison = choice.recommendation_details?.comparison
  const difference = choice.over_budget ? choice.budget_shortfall : choice.price_difference_rub
  const title = choice.over_budget ? 'Полная сборка выше бюджета' :
    choice.gaming_fallback ? 'ПК для повседневных задач' : variantHeading(choice)
  return <article className={recommended ? 'build-choice-card recommended' : 'build-choice-card'}>
    <header className="build-card-heading">
      <h4>{title}</h4>
      {recommended && <span className="choice-tag">Рекомендуем</span>}
    </header>
    <div className="build-card-metrics">
      <div><span>{buildTrust(choice).kind === 'verified' ? 'Стоимость' : 'Предварительная стоимость'}</span><strong>{money(choice.total_price)}</strong></div>
      {Number.isFinite(difference) && difference !== 0 && <div>
        <span>{difference < 0 ? 'Экономия к рекомендации' : choice.over_budget ? 'Доплата к бюджету' : 'Доплата к рекомендации'}</span>
        <strong>{money(Math.abs(difference))}</strong>
      </div>}
      <div><span>{metric.label}</span><strong>{metric.value}</strong></div>
    </div>
    {gaming && <p className="field-hint">{buildTargetSummary(choice, targetFps, metric.kind === 'gaming' && Boolean(choice.fps_outlook))}</p>}
    {gaming && choice.recommendation_details?.modeled_limiting_component === 'GPU' &&
      <p className="field-hint">По игровой модели результат ограничивает видеокарта.</p>}
    {choice.game_forecasts?.length > 1 && <ul className="build-game-forecasts">{choice.game_forecasts.map(item =>
      <li key={item.game}>{item.game} · {item.fps == null ? 'Нет оценки' : (item.kind === 'measured_system_fps' ? '' : '≈') + Math.round(item.fps) + ' FPS'}</li>)}</ul>}
    <div className="choice-main-parts">
      {Object.entries(labels).map(([type, label]) => {
        const part = choice.parts.find(item => item.type === type)
        const value = part ? compactPart(part, choice) : type === 'GPU' && choice.integrated_graphics ? 'Встроенная' : null
        return value && <div key={type}><small>{label}</small><strong>{value}</strong></div>
      })}
    </div>
    {choice.actual_config?.socket && <p className="field-hint">Платформа · {choice.actual_config.socket} / {choice.actual_config.ram_type}</p>}
    {Number.isFinite(comparison?.fps_delta) && !comparison.fps_close && comparison.fps_delta !== 0 &&
      <p className="field-hint">{comparison.fps_delta > 0 ? '+' : ''}{comparison.fps_delta} FPS к основной сборке по сопоставимому прогнозу</p>}
    {comparison?.fps_delta>0&&comparison?.storage_gb>0&&comparison.storage_gb<comparison.base_storage_gb&&
      <p className="field-hint">SSD {comparison.storage_gb} ГБ. В основной сборке SSD {comparison.base_storage_gb} ГБ.</p>}
    {reason && !choice.gaming_fallback && (!gaming || !reason.includes('FPS')) && <p className="field-hint">{reason}</p>}
    {choice.over_budget && <p className="field-hint">Пересчёт проверит доступные предложения в новом бюджете.</p>}
    <WorkAssessment assessment={choice.work_assessment} short/>
    <Button type="button" variant="secondary" aria-pressed={choice.over_budget ? undefined : Boolean(selected)}
      onClick={() => choice.over_budget ? onBudget(choice.total_price) : onSelect(choice)}>
      {choice.over_budget ? 'Увеличить бюджет до ' + money(choice.total_price) + ' и пересчитать' : 'Посмотреть состав'}
    </Button>
  </article>
}

export function WorkAssessment({assessment, short=false}) {
 if(!assessment?.notes?.length)return null
 return <details className="field-hint build-work-assessment">
   <summary>{short&&assessment.backend ? 'Рабочие задачи · ' + assessment.backend : 'Соответствие рабочим задачам'}</summary>
   <ul>{assessment.notes.map(note=><li key={note}>{note}</li>)}</ul>
 </details>
}
