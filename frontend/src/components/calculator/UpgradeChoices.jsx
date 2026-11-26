import { RecommendationDetails } from './RecommendationDetails'
import { Modal } from '../ui/Modal'
import { Button } from '../ui/Button'
import { upgradeTargetText } from '../../lib/performance'
import { AdaptiveFpsDetails } from './FpsEvidence'

export function PriceEvidence({ quote, hideLink = false, compact = false }) {
  if (!quote?.avg_price) return <small>Цена пока не найдена.</small>
  const count = quote.sample_count || 1
  const label = quote.price_origin === 'passmark_reference' ? 'Справочный ориентир PassMark · зарубежная розница, пересчёт в рубли'
    : quote.price_origin === 'seller_declared' ? 'Цена заявлена продавцом UpgradeLab'
    : quote.price_origin === 'catalog_import' ? 'Цена по прайс-листу; магазинной сверки нет'
    : quote.average_method === 'one_offer' ? 'Цена одного объявления Avito'
    : quote.average_method === 'mean' ? `Средняя по ${count} объявлениям Avito`
    : quote.average_method === 'limited' ? `Только ${count} объявл. Avito — данных для надёжной средней мало`
    : quote.price_source?.includes('Avito') && quote.price_origin === 'snapshot' ? `Архив Avito · медиана по ${count} объявл.`
    : `${quote.price_source || 'Источник'}${quote.offer_id ? ' · одно предложение' : ''}`
  if (compact) return <small>{quote.price_origin === 'passmark_reference' ? 'Справочная цена PassMark' : label}{quote.price_date && ` · ${new Date(quote.price_date).toLocaleDateString('ru-RU')}`}</small>
  return <small>{label}{quote.price_date && ` · ${new Date(quote.price_date).toLocaleDateString('ru-RU')}`}<br/>
    {!hideLink && quote.price_url && <a href={quote.price_url} target="_blank" rel="noopener noreferrer">Открыть источник{quote.average_method === 'mean' ? ' (пример объявления)' : ''}</a>}
    {quote.reference_warning && <><br/><span>{quote.reference_warning}</span></>}
    {['market_average','limited_sample','single_listing'].includes(quote.price_origin) ? ' · цены и наличие сейчас не подтверждены' : ''}
    {quote.geography?.delivery_cost_unknown && ' · стоимость доставки неизвестна, итог покупки не подтверждён'}
    {quote.price_origin === 'seller_declared' && ' · наличие заявлено продавцом, независимой проверки нет'}
    {quote.price_market === 'retail_us_converted' && ' · зарубежная розница, без доставки и пошлин'}
  </small>
}

export function UpgradeChoices({ open, choices, targetFps, currentFps, onSelect, onClose, resaleNotice, onResolveResale }) {
  const sameCpuFps = choices.length > 1 && choices.every(choice=>choice.component==='CPU') && new Set(choices.map(choice=>choice.fps)).size === 1
  return <Modal open={open} onClose={onClose} title="Варианты апгрейда" size={choices.length === 1 ? "lg" : "wide"}>
    {resaleNotice&&<div className="result-note" role="status"><p>{resaleNotice}</p><div className="result-actions">{onResolveResale&&<Button variant="secondary" onClick={onResolveResale}>Указать ожидаемую цену продажи</Button>}</div></div>}
    <p className="choice-intro">Сравните FPS и доступные цены. Для смены платформы учитывается стоимость всего комплекта.</p>
    {sameCpuFps&&<p className="field-hint" role="note">Для этих процессоров доступная модель не различает результат в выбранной игре. Это не означает одинаковую производительность; сравните опубликованные тесты.</p>}
    <div className="upgrade-choice-grid">{choices.map((choice, index) => {
      const fpsResult = choice.fps_result?.after || choice.fps_result
      const fpsValue = fpsResult?.average_fps
      const gain = choice.fps_result?.gain_fps
      const measured = fpsResult?.result_type === 'measured_system_fps'
      return <article className="upgrade-choice-card" key={choice.key || choice.id || choice.name}>
      <div className="choice-card-top"><span className="choice-tag">{choice.budget_shortfall > 0 ? 'Выше бюджета' : choice.platform_only ? `Переход на ${choice.socket || 'другую платформу'}` : choice.price_is_reference ? 'Справочная цена' : choice.price_unconfirmed ? 'Цена не подтверждена' : choice.technical_only ? 'По аппаратному баллу' : index === 0 ? 'Рекомендуем' : 'Альтернатива'}</span></div>
      <p className="eyebrow">{choice.kind === 'platform' ? 'Комплект модернизации · ' + choice.parts.length + ' деталей' : choice.component === 'CPU' ? 'Процессор' : 'Видеокарта'}</p>
      <h4>{choice.name}</h4>
      {choice.no_local_offers && <p className="field-hint">В вашем городе подходящих предложений не найдено.{choice.delivery_reference_price_rub > 0 && <> Ориентир по предложениям с доставкой: {Number(choice.delivery_reference_price_rub).toLocaleString('ru-RU')} ₽. Уточните стоимость доставки.</>}</p>}
      {choice.platform_only && <p className="field-hint">Видеокарта остаётся. По прогнозу заметного прироста FPS в этой игре не ожидается.</p>}
      {!choice.no_local_offers && <div className="upgrade-choice-price">{(choice.upgrade_price?.avg_price || choice.avg_price || choice.price) > 0 ? <><strong>{Number(choice.upgrade_price?.avg_price || choice.avg_price || choice.price).toLocaleString('ru-RU')} ₽</strong>{choice.kind === 'platform' ? <small>Сумма за комплект</small> : <PriceEvidence quote={choice.upgrade_price || choice.price_quote || {avg_price:choice.avg_price || choice.price,price_source:'Предварительная оценка'}} hideLink compact/>}</> : <small>Цена неизвестна — стоимость и соответствие бюджету не подтверждены.</small>}</div>}
      {choice.kind === 'platform' && <details className="upgrade-package"><summary>Состав комплекта</summary><ul className="upgrade-package-parts">{choice.parts.filter(part=>part.type!=='CPU'||part.name!==choice.name).map(part=><li key={part.type}><span>{part.type === 'CPU' ? 'Процессор' : part.type === 'motherboard' ? 'Материнская плата' : part.type === 'memory' ? 'Оперативная память' : part.type === 'GPU' ? 'Видеокарта' : part.type === 'psu' ? 'Блок питания' : 'Кулер'}</span><strong>{part.name}</strong></li>)}</ul>
        {choice.retained_parts?.length > 0 && <p className="field-hint">Остаются {choice.retained_parts.map(part=>part.name).join(', ')}.</p>}
        <p className="field-hint">Перед покупкой проверьте BIOS{choice.compatibility_checks?.physical?.status !== 'compatible' && ', габариты корпуса'}{choice.compatibility_checks?.power?.status !== 'compatible' && ', характеристики БП'}.</p>
      </details>}
      {fpsValue != null ? <p className="upgrade-choice-fps">{measured ? '' : '~'}{Math.round(fpsValue)} <small>FPS</small></p> : <p className="field-hint">Оценка FPS полной системы для этого варианта недоступна.</p>}
      {fpsValue != null && <p className="field-hint">{upgradeTargetText(fpsValue, targetFps)}</p>}
      {gain != null && <p className="upgrade-gain">{gain > 0 ? '+' : ''}{Math.round(gain)} FPS {choice.fps_result?.gain_type === 'measured_comparison' ? 'по опубликованным тестам' : 'по расчётной модели'}</p>}
      {choice.upgrade_price?.is_purchase_quote && /^https?:\/\//i.test(choice.upgrade_price?.price_url || '') && <a className="secondary-btn" href={choice.upgrade_price.price_url} target="_blank" rel="noopener noreferrer">Открыть предложение ↗</a>}
      {choice.technical_only && choice.compatibility_notes?.map(note => <p key={note} className="field-hint">{note}</p>)}
      {choice.recommendation_details
        ? <RecommendationDetails evidence={choice.recommendation_details} parts={choice.parts} fpsDetails={<AdaptiveFpsDetails inline result={choice.fps_result}/>}/>
        : <AdaptiveFpsDetails result={choice.fps_result}/>}
      {!choice.recommendation_details&&choice.budget_shortfall>0&&<p className="field-hint">Не хватает {Number(choice.budget_shortfall).toLocaleString('ru-RU')} ₽ с учётом указанной продажи.</p>}
      {choice.selection_allowed === false && choice.budget_shortfall > 0
        ? choice.resale_status === 'manual'
          ? <Button type="button" variant="secondary" disabled>Не хватает {Number(choice.cash_shortfall ?? choice.budget_shortfall).toLocaleString('ru-RU')} ₽</Button>
          : <Button type="button" variant="secondary" onClick={() => onResolveResale?.(choice.kind === 'platform')}>Указать сумму продажи</Button>
        : <Button type="button" disabled={choice.selection_allowed === false || choice.selection_block_reason === 'resale_price_unavailable'} variant="secondary" onClick={() => onSelect(choice)}>{choice.selection_block_reason === 'resale_price_unavailable' ? 'Укажите цену продажи' : choice.selection_allowed === false ? 'Цена для покупки не подтверждена' : 'Выбрать вариант'}</Button>}
    </article>})}</div>
  </Modal>
}
