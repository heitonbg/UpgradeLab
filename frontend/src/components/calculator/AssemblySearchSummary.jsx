import { missingPartNotice } from '../../lib/sourceDiagnostics.js'
import { PUBLIC_SOURCES as STORES } from '../../lib/publicSources'
import { Icon } from '../ui/Icon'
import { Button } from '../ui/Button'

const storeNames = Object.fromEntries(STORES)
const rub = value => `${Number(value || 0).toLocaleString('ru-RU')} ₽`

export function AssemblyPriceNotice({ draft, note }) {
  if(!draft)return null
  return <div className="assembly-price-notice" role="status"><Icon name="shield" size={20}/><div><strong>Предварительная сборка · цены требуют проверки</strong><p>{note||'Площадки сейчас не подтвердили цены и наличие. Состав рассчитан по последним полученным объявлениям; итоговая сумма покупки может измениться.'}</p></div></div>
}

export function PartPriceEvidence({ part }) {
  if(part.availability_evidence==='out_of_stock')return <small className="part-price-unconfirmed">Магазин сообщил, что товара нет в наличии.</small>
  if(part.availability_evidence==='confirmed' && part.price_verified_at)return <small>По данным магазина товар был в наличии при последней сверке.</small>
  if(part.availability_evidence==='unknown' && part.price_verified_at)return <small className="part-price-unconfirmed">Цена сверена. Наличие не подтверждено.</small>
  if(part.price_basis==='reference')return <small className="part-price-unconfirmed">Справочная цена · наблюдалась {part.price_observed_at?new Date(part.price_observed_at).toLocaleDateString('ru-RU'):'дата неизвестна'}. Текущая цена и наличие не подтверждены.</small>
  if(part.price_status==='seller_declared')return <small className="part-price-unconfirmed">Цена и наличие заявлены продавцом; магазинной проверки нет.</small>
  if(part.price_status==='catalog_import')return <small className="part-price-unconfirmed">{part.price_freshness==='stale'?'Прайс старше 24 часов · предварительная цена':'Цена по прайс-листу'} · {part.source_price_at?new Date(part.source_price_at).toLocaleString('ru-RU'):'дата неизвестна'} · наличие и текущая цена не подтверждены.</small>
  if(!part.price_status)return null
  return <small className="part-price-unconfirmed">{part.price_status==='catalog_import' ? 'Цена по прайс-листу · актуальность страницы не подтверждена' : part.price_status==='previously_verified'
    ? `Проверялась ${new Date(part.price_last_verified_at).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})} · сейчас не подтверждена`
    : 'Цена из полученного объявления · сейчас не подтверждена'}</small>
}

export function AssemblySearchSummary({ report }) {
  if (!report) return null
  const unavailable = [...new Set((report.sources || []).filter(source => source.status === 'unavailable').map(source => source.label))]
  const preferredFailure = (report.sources||[]).find(source=>source.source===report.preferred_source&&source.status==='unavailable')
  if (!report.additional_sources?.length && !report.rejected_offers && !unavailable.length && !report.preferred_source && !report.selection_changes?.length) return null
  return <details className="assembly-search-summary">
    <summary><Icon name="exchange" size={16}/>{report.preferred_source==='avito'?`Приоритет Avito · деталей в сборке: ${report.preferred_parts_count??0} из 8`:'Как подобран состав сборки'}</summary>
    {report.preferred_source==='avito'&&<p>Сначала перебраны варианты на Avito. Остальные площадки используются при нехватке подходящих подтверждённых объявлений.</p>}
    {preferredFailure&&<p>Ответ Avito: {preferredFailure.message}</p>}
    {report.selection_changes?.map(change=><p key={change}>{change}</p>)}
    {report.additional_sources?.length>0 && <p>Дополнительно подключены: {report.additional_sources.map(source=>storeNames[source]||source).join(', ')}.</p>}
    {report.rejected_offers>0 && <p>Не прошли сверку цены и были заменены или исключены: {report.rejected_offers}.</p>}
    {unavailable.length>0 && <p>Не удалось получить часть данных: {unavailable.join(', ')}. Использованы доступные предложения других площадок.</p>}
  </details>
}

const partialReasons = {
  insufficient_budget: 'Даже сумма самых дешёвых подходящих позиций превышает ваш бюджет.',
  insufficient_offers: 'Для части обязательных деталей нет актуальных предложений на выбранных площадках.',
  insufficient_characteristics: 'В предложениях не хватает характеристик для проверки совместимости.',
  insufficient_local_catalog: 'В доступных каталогах недостаточно сведений для полной сборки.',
  request_filters: 'Некоторые подходящие предложения не проходят выбранные ограничения.',
  search_limited: 'Поиск достиг лимита времени или числа кандидатов. Другие совместимые варианты возможны.',
  compatible_build_not_found: 'Среди проверенных предложений пока не найден полный совместимый комплект.',
}

export function AssemblyPartialResult({ data, onRetry, onEdit, showFullShortfall = true }) {
  const parts = data.parts || []
  const missing = data.missing_parts || []
  const plan = data.budget_plan
  const reason = partialReasons[data.reason_code || data.reason] || partialReasons.compatible_build_not_found
  return <section className="panel assembly-partial result-reveal" aria-labelledby="partial-build-title">
    <header>
      <span className="section-icon"><Icon name="box" size={23}/></span>
      <h2 id="partial-build-title">{parts.length ? 'Нашли часть комплектующих' : 'Полная сборка пока не найдена'}</h2>
    </header>
    <p>{reason}</p>
    {showFullShortfall&&data.found_full_build_shortfall_rub>0&&<p>Для найденного полного варианта нужно добавить {rub(data.found_full_build_shortfall_rub)}.</p>}
    {Object.values(data.catalog_states || {}).includes('historical')&&<p className="field-hint">У части магазинов прайс устарел.</p>}
    {parts.length>0?<><div className="assembly-budget-overview">
      {plan&&<div><span>Найденные детали</span><strong>{rub(plan.known_parts_subtotal)}</strong></div>}
      {plan&&<div><span>Остаётся на поиск</span><strong>{rub(plan.budget_remaining)}</strong></div>}
    </div>
    <ul className="assembly-found-parts">{parts.map(part=><li key={part.type}>
      <strong>{part.name}</strong><span>{rub(part.price)} · {part.price_source}</span>
      <PartPriceEvidence part={part}/>
      {part.price_url&&<a href={part.price_url} target="_blank" rel="noopener noreferrer">Открыть предложение ↗</a>}
    </li>)}</ul></>:<p className="field-hint">
      {data.reason_code==='insufficient_budget'?'Увеличьте бюджет или смягчите требования к сборке.':'Попробуйте другие площадки или измените параметры поиска.'}
    </p>}
    {missing.length>0&&<details className="field-hint assembly-reason">
      <summary>Каких деталей не хватает</summary>
      <ul>{missing.map(gap=><li key={gap.type}><strong>{gap.label || gap.type}.</strong> {missingPartNotice(gap)}
        {gap.observed_min_price>0&&<span> Предложения от {rub(gap.observed_min_price)}.</span>}
        {gap.delivery_reference_price_rub>0&&<span> Ориентир с доставкой — {rub(gap.delivery_reference_price_rub)}.{gap.delivery_cost_unknown?' Стоимость доставки неизвестна.':''}</span>}
      </li>)}</ul>
    </details>}
    <AssemblySearchSummary report={data.search_report}/>
    <div className="result-actions"><Button type="button" onClick={onRetry}><Icon name="refresh" size={16}/>Повторить поиск</Button><Button type="button" variant="secondary" onClick={onEdit}>Изменить параметры</Button></div>
  </section>
}
