import { shareLink, sharedBuildUrl } from '../../lib/share'
import { useEffect, useRef, useState } from 'react'
import { request } from '../../api/client'
import { fpsText } from '../../lib/performance'
import { currentItemPrice, currentSavedTotal, savedItemState, money, reviewTime } from '../../lib/savedPrices'

const date = value => value && Number.isFinite(Date.parse(value))
  ? new Date(value).toLocaleString('ru-RU') : 'Дата неизвестна'

function SavedEntry({ build, onRemove, onRecalculate, onUpgrade, now }) {
  const [review, setReview] = useState(build.price_review)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [redoing,setRedoing]=useState(false)
  useEffect(() => setReview(build.price_review), [build])
  const result = build.result || {}
  const config = build.config || {}
  const assembly = config.scenario === 'build'
  const manual = config.scenario === 'manual'
  const work = config.scenario === 'work_upgrade'
  const compactParts=(result.parts||[]).filter(part=>['CPU','GPU','memory','storage'].includes(part.type))
  const historical = review?.historical_total ?? result.total_price ?? result.avg_price
  const received = useRef({review, at: performance.now()})
  if (received.current.review !== review) received.current = {review, at: performance.now()}
  const priceNow = reviewTime(review, performance.now() - received.current.at)
  const current = currentSavedTotal(review, priceNow)
  const latest=review?.items?.length&&review.items.every(item=>typeof item.latest_price==='number'&&Number.isFinite(item.latest_price)&&item.latest_price>=0&&item.latest_observed_at)?review.items.reduce((sum,item)=>sum+item.latest_price,0):null
  async function redo(){setRedoing(true);setError('');try{await onRecalculate(build)}catch(e){setError(e.message)}finally{setRedoing(false)}}
  async function check() {
    setBusy(true); setError('')
    try {
      const checked = await request(`/api/builds/${build.id}/prices`, {method:'POST'})
      setReview(checked.price_review)
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return <details className="saved-account-build">
    <summary><span>{work?'Рабочий апгрейд':manual?'Ручная сборка':assembly?'Сборка':'Апгрейд'}{!work&&<> · {config.game||'Расчёт'} · {assembly||manual?fpsText(result.fps,result.fps_outlook):`~${result.current_fps} → ~${result.upgraded_fps}`} FPS</>}</span><span className="saved-build-chips">{compactParts.filter(part=>part.type==='CPU'||part.type==='GPU').map(part=><small key={part.type}>{part.type}: {part.name}</small>)}</span><b>{money(historical)}</b></summary>
    <p className="field-hint">Сохранено {date(build.created_at)} · {config.mode}</p>
    <div className="saved-price-ledger"><div><span>При сохранении</span><strong>{money(historical)}</strong><small>Историческая стоимость</small></div><div><span>Последнее наблюдение</span><strong>{money(latest)}</strong><small>Не подтверждает текущую цену</small></div><div><span>Подтверждено сейчас</span><strong>{money(current)}</strong><small>По действующим правилам свежести</small></div></div>
    <p className="field-hint">Статус сохранённого расчёта: {result.status || 'не указан'}. Он относится к моменту расчёта и не подтверждает сегодняшние цены. Доставка и персональные скидки не учтены.</p>
    <p className="field-hint">{review?.note || 'Это исторический снимок. Свежесть цен неизвестна.'}</p>
    {review?.items?.map((item,index) => <div className="account-item" key={index}>
      <div><strong>{item.name}</strong>
        <p>При сохранении: {money(item.historical_price)} · наблюдение {date(item.observed_at)}</p>
        {item.verified_at && <p className="field-hint">Подтверждение в снимке: {date(item.verified_at)} (история)</p>}
        <p>Последнее наблюдение: {money(item.latest_price)} · {date(item.latest_observed_at)}</p>
        <p>Актуальная цена: {money(currentItemPrice(item,priceNow))}. {savedItemState(item,priceNow)}</p>
        {item.changed && <p className="field-hint">Цена изменилась. Историческая сумма сохранена.</p>}
        {item.url && <a href={item.url} target="_blank" rel="noopener noreferrer">Открыть сохранённое предложение</a>}
      </div>
    </div>)}
    {!review?.items?.length && <p className="field-hint">В старом снимке нет достаточных данных для проверки отдельных цен.</p>}
    {result.current_component_price != null && <p className="field-hint">Историческая оценка продажи своей детали: {money(result.current_component_price)}. Это не подтверждённая выручка и не часть цены покупки.</p>}
    {result.compatibility_notes?.length > 0 && <details><summary>Примечания сохранённого расчёта</summary><ul className="field-hint">{result.compatibility_notes.map((note,index)=><li key={index}>{note}</li>)}</ul></details>}
    <p className="field-hint">Проверено по серверным данным: {date(review?.evaluated_at)}. Эта проверка не обращается к магазинам. Ссылку можно проверить вручную; ручная проверка не меняет статус на сервере.</p>
    {error && <p className="error" role="alert">{error}</p>}
    <button className="secondary-btn" type="button" onClick={()=>window.dispatchEvent(new Event('upgradelab:open-upgrade'))}>Перейти к апгрейду</button>
    <div className="result-actions">{onRecalculate&&build.config&&!manual&&!work&&<button className="primary-btn" disabled={redoing} onClick={redo}>{redoing?'Рассчитываем…':'Создать новый расчёт'}</button>}
      <button className="secondary-btn" disabled={busy} onClick={check}>{busy ? 'Проверяем…' : 'Проверить по серверным предложениям'}</button>
      <button className="secondary-btn" onClick={()=>onRemove(build.id)}>Удалить сохранённый результат</button>
    </div>
  </details>
}

export function AccountBuilds({ builds, page, total, onPage, onRemove, onRecalculate, onUpgrade }) {
  const [shared,setShared]=useState([]),[shareNotice,setShareNotice]=useState('')
  const [shareLimit,setShareLimit]=useState(5)
  useEffect(()=>{let alive=true;const load=()=>request('/api/shared-builds/mine').then(data=>{if(alive)setShared(data.items)}).catch(error=>{if(alive)setShareNotice(error.message)});load();window.addEventListener('upgradelab:shared-saved',load);return()=>{alive=false;window.removeEventListener('upgradelab:shared-saved',load)}},[])
  async function copyShared(id){try{await shareLink(sharedBuildUrl(id));setShareNotice('Ссылка скопирована.')}catch(error){setShareNotice(error.message)}}
  async function revokeShared(id){try{await request('/api/shared-builds/'+id,{method:'DELETE'});setShared(rows=>rows.filter(row=>row.id!==id));setShareNotice('Ссылка отозвана.')}catch(error){setShareNotice(error.message)}}
  const [now,setNow] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()),60000)
    return () => clearInterval(timer)
  },[])
  return <section className="panel account-list">
    <h2>Сохранённые расчёты <small>{total}</small></h2>
    {shared.length>0&&<details className="account-shares"><summary>Общие ссылки <small>{shared.length}</small></summary>{shared.slice(0,shareLimit).map(row=><div className="account-item" key={row.id}><span>{row.snapshot.parts.length} компонентов · {date(row.created_at)}</span><button type="button" className="secondary-btn" onClick={()=>copyShared(row.id)}>Копировать ссылку</button><button type="button" className="text-btn" onClick={()=>revokeShared(row.id)}>Отозвать ссылку</button></div>)}{shared.length>shareLimit&&<button type="button" className="secondary-btn account-more" onClick={()=>setShareLimit(limit=>limit+5)}>Показать ещё ссылки</button>}</details>}{shareNotice&&<p role="status">{shareNotice}</p>}
    {builds.length ? builds.map(build=><SavedEntry key={build.id} build={build} onRemove={onRemove} onRecalculate={onRecalculate} now={now}/>)
      : <p className="empty-copy">Сохраните результат расчёта — он будет доступен в аккаунте с другого устройства.</p>}
    {total>10&&<nav className="result-actions" aria-label="Страницы сохранённых расчётов">
      <button type="button" disabled={page<=1} onClick={()=>onPage(page-1)}>Назад</button>
      <span>{page} / {Math.ceil(total/10)}</span>
      <button type="button" disabled={page*10>=total} onClick={()=>onPage(page+1)}>Далее</button>
    </nav>}
  </section>
}
