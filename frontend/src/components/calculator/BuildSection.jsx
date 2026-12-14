import { offerLink } from '../../lib/shoppingList'
import { RecommendationDetails } from './RecommendationDetails'
import { useRequirementsRefresh } from '../../hooks/useSteamRequirements'
import { compatibilityLabel, buildMetric, buildTargetSummary, distinctBuilds, buildFormState, gpuClearanceText } from '../../lib/buildPresentation'
import { publicSourceIds } from '../../lib/publicSources'
import { Select } from '../ui/Select'
import { BuildSummary } from './BuildSummary'
import { CategoryImage } from '../CategoryImage'
import { GeoControls } from '../GeoControls'
import { compatibilityNotice } from '../../lib/offerEvidence.js'
import { Icon } from '../ui/Icon'
import { AdaptiveFpsDetails } from './FpsEvidence'
import { useRef, useState } from 'react'
import { runSearch } from '../../api/searchJobs'
import { useSearchJob } from '../../hooks/useSearchJob'
import { FlowSteps, TargetFps } from './FlowSteps'
import { GamePicker } from './GamePicker'
import { GAMES, MODES } from '../../constants/game'
import { StoreOffers } from '../StoreOffers'
import { Modal } from '../ui/Modal'
import { Button } from '../ui/Button'
import { LoadingPanel } from '../ui/LoadingPanel'
import { BuildChoices, WorkAssessment } from './BuildChoices'
import { AssemblyPartialResult, AssemblyPriceNotice, PartPriceEvidence } from './AssemblySearchSummary'

function selectedBuild(choice, config) {
  const { alternatives, ...build } = choice
  return {...build, config: {...config, ...choice.actual_config, selected_cpu_id: choice.parts.find(part => part.type === 'CPU')?.id, selected_gpu_id: choice.parts.find(part => part.type === 'GPU')?.id, selected_case_offer_id: choice.parts.find(part => part.type === 'case')?.offer_id || null}}
}

export function BuildSection({ onSave, onFind, active = true, onCustomize, onExit }) {
  const formRef = useRef(null)
  const resultRef = useRef(null)
  const [step, setStep] = useState(0)
  const [form,setForm] = useState({condition:'any',purpose:'gaming',task_description:'',workload:'gaming',selected_cpu_id:null,selected_gpu_id:null,pricing_mode:'offers',city_id:null,geo_mode:'all',max_price:null,budget:'',target_fps:60,game:'',additional_games:[],minimum_storage_gb:'',mode:'1080p_high',socket:'AUTO',ram_type:'AUTO',ram_capacity_gb:16,price_sources:publicSourceIds(),allow_store_fallback:false,allow_platform_change:true,auto_parts:true,case_style:'any'})
  const [result,setResult] = useState(null)
  const search = useSearchJob()
  const [partial,setPartial] = useState(null)
  const [busy,setBusy] = useState(false)
  const [requirementsChanged,setRequirementsChanged] = useState(false)
  useRequirementsRefresh(result?.config?.workload === 'gaming' ? result.config.game : null,
    result?.fps_result?.requirements_enrichment?.version, busy, () => setRequirementsChanged(true))
  const [searchStartedAt,setSearchStartedAt] = useState(null)
  const [error,setError] = useState('')
  const [choices,setChoices] = useState([])
  const [stretch,setStretch] = useState([])
  const [choiceConfig,setChoiceConfig] = useState(null)
  const [choicesOpen,setChoicesOpen] = useState(false)
  const [lastSearchFingerprint,setLastSearchFingerprint] = useState('')
  const {stale, blockSubmit} = buildFormState(form, lastSearchFingerprint, step)
  const unchanged = choices.length > 0 && blockSubmit
  const set = key=>event=>{
    const value=event.target.value
    setForm(current=>({...current,[key]:value}))
  }
  async function submit(event, retry=false, budgetOverride=null) {
    event.preventDefault();if(busy)return
    const searchForm = budgetOverride === null ? form : {...form,budget:String(budgetOverride)}
    const fingerprint=JSON.stringify(searchForm)
    if (!retry && unchanged) return
    const needsGame = form.workload === 'gaming' && (!form.game || form.additional_games.some(game => !game))
    if (needsGame) {
      setError('Выберите игру или отключите игровой режим.')
      setStep(0)
      return
    }
    const invalid = [...(formRef.current?.elements || [])].find(field =>
      field.willValidate && !field.validity.valid)
    if (invalid) {
      setStep(Number(invalid.closest('[data-flow-step]')?.dataset.flowStep ?? step))
      requestAnimationFrame(() => invalid.reportValidity())
      return
    }
    if (!retry && step < 2) {
      setError('')
      setStep(step === 0 && form.workload !== 'gaming' ? 2 : step + 1)
      return
    }
    setSearchStartedAt(Date.now())
    if(publicSourceIds(form.price_sources).length===0){setError('Выберите хотя бы одну площадку.');return}setBusy(true);setError('');setRequirementsChanged(false);setResult(null);setPartial(null);setChoices([]);setStretch([]);setChoicesOpen(true)
    if(budgetOverride !== null){setForm(searchForm);setStep(2)}
    const config = {...searchForm,catalog_only:true,include_stretch:true,selection_policy:'target_fps',pricing_mode:'offers',allow_store_fallback:false,price_sources:publicSourceIds(form.price_sources),scenario:'build',game:form.game || GAMES[0].value,additional_games:form.workload==='gaming'?form.additional_games:[],budget:searchForm.budget===''?null:Number(searchForm.budget),minimum_storage_gb:form.minimum_storage_gb===''?null:Number(form.minimum_storage_gb),target_fps:form.workload==='gaming'?Number(form.target_fps):60,ram_capacity_gb:Number(form.ram_capacity_gb)}
    setChoiceConfig(config)
    try {
      const data = await search.run(options=>runSearch('assemble',config,{...options,withSelection:true}))
      setStretch(data.stretch_alternatives||[])
      setLastSearchFingerprint(fingerprint)
      if(data.status==='partial'){
        setPartial(data);setChoicesOpen(false)
        requestAnimationFrame(()=>resultRef.current?.scrollIntoView({block:'start'}))
        return
      }
      setChoices(distinctBuilds([data,...(data.alternatives || [])]))
      setResult(selectedBuild(data, config));setChoicesOpen(false)
      requestAnimationFrame(()=>resultRef.current?.scrollIntoView({block:'start'}))
    }
    catch(e){setError(e.message);setChoicesOpen(false)} finally{setBusy(false)}
  }
  function editBuild() {
    setStep(0)
    formRef.current?.scrollIntoView({ block: 'start' })
    requestAnimationFrame(() => formRef.current?.elements.namedItem('build_budget')?.focus({ preventScroll: true }))
  }

  return <section className="build-section space-y-6">
    <div className="builder-layout">
      <form ref={formRef} noValidate id="assembly-form" className="configuration-form panel builder-form flow-form" onSubmit={submit}>
        <div className="builder-form-heading"><span className="section-icon"><Icon name="box" size={23}/></span><div><h2>Собрать ПК</h2><p>Укажите бюджет и задачу. Подберём детали, включая корпус.</p></div></div>
        <FlowSteps labels={["Задачи", "Производительность", "Покупка"]} step={step} onBack={index=>setStep(index===1&&form.workload!=='gaming'?0:index)}/>
        <div className="flow-panel">
          <div data-flow-step="0" hidden={step!==0}>
          <fieldset className="builder-step"><legend>Главное о вашем ПК</legend><div className="form-grid">
            <label className="budget-field">Бюджет на весь ПК, ₽<input name="build_budget" type="number" placeholder="Без ограничения" min="1" max="10000000" value={form.budget} onChange={set('budget')}/><small>Без периферии и доставки</small></label>
            <label className="workload-description">Задачи и программы<textarea rows={5} maxLength={1000} value={form.task_description} onChange={set('task_description')} placeholder="Например, монтаж в DaVinci Resolve и проекты в Docker"/></label>
            <label className="checkbox-label"><input type="checkbox" checked={form.workload==='gaming'} onChange={e=>setForm({...form,purpose:e.target.checked?'gaming':'programming',workload:e.target.checked?'gaming':'cpu_work'})}/>Буду играть</label>
          </div></fieldset>
          {form.workload === 'gaming' && <fieldset className="builder-step game-settings">
            <legend>Во что будете играть</legend>
            <GamePicker value={form.game} onChange={game=>setForm(current=>({...current,game}))}/>
            {form.additional_games.map((game,index)=><div key={index} className="additional-game">
              <GamePicker label={`Игра ${index+2}`} value={game} onChange={name=>setForm(current=>({...current,additional_games:current.additional_games.map((item,i)=>i===index?name:item)}))}/>
              <button type="button" className="remove-additional-game" aria-label={`Удалить игру ${index+2}`} title="Удалить игру" onClick={()=>setForm(current=>({...current,additional_games:current.additional_games.filter((_,i)=>i!==index)}))}>×</button>
            </div>)}
            {form.additional_games.length<2&&<button type="button" className="text-btn" onClick={()=>setForm(current=>({...current,additional_games:[...current.additional_games,'']}))}>Добавить игру</button>}
          </fieldset>}
          </div>
          {form.workload === 'gaming' && <fieldset data-flow-step="1" hidden={step!==1} className="builder-step">
            <legend>Графика и плавность</legend>
            <div className="form-grid">
              <label>Разрешение и графика<Select value={form.mode} onChange={set('mode')}>{MODES.map(mode=><option key={mode.value} value={mode.value}>{mode.label}</option>)}</Select></label>
              <TargetFps value={form.target_fps} onChange={target_fps=>setForm(current=>({...current,target_fps}))}/>
            </div>
          </fieldset>}
          <fieldset data-flow-step="2" hidden={step!==2} className="builder-step">
            <legend>Где покупать</legend>
            <div className="purchase-controls"><GeoControls value={form} onChange={setForm} compact/></div>
            <label>Состояние деталей<Select value={form.condition} onChange={set('condition')}><option value="any">Новые и б/у</option><option value="new">Только новые</option><option value="used">Только б/у</option></Select></label>
          </fieldset>
          {error&&<div className="flow-error error" role="alert">{error}</div>}
          <div className="flow-footer">
            <Button type="button" variant="secondary" disabled={busy} onClick={step===0?onExit:()=>setStep(step===2&&form.workload!=='gaming'?0:step-1)}>{step===0?'На главную':'Назад'}</Button>
            <Button type="submit" loading={busy} disabled={busy||(step===2&&unchanged)}>{busy?'Подбираем…':step<2?'Продолжить':unchanged?'Параметры не изменились':'Подобрать сборки'}</Button>
          </div>
        </div>
      </form>
      <aside className="builder-sidebar"><div className="budget-card"><p className="eyebrow">Ваш ориентир</p><strong>{form.budget?Number(form.budget).toLocaleString('ru-RU')+' ₽':'Без ограничения'}</strong><span>На весь системный блок</span><div><Icon name="chip"/><Icon name="gpu"/><Icon name="drive"/><Icon name="box"/></div><p>{form.workload==='cpu_work'?'Сравнивайте характеристики для ваших приложений и полную стоимость.':'Сравнивайте цену, состав и прогноз FPS.'}</p></div></aside>
    </div>
    {busy&&!choicesOpen&&<LoadingPanel title="Подбираем варианты сборки" description={search.progress} startedAt={searchStartedAt} cards
      onCancel={search.canCancel?search.cancel:null} cancelError={search.cancelError}/>}
    {requirementsChanged&&result&&lastSearchFingerprint===JSON.stringify(form)&&<div className="result-actions">
      <span role="status">В Steam появились обновлённые требования к игре.</span>
      <Button type="button" variant="secondary" onClick={event=>submit(event,true)}>Обновить подбор</Button>
    </div>}
    <Modal open={active&&choicesOpen&&busy} onClose={()=>setChoicesOpen(false)} title="Собираем варианты для вас" size="wide">
      <LoadingPanel title="Подбираем совместимые детали" description={search.progress} startedAt={searchStartedAt} cards
        onCancel={search.canCancel?search.cancel:null} cancelError={search.cancelError}/>
    </Modal>
    {stale&&!busy&&(partial||result)&&<p role="status">Параметры изменились. Запустите подбор заново, чтобы увидеть актуальные сборки.</p>}
    <div ref={resultRef} className="build-results-anchor" hidden={stale}>
      {partial&&!busy&&<AssemblyPartialResult data={partial} showFullShortfall={!stretch.length} onRetry={()=>submit({preventDefault(){}},true)} onEdit={editBuild}/>}
      {!busy&&(choices.length>1||stretch.length>0)&&<BuildChoices choices={choices} stretchChoices={stretch}
        targetFps={choiceConfig?.target_fps} selected={result?.variant_key}
        onBudget={budget=>submit({preventDefault(){}},true,budget)}
        onSelect={choice=>{
          setResult(selectedBuild(choice,choiceConfig))
          requestAnimationFrame(()=>document.getElementById('selected-build')?.scrollIntoView({block:'start'}))
        }}/>}
      {result?.gaming_fallback&&choices.length===1&&!stretch.length&&<p role="status">{buildTargetSummary(result,choiceConfig?.target_fps)}</p>}
      {result&&<div id="selected-build">
        {onCustomize&&<Button type="button" variant="secondary" onClick={()=>onCustomize(result)}>Изменить комплектующие</Button>}
        <BuildResult result={result} onSave={()=>onSave(result)} onFind={onFind}/>
      </div>}
    </div>
  </section>
}

function QualityDetails({ quality }) {
  if(!quality)return null
  return <details className="part-quality">
    <summary><Icon name="shield" size={13}/>{quality.label}</summary>
    <ul>{quality.claims.map(claim => <li key={claim}>{claim}</li>)}</ul>
    {quality.source_url && <a href={quality.source_url} target="_blank" rel="noopener noreferrer">Характеристики производителя</a>}
    <p>{quality.basis}</p>
    {quality.vrm_test_url && <a href={quality.vrm_test_url} target="_blank" rel="noopener noreferrer">Независимый тест VRM</a>}
    {quality.board_compatibility && <p>{quality.board_compatibility.basis} <a href={quality.board_compatibility.source_url} target="_blank" rel="noopener noreferrer">Проверка слота платы</a></p>}
  </details>
}

const partLabels = {CPU:'Процессор',GPU:'Видеокарта',motherboard:'Материнская плата',memory:'Оперативная память',storage:'Накопитель',psu:'Блок питания',case:'Корпус',cooler:'Кулер CPU'}
const partIcons = {CPU:'chip',GPU:'gpu',motherboard:'chip',memory:'chip',storage:'drive',psu:'shield',case:'box',cooler:'fan'}

export function BuildResult({ result, onSave, onFind }) {
  const [compare,setCompare]=useState(null)
  const [saving,setSaving]=useState(false)
  async function save(){setSaving(true);try{await onSave?.()}finally{setSaving(false)}}
  return <section className="panel build-result result-reveal"><div className="build-result-main"><header className="build-result-heading"><div><p className="eyebrow">Ваша конфигурация</p><h2>{result.title||'Подобранная сборка'}</h2></div><div className="build-fps"><strong>{buildMetric(result).value}</strong><span>{buildMetric(result).label}</span></div></header><p className="choice-compatibility">{compatibilityLabel(result)}</p><AssemblyPriceNotice draft={result.status==='draft'||result.purchase_ready===false} note={result.price_note}/>{result.task_requirements?.detected_workloads?.length>0&&<p className="field-hint">Учтены задачи: {result.task_requirements.detected_workloads.join(', ')}. Минимум памяти — {result.task_requirements.minimum_ram_gb} ГБ.</p>}
  <WorkAssessment assessment={result.work_assessment}/>
  {result.parts.some(part=>part.type==='GPU')&&gpuClearanceText(result.physical_compatibility)&&
    <p className="field-hint">{gpuClearanceText(result.physical_compatibility)}</p>}
  {result.recommendation_details?.game_requirements?.length>0&&
    <p className="field-hint">{buildTargetSummary(result,result.config?.target_fps)}</p>}
  {result.game_forecasts?.length>1&&<ul className="build-game-forecasts">{result.game_forecasts.map(item=><li key={item.game}>{item.game} · {item.fps==null?'Нет оценки':`${item.kind==='measured_system_fps'?'':'≈'}${Math.round(item.fps)} FPS`}</li>)}</ul>}{result.hardware_metrics&&<dl className="build-hardware-facts"><div><dt>Сценарий</dt><dd>{result.fps_game||result.game} · {result.mode?.replace('_',' ')}</dd></div><div><dt>Память</dt><dd>{result.hardware_metrics.ram_modules} мод. · {result.hardware_metrics.ram_capacity_gb} ГБ{result.hardware_metrics.ram_factory_kit?' · KIT':''}</dd></div><div><dt>SSD</dt><dd>{result.hardware_metrics.storage_capacity_gb} ГБ · {result.hardware_metrics.storage_interface}</dd></div></dl>}{result.recommendation_details
  ? <RecommendationDetails evidence={result.recommendation_details} parts={result.parts} fpsDetails={<AdaptiveFpsDetails inline result={result.fps_result||result.fps_v4_evidence}/>}/>
  : result.workload!=='cpu_work'&&<AdaptiveFpsDetails result={result.fps_result||result.fps_v4_evidence}/>}<div className="build-composition-wrap"><table className="build-composition" role="table">
  <caption>Цены и источники</caption>
  <thead role="rowgroup"><tr role="row"><th scope="col">Деталь</th><th scope="col">Модель</th><th scope="col">Цена</th><th scope="col">Источник и дата цены</th></tr></thead>
  <tbody role="rowgroup">{result.parts.map(part=><tr role="row" key={part.type}><th scope="row">{partLabels[part.type] || part.type}</th>
    <td>{part.price_offer_name || part.name}{['motherboard', 'case'].includes(part.type) && <QualityDetails quality={part.quality}/>}</td><td>{part.price == null ? 'Не указана' : part.price.toLocaleString('ru-RU')+' ₽'}</td><td><div className="build-source-cell"><span>{part.price_source || 'Источник не указан'}{part.price_date && !Number.isNaN(Date.parse(part.price_date)) && <> · {new Date(part.price_date).toLocaleDateString('ru-RU')}</>}</span>{offerLink(part.price_url) ? <a className="secondary-btn build-store-link" href={offerLink(part.price_url)} target="_blank" rel="noopener noreferrer">{(part.price_market === 'used_ru' || /[?&]tab=marketplace(?:&|$)/.test(part.price_url)) ? 'К объявлению' : 'В магазин'} ↗</a> : <small>Ссылка на товар отсутствует</small>}</div></td></tr>)}</tbody>
</table></div>{result.compatibility_notes?.length > 0 && <details className="compatibility-details"><summary>Что проверить перед покупкой</summary><ul className="field-hint">{result.compatibility_notes.map(note=><li key={note}>{note}</li>)}</ul></details>}</div><BuildSummary result={result} onSave={onSave?save:undefined} saving={saving}/><Modal open={Boolean(compare)} onClose={()=>setCompare(null)} title="Предложения на площадках" size="lg">{compare&&<StoreOffers key={compare.name} initialQuery={compare.name} category={compare.type} hardwareId={compare.id}/>}</Modal></section>
}
