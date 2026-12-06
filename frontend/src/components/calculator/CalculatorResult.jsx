import { offerLink } from '../../lib/shoppingList'
import { RecommendationDetails } from './RecommendationDetails'
import { saveAndShareBuild } from '../../lib/share'
import { useEffect, useState } from 'react'
import { FpsComparison } from './FpsComparison'
import { AdaptiveFpsDetails } from './FpsEvidence'
import { Button } from '../ui/Button'
import { upgradePrice } from '../../lib/upgradeResult'
import { PriceEvidence } from './UpgradeChoices'

export function CalculatorResult({ result, onFind, onSave, onCompare, onResolveResale, onSetResalePrice, saleMode = 'component', onSaleModeChange, revealParts = false, onPartsRevealed }) {
  const [packageOpen, setPackageOpen] = useState(false)
  const [salePrice, setSalePrice] = useState('')
  const [platformSale, setPlatformSale] = useState(() => String(result?.config?.expected_platform_sale_price ?? ''))
  const [shareNotice,setShareNotice]=useState(''),[sharing,setSharing]=useState(false)
  const hasBuyingParts = Boolean(result?.upgrade_parts?.length || result?.upgrade_name)
  useEffect(()=>{
    if (!result) return
    const value=result.config?.expected_sale_price ?? result.resale_price?.avg_price
    setSalePrice(value == null ? '' : String(value))
  },[result?.bottleneck,result?.config?.expected_sale_price,result?.resale_price?.avg_price])
  useEffect(()=>{
    const value=result?.config?.expected_platform_sale_price
    setPlatformSale(value == null ? '' : String(value))
  },[result?.config?.expected_platform_sale_price])
  useEffect(()=>{
    if (!revealParts || !hasBuyingParts) return
    setPackageOpen(true)
    requestAnimationFrame(()=>document.getElementById('upgrade-shopping-list')?.scrollIntoView({behavior:'smooth',block:'start'}))
    onPartsRevealed?.()
  },[revealParts, hasBuyingParts, onPartsRevealed])
  if (!result) return null
  const price = upgradePrice(result)
  const needsUpgrade = !(result.target_reached === true && !result.upgrade_name)
  const resaleEstimate = (result.upgrade_kind === 'platform' ? result.config?.expected_platform_sale_price
    : result.config?.expected_sale_price ?? result.resale_price?.avg_price) ?? null
  const formatMoney = amount => amount.toLocaleString('ru-RU') + ' ₽'
  const quote = result.upgrade_price
  const offerUrl = quote?.is_purchase_quote ? offerLink(quote.price_url) : ''
  const buyingParts = result.upgrade_parts?.length ? result.upgrade_parts
    : result.upgrade_name ? [{
        type: result.bottleneck || 'replacement',
        name: result.upgrade_name,
        price: price.amount,
        price_source: quote?.price_source,
        price_url: offerUrl,
      }] : []
  const partSourceLabel = part => {
    const source = String(part?.price_source || '').toLowerCase()
    if (source.includes('регард') || source.includes('regard')) return 'В Регард'
    if (source.includes('e2e4')) return 'В E2E4'
    if (source.includes('бирж') || source.includes('upgradelab') || source.includes('avito')) return 'К объявлению'
    return 'К источнику'
  }
  const oldName = result.bottleneck === 'CPU' ? result.cpuName : result.gpuName
  const platformOption = (result.alternatives || [])
    .filter(item => item.kind === 'platform')
    .sort((a, b) => (a.budget_shortfall || 0) - (b.budget_shortfall || 0))[0]
  const fpsValue = (value, evidence) => value == null ? '—' : (evidence?.result_type==='measured_system_fps'?'':'≈')+value
  const chart = <FpsComparison result={result}/>
  const fpsDetails = result.fps_result || result.fps_v4_evidence
  async function shareResult(){setSharing(true);try{const parts=[{category:'Процессор',name:result.cpuName||'CPU',price:null,url:'',image_url:''},{category:'Видеокарта',name:result.gpuName||'GPU',price:null,url:'',image_url:''},...(result.upgrade_name?[{category:'Выбранный апгрейд',name:result.upgrade_name,price:result.avg_price??null,url:result.upgrade_price?.price_url||'',image_url:''}]:[])];await saveAndShareBuild({v:1,parts,game:result.game||result.config?.game||null,fps:result.upgraded_fps??null,current_fps:result.current_fps??null});setShareNotice('Снимок расчёта сохранён. Ссылка скопирована.')}catch(error){setShareNotice(error.message)}finally{setSharing(false)}}
  function submitSalePrice(event) {
    event.preventDefault()
    if(salePrice===''||!Number.isSafeInteger(Number(salePrice))||Number(salePrice)<0)return
    onSetResalePrice?.(Number(salePrice))
  }
  if (result.current_fps == null && result.fps_result?.current?.average_fps == null) return <section className="panel upgrade-result">
    <h2>Не удалось получить результат</h2>
    <p className="result-note">{result.recommendation}</p>
    {result.recommendation_details
      ? <RecommendationDetails evidence={result.recommendation_details} parts={result.upgrade_parts} fpsDetails={<AdaptiveFpsDetails inline result={result.fps_result}/>}/>
      : <AdaptiveFpsDetails result={result.fps_result||result.fps_v4_evidence}/>}
  </section>
  return <section className="panel upgrade-result">
    {result.local_search_empty && <p className="field-hint">В вашем городе подходящих предложений не найдено.</p>}
    <h2>{!result.upgrade_name && result.target_reached === true ? 'Цель достигнута по модели' : result.upgrade_kind === 'platform' ? 'Апгрейд со сменой платформы' : !result.upgrade_name && platformOption ? 'Есть вариант полной смены платформы' : !result.upgrade_name ? 'Подходящий апгрейд не найден' : 'Рекомендация по апгрейду'}</h2>
    {!result.upgrade_name && <p className="field-hint">{platformOption
      ? `Полный комплект платформы стоит ${Number(platformOption.price).toLocaleString('ru-RU')} ₽. ${(result.config?.expected_platform_sale_price ?? 0) > 0 ? 'С учётом предполагаемой выручки ' : ''}${platformOption.selection_allowed ? 'Комплект укладывается в бюджет.' : `не хватает ${Number(platformOption.cash_shortfall ?? platformOption.budget_shortfall ?? 0).toLocaleString('ru-RU')} ₽.`} Видеокарта остаётся прежней, поэтому этот вариант сам по себе не гарантирует целевой FPS.`
      : result.recommendation || 'По доступным данным подходящий вариант пока не найден. Проверьте бюджет и доступность предложений.'}</p>}
    {result.upgrade_name && <dl className="build-hardware-facts">
      <div><dt>Собственный бюджет</dt><dd>{result.config?.budget == null ? 'Без ограничения' : formatMoney(result.config.budget)}</dd></div>
      <div><dt>Ожидаемая выручка</dt><dd>{resaleEstimate == null ? 'Не указана' : formatMoney(resaleEstimate)}</dd></div>
      {price.amount != null && resaleEstimate != null && <div><dt>Расходы после предполагаемой продажи</dt><dd>{formatMoney(Math.max(0, price.amount - resaleEstimate))}</dd></div>}
    </dl>}
    {price.visible && <div className="upgrade-purchase-summary">
      <div><span className="field-hint">{result.upgrade_kind==='platform'?'Выбранная платформа':'Выбранный компонент'}</span><strong>{result.upgrade_name}</strong></div>
      <div className="upgrade-purchase-price"><strong>{price.amount!==null?price.amount.toLocaleString('ru-RU')+' ₽':'Цена пока не найдена'}</strong>{price.amount!==null&&<PriceEvidence quote={price.quote} hideLink compact/>}</div>
    </div>}
    <div className="upgrade-fps-summary">
      <span>{result.upgraded_fps==null?'Текущая система':'До и после апгрейда'}</span>
      <strong>{fpsValue(result.current_fps,result.fps_result?.current)}{result.upgraded_fps!=null&&` → ${fpsValue(result.upgraded_fps,result.fps_result?.after)}`} FPS</strong>
      {result.target_fps!=null&&<small>Цель {result.target_fps} FPS{result.target_reached===true?' · достигнута по оценке':result.target_reached===false?' · пока не достигнута':''}</small>}
    </div>

    {result.compatibility_notes?.length>0&&<p className="field-hint">Перед покупкой уточните совместимость деталей, наличие и доставку.</p>}
    {result.recommendation_details
      ? <RecommendationDetails evidence={result.recommendation_details} fpsDetails={<>{chart}<AdaptiveFpsDetails inline result={fpsDetails}/></>}/>
      : <details className="fps-evidence"><summary>Данные расчёта</summary>{chart}<AdaptiveFpsDetails inline result={fpsDetails}/></details>}
    <div className="result-actions">
      {buyingParts.length>0&&<Button type="button" onClick={()=>setPackageOpen(open=>!open)} aria-expanded={packageOpen} aria-controls="upgrade-shopping-list">{packageOpen?'Скрыть комплект':'Посмотреть комплект апгрейда'}</Button>}
      {onCompare&&<Button type="button" variant="secondary" onClick={onCompare}>Сравнить варианты</Button>}
      {onSave&&<Button type="button" variant="secondary" onClick={onSave}>Сохранить расчёт</Button>}
    </div>
    {packageOpen&&<section id="upgrade-shopping-list" className="upgrade-shopping-list"><h3>Комплектующие для выбранного варианта</h3>
      <ul className="upgrade-package-parts result-package-parts">{buyingParts.map((part,index)=><li key={`${part.type}-${index}`}><span>{part.name}<small>{part.price==null?'Цена неизвестна':`${Number(part.price).toLocaleString('ru-RU')} ₽`}</small></span>{offerLink(part.price_url) ? <a className="secondary-btn" href={offerLink(part.price_url)} target="_blank" rel="noopener noreferrer">{partSourceLabel(part)} ↗</a> : <Button type="button" variant="secondary" onClick={()=>onFind?.({search:part.name})}>Искать деталь</Button>}</li>)}</ul>
    </section>}
    {needsUpgrade && <section className="upgrade-resale-panel" aria-labelledby="upgrade-resale-title">
      <h3 id="upgrade-resale-title">Учесть продажу старых деталей</h3>
      <p className="field-hint">Укажите примерную сумму, которую планируете получить. Подбор покажет, какие варианты укладываются в бюджет.</p>
      <div className="upgrade-resale-modes" role="group" aria-label="Что продаёте">
        <button type="button" aria-pressed={saleMode==='component'} className={saleMode==='component'?'selected':''} disabled={result.bottleneck == null} onClick={()=>onSaleModeChange?.('component')}>Одну деталь</button>
        <button type="button" aria-pressed={saleMode==='platform'} className={saleMode==='platform'?'selected':''} onClick={()=>onSaleModeChange?.('platform')}>Комплект / смену платформы</button>
      </div>
      {saleMode==='platform' ? <form className="result-note resale-price-form" onSubmit={event=>{event.preventDefault();if(platformSale!==''&&Number.isSafeInteger(Number(platformSale))&&Number(platformSale)>=0)onSetResalePrice?.(Number(platformSale),true)}}>
        <p>Введите общую сумму за старые CPU, материнскую плату и память. При переходе можно сменить платформу с DDR3 или DDR4 на DDR5, если подходят комплектующие и бюджета хватает. Кулер и другие детали заменяются только при необходимости.</p>
        <div className="resale-price-controls"><label>Ожидаемая выручка за комплект, ₽<input id="platform-sale-input" type="number" min="0" max="10000000" step="100" required value={platformSale} onChange={event=>setPlatformSale(event.target.value)} placeholder="Например, 15 000"/></label><Button type="submit">Показать варианты платформы</Button></div>
        <small>Это ваша оценка, а не подтверждённая цена продажи. Расчёт учтёт её только как потенциальную выручку.</small>
        {result.platform_upgrade_note&&<p className="field-hint">{result.platform_upgrade_note}</p>}
      </form> : result.bottleneck != null && (result.mode !== 'budget_plus_sell' || result.resale_status === 'unavailable') && <form className="result-note upgrade-budget resale-price-form" onSubmit={submitSalePrice}>
      <div><strong>{oldName}</strong></div>
      {result.resale_price?.price_origin === 'market_median' && <p className="field-hint">Ориентир UpgradeLab: медиана {result.resale_price.avg_price.toLocaleString('ru-RU')} ₽ по {result.resale_price.sample_count} активным объявлениям за 30 дней{result.resale_price.min_price_rub!=null&&result.resale_price.max_price_rub!=null?` (диапазон ${result.resale_price.min_price_rub.toLocaleString('ru-RU')}–${result.resale_price.max_price_rub.toLocaleString('ru-RU')} ₽)`:''}. Это цены продавцов, не завершённые сделки.</p>}
      {result.resale_price?.price_origin === 'resale_snapshot' && <p className="field-hint">По сохранённым объявлениям: {result.resale_price.avg_price.toLocaleString('ru-RU')} ₽ · {new Date(result.resale_price.price_date).toLocaleDateString('ru-RU')}. Сумму можно изменить.</p>}
      <div className="resale-price-controls"><label>Цена продажи {result.bottleneck === 'CPU' ? 'процессора' : 'видеокарты'}, ₽<input id="resale-price-input" type="number" min="0" max="10000000" step="1" value={salePrice} onChange={event=>setSalePrice(event.target.value)} placeholder="Например, 12 000" required/></label>
      <Button type="submit" disabled={salePrice===''||!onSetResalePrice}>Пересчитать апгрейд</Button></div>
      <small className="resale-price-note">Это ваш ориентир, а не подтверждённая цена продажи. Деньги появятся после сделки.</small>
    </form>}
    </section>}
    {result.config?.expected_platform_sale_price != null && <p className="result-note upgrade-budget">Бюджет на смену платформы · {result.config.budget == null ? 'без ограничений' : (result.config.budget+result.config.expected_platform_sale_price).toLocaleString('ru-RU')+' ₽'}. Продажа старой платформы · {result.config.expected_platform_sale_price.toLocaleString('ru-RU')} ₽.</p>}
    {result.mode === 'budget_plus_sell' && result.resale_status === 'unavailable' && <div className="result-note upgrade-budget" role="status"><p>{result.resale_notice}</p>{onResolveResale&&<Button variant="secondary" onClick={onResolveResale}>Указать ожидаемую цену продажи</Button>}</div>}
    {result.mode === 'budget_plus_sell' && result.resale_status !== 'unavailable' && <p className="result-note upgrade-budget">Бюджет: {result.config?.budget == null ? 'без ограничений' : `${result.total_budget.toLocaleString('ru-RU')} ₽ с учётом продажи`}. Ожидаемая выручка: {(result.current_component_price || 0).toLocaleString('ru-RU')} ₽.</p>}
    {shareNotice&&<p role="status">{shareNotice}</p>}
    <div className="result-actions">
      <Button type="button" variant="secondary" loading={sharing} onClick={shareResult}>Поделиться ссылкой</Button>
      {result.upgrade_name && <Button variant="secondary" onClick={() => onFind({search: result.upgrade_name})}>Найти на бирже</Button>}
      {result.upgrade_name && oldName && <Button variant="secondary" onClick={() => onFind({draft: {title: oldName, price: result.current_component_price ? String(result.current_component_price) : '', condition: 'Б/У'}})}>Выставить старый компонент</Button>}
    </div>
  </section>
}
