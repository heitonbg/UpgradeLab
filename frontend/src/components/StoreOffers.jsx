import { publicSourceIds } from '../lib/publicSources'
import { Select } from './ui/Select'
import { groupExactOffers, sortOffers } from '../lib/catalogView'
import { Modal } from './ui/Modal'
import { CategoryImage } from './CategoryImage'
import { GeoControls } from './GeoControls'
import { offerEvidence } from '../lib/offerEvidence.js'
import { LoadingPanel } from './ui/LoadingPanel'
import { useEffect, useMemo, useRef, useState } from 'react'
import { request } from '../api/client'
import { storeSearchDefaults } from '../lib/storeSearchDefaults'
import './component-catalog.css'

const CATEGORIES=[['CPU','Процессоры'],['GPU','Видеокарты'],['motherboard','Материнские платы'],['memory','Оперативная память'],['storage','Накопители'],['psu','Блоки питания'],['case','Корпуса'],['cooler','Кулеры']]

const quickTerms = {
  CPU: ['Ryzen 5', 'Ryzen 7', 'Core i5'],
  GPU: ['RTX 5060', 'RTX 5070', 'RX 9070 XT'],
  memory: ['DDR4', 'DDR5'],
  storage: ['NVMe', 'SATA'],
}

const FACET_LABELS = {
  socket:'Сокет', chipset:'Чипсет', ram_type:'Тип памяти', form_factor:'Форм-фактор',
  manufacturer:'Производитель', gpu_vendor:'Производитель чипа', vram_gb:'Видеопамять',
  capacity_gb:'Объём', packaging:'Комплектация', interface:'Интерфейс', watts:'Мощность',
  cores:'Количество ядер', speed_mt_s:'Скорость памяти', modules:'Модулей в комплекте',
  gpu_memory_type:'Тип видеопамяти', wifi_standard:'Стандарт Wi‑Fi',
  pcie_generation:'Поколение PCIe', efficiency:'Класс 80 PLUS', case_type:'Размер корпуса',
  cooling:'Тип охлаждения', radiator_mm:'Размер радиатора', fan_mm:'Размер вентилятора',
  condition:'Состояние', availability:'Наличие',
}
const facetOrder=Object.keys(FACET_LABELS)
const facetValue=(key,value)=>['vram_gb','capacity_gb'].includes(key)?value+' ГБ':key==='watts'?value+' Вт':
  ['radiator_mm','fan_mm'].includes(key)?value+' мм':key==='speed_mt_s'?value+' МТ/с':
  key==='pcie_generation'?'PCIe '+value+'.0':
  key==='condition'?({used:'Б/у',new:'Новое'}[value]||value):key==='availability'?'В наличии по прайсу':value
const PAGE_SIZE = 48

function CatalogOverview({items, onOpen}) {
  return <div className="catalog-overview" aria-label="Категории комплектующих">
    {CATEGORIES.map(([id,label])=>{
      const item = items?.[id]
      return <button type="button" className="catalog-category-card" key={id} onClick={()=>onOpen(id)}>
        <span className="catalog-card-top"><CategoryImage category={id}/>
          {item?.min_price_rub != null && <span>от {item.min_price_rub.toLocaleString('ru-RU')} ₽</span>}
        </span>
        <span className="catalog-category-title">{label}</span>
      </button>
    })}
  </div>
}

export function StoreOffers({initialQuery='',category:fixedCategory,hardwareId,onSelect,initialCategory='GPU',selectLabel='Выбрать',initialSources,initialGeo,browseCategories=false,inlinePicker=false,selectedOfferIds=[],compatibilityFilters={}}) {
 const [query,setQuery]=useState(initialQuery),[category,setCategory]=useState(fixedCategory||initialCategory)
 const [sources]=useState(()=>storeSearchDefaults(initialSources,initialGeo).sources),[geo,setGeo]=useState(()=>storeSearchDefaults(initialSources,initialGeo).geo)
 const [data,setData]=useState(null),[sort,setSort]=useState('price'),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const [comparison,setComparison] = useState(null)
 const [overview,setOverview] = useState(browseCategories && !initialCategory)
 const [summaries,setSummaries] = useState(null)
 const [limitShown,setLimitShown] = useState(inlinePicker?8:24)
 const [facets,setFacets] = useState({})
 const [facetOptions,setFacetOptions] = useState({})
 const [minPrice,setMinPrice] = useState('')
 const [useCompatibility,setUseCompatibility] = useState(false)
 const [moreFacets,setMoreFacets] = useState({})
 const compatibleKeys = Object.keys(compatibilityFilters)
 useEffect(()=>{
   if (!overview || summaries) return
   let alive = true
   request('/api/catalog/categories').then(data=>{if(alive)setSummaries(data.categories)}).catch(()=>{})
   return ()=>{alive=false}
 },[overview,summaries])
 const generation = useRef(0)
 const pendingSearch = useRef(null)
 useEffect(() => () => { generation.current += 1; pendingSearch.current?.abort() }, [])
 function clearResult() {
   generation.current += 1
   pendingSearch.current?.abort()
   setData(null)
   setError('')
   setBusy(false)
 }
 async function search(searchGeo = geo, searchCategory = category, searchQuery = query, searchSort = sort, offset = 0, searchFacets = facets, compatibility = useCompatibility, lower = minPrice) {
   const current = ++generation.current
   pendingSearch.current?.abort()
   const controller = new AbortController()
   pendingSearch.current = controller
   setOverview(false)
   setBusy(true)
   setError('')
   if (!offset) {
     setLimitShown(inlinePicker?8:24)
     setData(null)
   }
   try {
     const result = await request('/api/offers/search', {method:'POST', signal:controller.signal, body:{
       query:searchQuery.trim(), category:searchCategory, catalog_only:true, sources, method:'http', ...searchGeo,
       limit:PAGE_SIZE, offset, sort:searchSort, min_price:lower === '' ? null : Number(lower),
       facets:inlinePicker ? {...searchFacets,...compatibilityFilters} : compatibility ? {...searchFacets,...compatibilityFilters} : searchFacets, hardware_id:searchQuery===initialQuery ? hardwareId : undefined,
     }})
     if (current === generation.current) {
       setFacetOptions(result.facets || {})
       if (offset) {
         setData(previous => ({
           ...result,
           offers: [...new Map([...previous.offers, ...result.offers].map(offer=>[offer.id,offer])).values()],
           nextOffset: offset + result.offers.length,
         }))
         if (result.offers.length) setLimitShown(shown=>shown+24)
       } else setData({...result,nextOffset:result.offers.length})
     }
   } catch (e) {
     if (current === generation.current) setError(e.message)
   } finally {
     if (current === generation.current) setBusy(false)
   }
 }
 useEffect(()=>{
   if ((inlinePicker || (browseCategories && initialCategory))
       && (generation.current === 0 || pendingSearch.current?.signal.aborted)) search()
 },[browseCategories,initialCategory,inlinePicker])
 function broadenSearch() {
   const allCities = {city_id:null, geo_mode:'all', max_price:null}
   setGeo(allCities)
   setMinPrice('')
   search(allCities,category,query,sort,0,facets,useCompatibility,'')
 }
 const offers=useMemo(()=>sortOffers((data?.offers||[]).filter(o=>publicSourceIds(sources).includes(o.source)),sort),[data?.offers,sources,sort])
 const sourceRows = (data?.sources || []).filter(source=>sources.includes(source.source))
 const matchedSources = sourceRows.filter(source=>source.matched_count > 0)
 const matchCount = data?.diagnostics?.matched ?? offers.length
 const groups = useMemo(()=>groupExactOffers(offers).map(group=>sortOffers(group)),[offers])
 const canFetchMore = data?.nextOffset < matchCount
 function showMore() {
   if (groups.length > limitShown) setLimitShown(shown=>shown+24)
   else if (canFetchMore) search(geo,category,query,sort,data.nextOffset)
 }
 function changeFacet(key,value,exclusive=false) {
   const current = facets[key] || []
   const next = {...facets,[key]:value==null?[]:current.includes(value)?current.filter(item=>item!==value):exclusive?[value]:[...current,value]}
   setFacets(next)
   search(geo,category,query,sort,0,next)
 }
 function browseCategory(id, nextFacets={}) {
   const term = id !== category && quickTerms[category]?.includes(query) ? '' : query
   setCategory(id)
   setQuery(term)
   setFacets(nextFacets)
   setFacetOptions({})
   setMoreFacets({})
   search(geo, id, term,sort,0,nextFacets)
 }
 function resetFacets() {
   setFacets({})
   setUseCompatibility(false)
   setMinPrice('')
   const nextGeo={...geo,max_price:null}
   setGeo(nextGeo)
   search(nextGeo,category,query,sort,0,{},false,'')
 }
 function renderFacet(key, large=false) {
   const counts = facetOptions[key] || {}
   const selected = facets[key] || []
   const numeric = ['capacity_gb','vram_gb','watts','cores','speed_mt_s','modules','pcie_generation','radiator_mm','fan_mm'].includes(key)
   const choices = Object.keys(counts).filter(value=>!selected.includes(value))
     .sort((a,b)=>numeric?Number(a)-Number(b):(counts[b]-counts[a] || a.localeCompare(b,'ru')))
   if (!choices.length && !selected.length) return null
   const limit = large?10:6
   return <fieldset key={key} className={'catalog-facet-group'+(large?' catalog-facet-feature':'')}>
     <legend>{FACET_LABELS[key]}</legend>
     <div className="catalog-facet-pills">
       {large&&<button type="button" className="catalog-facet-chip" aria-pressed={!selected.length} disabled={busy}
         onClick={()=>changeFacet(key,null,true)}>Все</button>}
       {[...selected,...choices.slice(0,moreFacets[key]?undefined:Math.max(0,limit-selected.length))].map(value=><button
         key={value} type="button" className="catalog-facet-chip" aria-pressed={selected.includes(value)}
         disabled={busy||useCompatibility&&compatibleKeys.includes(key)}
         onClick={()=>changeFacet(key,value,large)}>{facetValue(key,value)} <small>{counts[value]??0}</small></button>)}
     </div>
     {choices.length+selected.length>limit&&<button type="button" className="text-btn" onClick={()=>setMoreFacets({...moreFacets,[key]:!moreFacets[key]})}>{moreFacets[key]?'Свернуть':'Ещё '+(choices.length+selected.length-limit)}</button>}
   </fieldset>
 }
 const feature = ['CPU','motherboard','cooler'].includes(category)?'socket':
   category==='memory'?'ram_type':category==='GPU'?'vram_gb':category==='storage'?'interface':category==='psu'?'watts':category==='case'?'form_factor':null
 const submitSearch = event => {
   event.preventDefault()
   if (overview && query.trim().length < 2) return
   search()
 }
 const searchFields = <div className="catalog-search-line">
   <label>Модель<input minLength="2" maxLength="160" value={query} onChange={e=>{clearResult();setQuery(e.target.value)}} placeholder="Например, Ryzen 5 5600"/></label>
   <button className="primary-btn" disabled={busy||!sources.length||query.trim().length===1 || (!category&&query.trim().length<2)}>{busy?'Ищем…':'Найти комплектующие'}</button>
 </div>
 return <section className={'store-offers'+(browseCategories||inlinePicker?' catalog-browser':'')+(inlinePicker?' catalog-inline-picker':'')}>
 {overview ? <>
   <form className="configuration-form catalog-overview-search" onSubmit={submitSearch}>{searchFields}</form>
   <CatalogOverview items={summaries} onOpen={browseCategory}/>
 </> : <>
 {browseCategories&&<div className="catalog-category-bar">
   <button type="button" className="text-btn" onClick={()=>{clearResult();setCategory(null);setQuery('');setFacets({});setFacetOptions({});setOverview(true)}}>← Все категории</button>
   <h2>{CATEGORIES.find(([id])=>category===id)?.[1] || 'Поиск по каталогу'}</h2>
   <div className="catalog-quick-terms" aria-label="Быстрый поиск">
     {quickTerms[category]?.map(term=><button key={term} type="button" className="secondary-btn" onClick={()=>{setQuery(term);search(geo,category,term)}}>{term}</button>)}
   </div>
 </div>}
 {browseCategories&&feature&&renderFacet(feature,true)}
 <div className={browseCategories?'catalog-content':''}>
 <form className="configuration-form catalog-filters" onSubmit={submitSearch}>
   {searchFields}
   {inlinePicker&&compatibleKeys.length>0&&<p className="catalog-compatibility-note">Показаны детали, совместимые с уже выбранными компонентами.</p>}
   {!inlinePicker&&compatibleKeys.length>0&&<label className="catalog-checkbox">
     <input type="checkbox" checked={useCompatibility} disabled={busy} onChange={event=>{
       setUseCompatibility(event.target.checked)
       search(geo,category,query,sort,0,facets,event.target.checked)
     }}/> Совпадение по известным характеристикам
   </label>}
   {!fixedCategory&&!browseCategories&&<label>Категория<Select value={category} onChange={e=>{clearResult();setCategory(e.target.value)}}>{CATEGORIES.map(([id,label])=><option key={id} value={id}>{label}</option>)}</Select></label>}
   {!inlinePicker&&<details className="offer-filters" open={geo.city_id?true:undefined}><summary>Город, доставка и цена</summary>
     <GeoControls value={geo} onChange={value=>{clearResult();setGeo(value)}} compact/>
     <div className="catalog-price-range"><label>Цена от, ₽<input type="number" min="1" max="100000000" value={minPrice} onChange={e=>setMinPrice(e.target.value)}/></label>
     <label>Цена до, ₽<input type="number" min="1" max="100000000" value={geo.max_price??''} onChange={e=>{clearResult();setGeo({...geo,max_price:e.target.value===''?null:Number(e.target.value)})}}/></label></div>
   </details>}
   {inlinePicker&&<label>Цена от, ₽<input type="number" min="1" max="100000000" value={minPrice} onChange={e=>setMinPrice(e.target.value)}/></label>}
   <div className="catalog-filter-stack">
     {browseCategories&&Object.entries(facetOptions).some(([key, values])=>key!==feature&&Object.keys(values).length>0)&&<h3>Характеристики</h3>}
     {facetOrder.filter(key=>!browseCategories||key!==feature).map(key=>renderFacet(key))}
     {(Object.values(facets).some(values=>values.length)||minPrice||geo.max_price)&&<button type="button" className="text-btn" onClick={resetFacets}>Сбросить фильтры</button>}
   </div>
 </form><div className="catalog-results-region">{busy&&!data&&<LoadingPanel title="Проверяем предложения" description="Ищем в загруженных прайсах и объявлениях." cards/>}{error&&<p role="alert" className="error">{error}</p>}
 {data&&<section className="offer-results">
 <header className="offer-results-bar">
   <div>
     <p className="offer-results-count">{`Найдено предложений: ${matchCount.toLocaleString('ru-RU')}`}</p>
     {matchedSources.length > 0 && <ul className="offer-source-counts" aria-label="Найдено по источникам">
       {matchedSources.map(source=><li key={source.source}>{source.label} · {source.matched_count ?? 0}</li>)}
     </ul>}
   </div>
   <Select aria-label="Сортировка предложений" value={sort} onChange={e=>{setSort(e.target.value);search(geo,category,query,e.target.value)}}><option value="price">Сначала дешевле</option><option value="expensive">Сначала дороже</option><option value="newest">Свежие наблюдения</option><option value="name">По названию</option></Select>
 </header>
 {!offers.length&&<div className="market-empty"><h4>Сейчас нет доступных предложений</h4><p>{data.diagnostics?.reason === 'filtered' ? 'Совпадения есть. Проверьте характеристики, город и пределы цены.' : data.diagnostics?.reason === 'catalog_historical' ? 'Срок использования цен из прайса истёк. Поиск возобновится после обновления каталога.' : data.diagnostics?.reason === 'catalog_empty' ? 'Нет загруженных публичных предложений для подбора.' : data.diagnostics?.reason === 'catalog_restricted' ? 'Прайс выбранного источника не открыт для публичного просмотра.' : data.diagnostics?.reason === 'source_unavailable' ? 'Часть источников временно недоступна. Попробуйте повторить поиск позже.' : (query.trim() ? 'Совпадений по модели нет. Попробуйте изменить запрос.' : 'В этой категории пока нет предложений.')}</p>{data.diagnostics?.reason === 'filtered' && (geo.city_id || geo.max_price || minPrice) && <button type="button" className="secondary-btn" onClick={broadenSearch}>Искать во всех городах без ограничения цены</button>}</div>}
 {groups.length < offers.length&&<p className="field-hint">Одинаковые исполнения объединены по артикулу производителя.</p>}
 <div className="store-offer-list">{groups.slice(0,limitShown).map(group=>{const [offer]=group;const selected=selectedOfferIds.includes(offer.id);return <article className={`panel compact-offer${inlinePicker&&offer.optimizer_eligible!==false ? ' pickable-offer' : ''}${selected?' is-selected':''}`} key={offer.id}>
 {inlinePicker&&onSelect&&offer.optimizer_eligible!==false&&<button className="offer-card-pick" type="button" aria-pressed={selected} aria-label={`${selected?'Убрать':'Выбрать'} ${offer.name}`} onClick={()=>onSelect({...offer,selection_scope:geo})}/>}
 <div className="catalog-offer-top"><CategoryImage category={offer.category}/><div className="catalog-offer-info"><strong title={offer.name}>{offer.name}</strong>
 <p className="field-hint catalog-specs">{['socket','chipset','ram_type','form_factor','vram_gb','capacity_gb','interface','watts','manufacturer'].flatMap(key=>(offer.catalog_specs?.[key]||[]).map(value=>facetValue(key,value))).slice(0,6).join(' · ')}</p>
 <p className="field-hint">{offer.source_label} · {offer.condition==='used'?'Б/у':'Новое'}{offer.observed_at?` · ${new Date(offer.observed_at).toLocaleDateString('ru-RU')}`:''}</p>
 <p className="field-hint">{offer.origin==='catalog_import'?(offer.availability==='in_stock'?'В наличии по прайсу · уточняйте в магазине':'Цена по прайсу · наличие уточняйте'):offer.source==='upgradelab'?'Цена со слов продавца':offer.price_verified_at?'Цена сверена · наличие уточняйте':'Цена требует проверки'}</p>
 </div></div><div className="catalog-offer-details"><details className="offer-evidence"><summary>Подробности</summary><p>{offerEvidence(offer)}</p>{offer.price_note && <p>{offer.price_note}</p>}{onSelect && offer.optimizer_eligible===false && <p>Предложение нельзя использовать для подбора сборки.</p>}</details></div>
 <div className="catalog-offer-buy"><p className="offer-price">{group.length>1?'от ':''}{offer.price_rub.toLocaleString('ru-RU')} ₽</p>
 {group.length>1&&<button type="button" className="text-btn catalog-price-compare" onClick={()=>setComparison(group)}>Сравнить цены ({group.length})</button>}
 {offer.total_known_cost_rub>offer.price_rub&&<small className="field-hint">С доставкой {offer.total_known_cost_rub.toLocaleString('ru-RU')} ₽</small>}
 <div className="result-actions"><a className="secondary-btn" href={offer.url} target="_blank" rel="noopener noreferrer">{offer.source==='upgradelab'?'К объявлению ↗':'В магазин ↗'}</a>{!inlinePicker&&onSelect&&offer.optimizer_eligible!==false&&<button type="button" className="secondary-btn" onClick={()=>onSelect({...offer,selection_scope:geo})}>{typeof selectLabel==='function'?selectLabel(offer):selectLabel}</button>}</div>
 </div></article>})}</div>{(groups.length>limitShown||canFetchMore)&&<button type="button" className="secondary-btn catalog-show-more" onClick={showMore} disabled={busy}>{busy?'Загружаем…':'Показать ещё'}</button>}</section>}
 </div></div></>}
 <Modal open={Boolean(comparison)} onClose={()=>setComparison(null)} title={comparison?.[0]?.name || 'Сравнить цены'}>
   <ul className="catalog-compare-list">{sortOffers(comparison || []).map(offer=><li key={offer.id}>
     <div><strong>{offer.source_label}</strong><small>{offer.observed_at?new Date(offer.observed_at).toLocaleDateString('ru-RU'):'Дата неизвестна'}</small></div>
     <strong>{offer.price_rub.toLocaleString('ru-RU')} ₽</strong>
     <a href={offer.url} target="_blank" rel="noopener noreferrer">К предложению ↗</a>
   </li>)}</ul>
   <p className="field-hint">Уточните наличие, доставку и итоговую цену у продавца.</p>
 </Modal></section>
}
