import { RecommendationDetails } from './RecommendationDetails'
import { buildTrust, distinctBuilds, variantHeading, buildMetric } from '../../lib/buildPresentation'
import { Button } from '../ui/Button'

const labels = { CPU: 'Процессор', GPU: 'Видеокарта', motherboard: 'Плата', memory: 'Память', storage: 'Накопитель', psu: 'Блок питания', case: 'Корпус', cooler: 'Кулер' }
const money = value => value.toLocaleString('ru-RU') + ' ₽'

export function BuildChoices({ choices:rawChoices, targetFps, onSelect, stretchChoices=[], onBudget }) {
  const choices=distinctBuilds(rawChoices)
  return <div className="build-choice-content">
    {choices.some(choice=>choice.purchase_ready===false || choice.status==='draft')&&<p className="field-hint build-choices-price-note">Цена предварительная. Уточните наличие и доставку перед покупкой.</p>}
    {choices[0]?.workload==='gaming'&&<p className="field-hint">Цель: {targetFps} FPS</p>}
    <div className="build-choice-grid">
      {choices.map((choice, index) => <article className={`build-choice-card ${index === 0 ? 'recommended' : ''}`} key={choice.variant_key || index} style={{'--card-index': index}}>
        <div className="choice-card-top"><span className="choice-tag">{index === 0 ? 'Наш выбор' : 'Альтернатива'}</span></div>
        <h4>{variantHeading(choice)}</h4>
        <div className="build-card-metrics">
          <div><span>{buildTrust(choice).kind==='verified'?'Стоимость':'Предварительная стоимость'}</span><strong>{money(choice.total_price)}</strong></div>
          <div><span>{buildMetric(choice).label}</span><strong>{buildMetric(choice).value}</strong></div>
        </div>
        {choice.recommendation_details&&<RecommendationDetails evidence={choice.recommendation_details} hideBudget showExpert={false}/>}
        {choice.game_forecasts?.length>1&&<ul className="build-game-forecasts">{choice.game_forecasts.map(item=><li key={item.game}>{item.game} · {item.fps==null?'Нет оценки':`${item.kind==='measured_system_fps'?'':'≈'}${Math.round(item.fps)} FPS`}</li>)}</ul>}
        {choice.integrated_graphics && <p className="field-hint">{choice.gaming_fallback && 'В этом бюджете предлагаем ПК для базовых задач. '}Этот ПК подойдёт для учёбы, браузера, документов и программирования.</p>}
        <div className="choice-main-parts">{choice.parts.filter(part => ['CPU','GPU','memory','storage'].includes(part.type)).map(part => <div key={part.type}><small>{part.type==='memory'?'RAM':part.type==='storage'?'SSD':labels[part.type]}</small><strong>{part.name}</strong></div>)}</div>
        <Button type="button" variant="secondary" onClick={() => onSelect(choice)}>Посмотреть состав</Button>
      </article>)}
    </div>
    {onBudget&&<StretchBuilds choices={stretchChoices} onBudget={onBudget}/>}
  </div>
}

export function StretchBuilds({choices=[],onBudget}) {
 if(!choices.length)return null
 return <section className="panel stretch-builds"><h2>Отдельный вариант выше бюджета</h2><p>Показан для сравнения. Он не укладывается в вашу сумму; достижение FPS основано на модели.</p>{choices.map((choice,index)=><article key={index}><h3>{choice.title}</h3><p>Предварительно {money(choice.total_price)} · нужно добавить {money(choice.budget_shortfall)}</p><p>{buildMetric(choice).label}: {buildMetric(choice).value} · {choice.actual_config?.ram_type}</p><ul>{choice.parts.map(part=><li key={part.type}>{labels[part.type]||part.type}: {part.name} · {money(part.price)}</li>)}</ul><Button type="button" variant="secondary" onClick={()=>onBudget(choice.total_price)}>Установить бюджет {money(choice.total_price)} и пересчитать</Button></article>)}<p className="field-hint">Проверен ограниченный диапазон увеличения бюджета. Это найденный вариант, а не доказанный минимум доплаты. Цены и наличие требуют сверки.</p></section>
}
