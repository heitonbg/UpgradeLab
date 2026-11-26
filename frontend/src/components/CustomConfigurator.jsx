import { useEffect, useState } from 'react'
import { saveAndShareBuild, shareLink } from '../lib/share'
import { partPriceKnown, partQuantity, productUrl, shoppingSummary, shoppingText } from '../lib/shoppingList'
import { money } from '../lib/savedPrices'
import { StoreOffers } from './StoreOffers'
import { CategoryImage } from './CategoryImage'
import { request } from '../api/client'
import { Modal } from './ui/Modal'

const categories = ['Процессор','Видеокарта','Материнская плата','Оперативная память','Накопитель','Блок питания','Корпус','Кулер','Другое']
const categoryIds = ['CPU','GPU','motherboard','memory','storage','psu','case','cooler']
const draftKey = 'upgradelab-custom-parts'
const maxParts = 32

function readDraft() {
  try {
    const parts = JSON.parse(localStorage.getItem(draftKey))
    return Array.isArray(parts) ? parts.filter(p=>p && typeof p.name==='string' && typeof p.category==='string').slice(0,maxParts) : []
  } catch { return [] }
}

export function CustomConfigurator({ seed, onSeedConsumed }) {
  const [parts,setParts] = useState(readDraft)
  const [picker,setPicker] = useState(null)
  const [previousParts,setPreviousParts] = useState(null)
  const [form,setForm] = useState({category:categories[0],name:'',price:'',url:'',image_url:''})
  const [message,setMessage] = useState('')
  const [shared,setShared]=useState(null)
  useEffect(()=>{
    const sharedId=new URLSearchParams(window.location.search).get('shared')
    if(sharedId){let alive=true;request('/api/shared-builds/'+encodeURIComponent(sharedId)).then(data=>{if(alive){setParts(data.snapshot.parts);setShared(data);setMessage('Открыт сохранённый снимок. Цены и FPS не проверяются повторно.')}}).catch(error=>{if(alive)setMessage(error.message)});return()=>{alive=false}}
    const raw=new URLSearchParams(window.location.hash.slice(1)).get('config')
    if(!raw)return
    try { const value=JSON.parse(raw);if(value?.v===1&&Array.isArray(value.parts))setParts(value.parts.filter(p=>p&&typeof p.name==='string'&&categories.includes(p.category))) }
    catch { setMessage('Ссылка на конфигурацию повреждена или имеет неподдерживаемый формат.') }
  },[])
  const {groups,total,unknown} = shoppingSummary(parts)
  const readSpecs = (category, key) => {
    const chosen = parts.filter(part => part.category === category)
    return chosen.length === 1 ? chosen[0].catalog_specs?.[key] || [] : []
  }
  const cpuSockets = readSpecs('Процессор', 'socket')
  const boardSockets = readSpecs('Материнская плата', 'socket')
  const boardMemory = readSpecs('Материнская плата', 'ram_type')
  const installedMemory = readSpecs('Оперативная память', 'ram_type')
  const conflicts = []
  if (cpuSockets.length && boardSockets.length && !cpuSockets.some(socket=>boardSockets.includes(socket))) {
    conflicts.push('Сокеты процессора и платы различаются. Подберите плату под процессор и проверьте тип памяти.')
  }
  if (boardMemory.length && installedMemory.length && !boardMemory.some(type=>installedMemory.includes(type))) {
    conflicts.push('Тип памяти не подходит к плате. Подберите комплект памяти под её тип DDR.')
  }
  const filledSlots = categories.slice(0,8).filter(category=>parts.some(part=>part.category===category)).length

  useEffect(() => {
    if (!seed) return
    if (seed.build) {
      updateParts(seed.build.parts.map(part => ({
        category: categories[categoryIds.indexOf(part.type)] || 'Другое',
        name: part.name,
        price: part.price ?? null,
        url: productUrl(part.price_url),
        catalog_specs: part.catalog_specs,
        offer_id: part.offer_id ?? null,
      })))
      setMessage('Состав скопирован в свой конфигуратор. После замены деталей проверьте совместимость заново.')
    } else if (seed.offer) {
      const category = categories[categoryIds.indexOf(seed.offer.category)] || 'Другое'
      addOffer(seed.offer, category)
    }
    onSeedConsumed?.()
  }, [seed])

  function openPicker(category, mode, replaceIndex = null) {
    if (picker?.category===category && picker.mode===mode && picker.replaceIndex===replaceIndex) {
      setPicker(null)
      return
    }
    setForm({category,name:'',price:'',url:'',image_url:''})
    setPicker({category,mode,replaceIndex})
  }

  function relatedSpecs(id) {
    const known = (category,key) => {
      const matching = parts.filter(part=>part.category===category)
      return matching.length===1 ? matching[0].catalog_specs?.[key] : undefined
    }
    const boardSocket=known('Материнская плата','socket') || known('Процессор','socket')
    const boardRam=known('Материнская плата','ram_type') ||
      (boardSocket?.some(value=>String(value).toUpperCase()==='AM4')?['DDR4']:
       boardSocket?.some(value=>String(value).toUpperCase()==='AM5')?['DDR5']:undefined)
    const pairs = {
      CPU:{socket:known('Материнская плата','socket')},
      motherboard:{socket:known('Процессор','socket'),ram_type:known('Оперативная память','ram_type'),form_factor:known('Корпус','form_factor')},
      memory:{ram_type:boardRam},
      case:{form_factor:known('Материнская плата','form_factor')},
      cooler:{socket:known('Процессор','socket')},
    }
    return Object.fromEntries(Object.entries(pairs[id]||{}).filter(([,values])=>Array.isArray(values)?values.length>0:values))
  }

  function updateParts(next, remember = true) {
    if (remember) setPreviousParts(parts)
    setParts(next)
    setShared(null)
    try { localStorage.setItem(draftKey,JSON.stringify(next)) } catch {}
  }
  function addOffer(offer, category, replaceIndex = null) {
    const link = offer.source==='upgradelab' && offer.url?.startsWith('/?tab=marketplace&listing=')
      ? productUrl(new URL(offer.url,window.location.origin).href) : productUrl(offer.url)
    const price = partPriceKnown(offer.price_rub) && offer.price_rub<=10000000 ? offer.price_rub : null
    const next = {category,name:offer.name.slice(0,200),price,url:link,image_url:'',catalog_specs:offer.catalog_specs,offer_id:offer.id}
    const existing = parts.findIndex(part=>part.category===category && part.offer_id===offer.id)
    if (existing !== -1) {
      updateParts(parts.filter((_, index)=>index!==existing))
      setMessage('Деталь удалена из сборки.')
      return
    }
    if (category === 'Процессор') {
      updateParts([...parts.filter(part=>part.category!==category), next])
      setMessage('Процессор выбран; предыдущий заменён.')
      return
    }
    if (replaceIndex === null && parts.length>=maxParts) return
    updateParts(replaceIndex === null ? [...parts,next] : parts.map((part,index)=>index===replaceIndex?next:part))
    setMessage('Предложение добавлено в список покупок.')
  }
  async function copyList() {
    try { await shareLink(shoppingText(parts));setMessage('Список покупок скопирован.') }
    catch { setMessage('Не удалось скопировать список. Проверьте доступ к буферу обмена.') }
  }
  function add(event){
    event.preventDefault();setMessage('')
    if(parts.length>=maxParts)return
    const price=form.price === '' ? null : Number(form.price)
    if(form.name.trim().length<2||(price!==null&&(!partPriceKnown(price)||price>10000000))){setMessage('Укажите название детали. Цену можно оставить пустой или ввести целым числом до 10 млн ₽.');return}
    const url=productUrl(form.url);const image_url=productUrl(form.image_url)
    if((form.url&&!url)||(form.image_url&&!image_url)){setMessage('Ссылки должны начинаться с HTTPS.');return}
    updateParts([...(form.category==='Процессор' ? parts.filter(part=>part.category!==form.category) : parts),{category:form.category,name:form.name.trim(),price,url,image_url}])
    setPicker(null)
    setMessage('Деталь добавлена в список покупок.')
  }
  async function share(){
    const snapshot = parts.map(({category,name,price,url,image_url,quantity})=>({category,name,price,url,image_url,quantity:quantity || 1}))
    try { await saveAndShareBuild({v:1,parts:snapshot});setMessage('Сборка сохранена. Ссылка скопирована.') }
    catch(error) { setMessage(error.message||'Не удалось сохранить и скопировать ссылку.') }

  }
  return <section className="custom-configurator">
    <header className="page-heading"><p className="eyebrow">Своя сборка</p><h1>Конфигуратор комплектующих</h1><p>Добавьте детали вручную или из наших предложений. Список покупок сгруппирует их по магазинам.</p></header>
    <div className="custom-workspace">
      <div className="custom-slots" aria-label="Категории сборки">
        {categories.map((category,index)=>{
          const id=categoryIds[index]
          const chosen=parts.map((part,index)=>({part,index})).filter(({part})=>part.category===category||(!id&&!categories.includes(part.category)))
          const opened=picker?.category===category
          return <article className="panel custom-slot" key={category} aria-label={category}>
            <div className="custom-slot-head">
              {id&&<CategoryImage category={id}/>}
              <div className="custom-slot-info"><h2>{category}</h2>{!chosen.length&&<p className="field-hint">Ожидает выбора</p>}</div>
              <div className="custom-slot-actions">
                {id&&<button type="button" className="primary-btn" aria-expanded={opened&&picker.mode==='catalog'} disabled={parts.length>=maxParts} onClick={()=>openPicker(category,'catalog')}>Подобрать</button>}
                <button type="button" className="secondary-btn" aria-expanded={opened&&picker.mode==='manual'} disabled={parts.length>=maxParts} onClick={()=>openPicker(category,'manual')}>Вставить ссылку</button>
              </div>
            </div>
            {chosen.map(({part,index})=><div key={index} className="custom-slot-part">
              {productUrl(part.image_url)&&<img src={productUrl(part.image_url)} alt="" loading="lazy" referrerPolicy="no-referrer"/>}
              <div>{part.category!==category&&<small>{part.category}</small>}<strong>{part.name}</strong></div>
              {part.category==='Оперативная память'&&<label className="ram-quantity">Количество <input type="number" min="1" max="16" step="1" value={partQuantity(part)} onChange={e=>{const quantity=Number(e.target.value);if(Number.isInteger(quantity)&&quantity>=1&&quantity<=16)updateParts(parts.map((item,i)=>i===index?{...item,quantity}:item))}}/> шт.</label>}
              <b>{partPriceKnown(part.price)?money(part.price*partQuantity(part)):'Цена не указана'}</b>
              {productUrl(part.url)&&<a className="secondary-btn custom-product-link" href={productUrl(part.url)} target="_blank" rel="noopener noreferrer">Открыть товар ↗</a>}
              {id&&<button type="button" className="text-btn" onClick={()=>openPicker(category,'catalog',index)}>Заменить</button>}
              <button type="button" className="text-btn" aria-label={`Удалить ${part.name}`} onClick={()=>updateParts(parts.filter((_,i)=>i!==index))}>Удалить</button>
            </div>)}
          </article>
        })}
      </div>
      <Modal open={Boolean(picker)} onClose={()=>setPicker(null)} title={picker?`${picker.mode==='catalog'?'Подобрать':'Добавить вручную'} · ${picker.category}`:'Выбор детали'} size="lg">
        {picker?.mode==='catalog'&&<div className="catalog-picker-modal">
          <StoreOffers key={`${picker.category}-${JSON.stringify(relatedSpecs(categoryIds[categories.indexOf(picker.category)]))}`} category={categoryIds[categories.indexOf(picker.category)]}
            inlinePicker selectedOfferIds={parts.filter(part=>part.category===picker.category).map(part=>part.offer_id)} compatibilityFilters={relatedSpecs(categoryIds[categories.indexOf(picker.category)])}
            onSelect={offer=>addOffer(offer,picker.category,picker.replaceIndex)} selectLabel="Выбрать"/>
        </div>}
        {picker?.mode==='manual'&&<form className="custom-config-form slot-manual" onSubmit={add}>
          <label className="custom-config-wide">Ссылка на товар (HTTPS)<input type="url" value={form.url} onChange={e=>setForm({...form,url:e.target.value})} placeholder="https://..." aria-invalid={Boolean(form.url.trim() && !productUrl(form.url))} aria-describedby={form.url.trim() && !productUrl(form.url) ? 'product-url-error' : undefined}/>{form.url.trim() && !productUrl(form.url) && <span id="product-url-error" className="custom-url-error" role="status">Введите корректную ссылку, начинающуюся с https://</span>}</label>
          <label>Название детали<input required minLength="2" maxLength="200" value={form.name} onChange={e=>setForm({...form,name:e.target.value})} placeholder="Например, Ryzen 5 5600"/></label>
          <label>Цена, ₽<input type="number" min="0" max="10000000" step="1" value={form.price} onChange={e=>setForm({...form,price:e.target.value})} placeholder="Можно оставить пустой"/></label>
          <details className="custom-config-wide"><summary>Добавить фото</summary><label>Ссылка на фотографию (HTTPS)<input type="url" value={form.image_url} onChange={e=>setForm({...form,image_url:e.target.value})} placeholder="https://.../photo.webp"/></label></details>
          <div className="result-actions custom-config-wide"><button type="submit" className="primary-btn" disabled={parts.length>=maxParts || Boolean(form.url.trim() && !productUrl(form.url))}>Добавить вручную</button></div>
        </form>}
      </Modal>
      <aside className="panel custom-config-list custom-side">
        <h2>Сумма сборки</h2>
        <strong className="custom-total">{money(total)}</strong>
        {previousParts&&<button type="button" className="text-btn" onClick={()=>{updateParts(previousParts,false);setPreviousParts(null);setMessage('Последнее изменение отменено.')}}>Отменить изменение</button>}
        {conflicts.length>0&&<ul role="status">{conflicts.map(message=><li key={message}>{message}</li>)}</ul>}
        {unknown>0&&<p className="field-hint">Без цены: {unknown}</p>}
        <label className="custom-progress">Заполнено {filledSlots} из 8 категорий<progress max="8" value={filledSlots}/></label>
    {message&&<p role="status" className="field-hint">{message}</p>}
      {shared&&<p className="field-hint">Снимок от {new Date(shared.created_at).toLocaleString('ru-RU')}{shared.snapshot.game?` · ${shared.snapshot.game}`:''}{shared.snapshot.fps!=null?` · прогноз ${shared.snapshot.current_fps!=null?shared.snapshot.current_fps+' → ':''}${shared.snapshot.fps} FPS`:''}. Данные пользователя, не подтверждённые предложения.</p>}<div className="result-actions"><button type="button" className="secondary-btn" disabled={!parts.length} onClick={share}>Поделиться сборкой</button><button type="button" className="text-btn" disabled={!parts.length} onClick={()=>{updateParts([]);setMessage('Сборка очищена.')}}>Очистить</button></div>
      {!!parts.length&&<details className="shopping-checklist">
        <summary>Список покупок по магазинам</summary>
        {groups.map(({ source,items })=><div key={source}><h3>{source}</h3><ul>{items.map((part,index)=><li key={index}>{part.name}{partQuantity(part)>1&&` × ${partQuantity(part)}`} · {partPriceKnown(part.price)?money(part.price*partQuantity(part)):'цена не указана'}</li>)}</ul></div>)}
        <button type="button" className="secondary-btn" onClick={copyList}>Скопировать список покупок</button>
      </details>}
      {!!parts.length&&<p className="field-hint">Перед покупкой проверьте совместимость, актуальность цен, наличие и доставку.</p>}
      </aside>
    </div>
  </section>
}
