import { fpsText } from './performance.js'
import { MODES } from '../constants/game.js'
// Presentation only. Never promotes unknown/reference prices to verified ones.
export function buildTrust(choice) {
 if(choice.parts?.some(part=>part.price_basis==='reference'||part.price_status==='reference'))return {kind:'reference',label:'Справочная конфигурация',note:'Ориентировочная стоимость. Текущие цена и наличие не подтверждены.'}
 if(choice.purchase_state==='ready')return {kind:'verified',label:'Готово к покупке',note:'Оформление заказа зависит от магазина.'}
 if(choice.purchase_state==='verify_offers')return {kind:'draft',label:'Предложения требуют проверки',note:'Подбор завершён. Проверьте цены, наличие и доставку.'}
 if(!choice.purchase_state&&choice.status==='complete'&&choice.purchase_ready===true&&choice.prices_confirmed===true)return {kind:'verified',label:'Цены сверены',note:'Проверьте наличие, доставку и условия покупки.'}
 return {kind:'draft',label:'Предварительный подбор',note:'Цены и наличие уточняются при покупке.'}
}
export function distinctBuilds(choices) {
 const seen=new Set()
 return choices.filter(choice=>{const identity=JSON.stringify((choice.parts||[]).map(p=>[p.type,p.id,p.offer_id,p.name,p.price]).sort((a,b)=>a[0].localeCompare(b[0])));if(seen.has(identity))return false;seen.add(identity);return true}).slice(0,3)
}
export function variantHeading(choice) {
 if(choice.build_role&&choice.title)return choice.title
 if(choice.selection_policy==='target_fps'&&choice.title)return choice.title
 if(choice.variant_key==='recommended'&&choice.objective==='performance')return choice.workload==='cpu_work'?'Максимальная производительность CPU':'Максимальная игровая производительность'
 if(choice.variant_key==='recommended'&&choice.objective==='economy')return 'Экономичная'
 return {recommended:'Сбалансированная',performance:'Производительный вариант',value:'Цена и возможности',hybrid_comparison:'Справочная альтернатива'}[choice.variant_key]||choice.title||'Вариант сборки'
}
export function compatibilityLabel(choice) {
 if(choice.compatibility_status==='incompatible')return 'Есть несовместимость — состав требует изменения'
 if(choice.technical_compatibility_confirmed===true&&choice.compatibility_status==='compatible')return 'Совместимость по известным характеристикам проверена'
 return null
}
function profileRange(choice, evidence) {
 const {minimum,maximum}=choice.fps_outlook||{}
 const fps=evidence?.average_fps
 return evidence?.technical_details?.status==='legacy_profile_estimate' &&
  Number.isFinite(minimum)&&Number.isFinite(maximum)&&minimum<=fps&&fps<=maximum ? {minimum,maximum} : null
}
export function buildMetric(choice) {
 if(choice.integrated_graphics)return {kind:'office',label:'Назначение',value:'Учёба и работа',note:'Для браузера, документов, видеосвязи и программирования.'}
 if(choice.workload==='cpu_work'&&choice.work_assessment){
  const {vram_gb,ram_gb}=choice.work_assessment
  return vram_gb ? {kind:'work',label:'Видеопамять',value:`${vram_gb} ГБ`}
   : {kind:'work',label:'Оперативная память',value:ram_gb?`${ram_gb} ГБ`:'Неизвестна'}
 }
 if(choice.workload==='cpu_work')return {kind:'cpu',label:choice.selection_basis==='gpu_work_mark'?'G3D Mark':'CPU Mark',value:Number.isFinite(choice.selection_score)?choice.selection_score.toLocaleString('ru-RU'):'Нет данных',note:'Аппаратный ориентир, не скорость конкретных приложений.'}
 const result=choice.fps_result||choice.fps_v4_evidence
 const evidence=result?.current||result
 const measured=evidence?.result_type==='measured_system_fps'||evidence?.measurement_type==='measured'
 if(Number.isFinite(evidence?.average_fps)){
  const bounds=profileRange(choice,evidence)
  const range=!measured&&bounds?` Оценочный диапазон ${bounds.minimum}–${bounds.maximum} FPS.`:''
  return {kind:'system_fps',label:measured?'FPS по тесту':'Прогноз FPS',value:`${measured?'':'~'}${Math.round(evidence.average_fps)}`,note:measured?'Опубликованное измерение этой связки; это не повторный тест вашего ПК.':(evidence?.confidence_label||'Расчётная оценка, не замер в игре.')+range}
 }
 const scenario=evidence?.requirements_anchored_estimate
 if(scenario?.available&&Number.isFinite(scenario.scenario_fps)){const bounds=scenario.scenario_fps_sensitivity_range;return {kind:'experimental_scenario',label:'Экспериментальный сценарий FPS',value:`~${Math.round(scenario.scenario_fps)}${bounds?.length===2?` (${Math.round(bounds[0])}–${Math.round(bounds[1])})`:''}`,note:'Математический сценарий по требованиям игры и PassMark; не измерение и не подтверждённый прогноз.'}}
 if(Number.isFinite(evidence?.gpu_oriented_fps)){
  const details=evidence?.technical_details?.gpu_estimate_details||{}
  const range=evidence?.gpu_reference_range||details.fps_range
  const populationRange=evidence?.gpu_reference_range_type==='catalog_game_population_percentiles_not_prediction_interval'
  const broad=evidence?.technical_details?.status==='catalog_gpu_reference_only'
  const rangeNote=Array.isArray(range)&&range.length===2
   ? (populationRange?` Разброс центральных 80% игр в каталоге: ${Math.round(range[0])}–${Math.round(range[1])} FPS; это не интервал прогноза выбранной игры.`:` Диапазон источника: ${Math.round(range[0])}–${Math.round(range[1])} FPS.`)
   : ''
  return {kind:'gpu_oriented',label:broad?'Широкий GPU-ориентир по каталогу игр':evidence?.result_label||'Ориентир FPS видеокарты',value:`~${Math.round(evidence.gpu_oriented_fps)}`,note:(evidence?.confidence_label||'Это внешняя оценка видеокарты, не FPS полной системы.')+rangeNote}
 }
 if(evidence?.result_type==='unavailable'||evidence?.status==='insufficient_data')return {kind:'unavailable',label:'Оценка недоступна',value:'—',note:'Для этой конфигурации нет сопоставимого прогноза FPS всей системы.'}
 return {kind:'gaming',label:choice.fps_outlook?'Оценочный диапазон FPS':'Прогноз FPS',value:fpsText(choice.fps,choice.fps_outlook),note:'Расчётная оценка игрового FPS.'}
}

export function compactPart(part, choice) {
 if(part.type==='CPU')return part.name.match(/\b(?:Ryzen\s+[3579]\s+(?:PRO[ -]+)?\d{4,5}[A-Z0-9]*|Core\s+(?:Ultra\s+[3579]\s+\d{3}[A-Z]*|i[3579]-\d{4,5}[A-Z]*))/i)?.[0] || part.name
 if(part.type==='GPU'){
  const model=part.name.match(/\b(?:RTX\s*5090\s*D(?:\s*V2)?|(?:RTX|GTX|GT)\s*\d{3,4}(?:\s*Ti)?(?:\s*SUPER)?|RX\s*\d{4}(?:\s*(?:XTX|XT|GRE))?|Arc\s*[AB]\d{3})\b/i)?.[0]
   ?.replace(/^RTX\s*5090\s*D(?:\s*(V2))?$/i, (_, revision) => revision ? 'RTX 5090 D V2' : 'RTX 5090 D')
  const vram=part.vram_gb ?? choice.work_assessment?.vram_gb
  return [model||part.name,vram?`${vram} ГБ`:null].filter(Boolean).join(', ')
 }
 if(part.type==='memory'){
  const memory=choice.memory_configuration
  if(memory?.capacity_gb){
   const kit=memory.modules>1&&memory.capacity_gb%memory.modules===0?`${memory.modules}×${memory.capacity_gb/memory.modules} ГБ`:null
   return [[`${memory.capacity_gb} ГБ`,memory.ram_type].filter(Boolean).join(' '),kit].filter(Boolean).join(', ')
  }
 }
 if(part.type==='storage'&&part.quality?.capacity_gb){
  const {capacity_gb,interface:connection}=part.quality
  return `SSD${connection?` ${connection}`:''}, ${capacity_gb>=1000&&capacity_gb%1000===0?`${capacity_gb/1000} ТБ`:`${capacity_gb} ГБ`}`
 }
 return part.name.replace(/^(?:Процессор|Видеокарта|Оперативная память|Накопитель)\s*(?:[·:–—-]\s*|\s+)/iu,'')
}

export function buildFormState(form, previous, step) {
 const stale = Boolean(previous) && JSON.stringify(form) !== previous
 return {stale, blockSubmit: step === 2 && Boolean(previous) && !stale}
}

export function gpuClearanceText(fit) {
 if(Number.isFinite(fit?.gpu_clearance_mm)){
  return `Длина видеокарты ${fit.gpu_length_mm} мм · корпус до ${fit.case_gpu_limit_mm} мм · запас по длине ${fit.gpu_clearance_mm} мм`
 }
 if(fit?.reason==='case_gpu_length')return 'Видеокарта не помещается в корпус по длине.'
 if(fit?.missing?.includes('case_gpu_length'))return 'Совместимость по длине видеокарты не подтверждена. Проверьте габариты перед покупкой.'
 return null
}

export function buildTargetSummary(choice, target, rangeShown = false) {
 if(choice.gaming_fallback)return 'Игровой вариант в бюджете не найден. Эта сборка рассчитана на повседневные задачи.'
 const result=choice.fps_result||choice.fps_v4_evidence
 const evidence=result?.current||result
 const fps=evidence?.average_fps
 if(Number.isFinite(fps)){
  const measured=evidence.result_type==='measured_system_fps'||evidence.measurement_type==='measured'
  const meets=fps>=target
  if(measured)return `В опубликованном тесте: ${Math.round(fps)} FPS; ${meets?'уровень цели достигнут в условиях источника':'до цели не хватает '+Math.round(target-fps)+' FPS'}.`
  const bounds=profileRange(choice,evidence)
  if(bounds){
   const {minimum,maximum}=bounds
   const range=rangeShown?'':` Оценочный диапазон ${minimum}–${maximum} FPS.`
   const conclusion=maximum<target?'Диапазон ниже цели.':
    minimum<target||!meets?'Цель не подтверждена.':'Диапазон по модели не ниже цели.'
   return `Центральный прогноз — около ${Math.round(fps)} FPS.${range} ${conclusion}`
  }
  return `По расчётному прогнозу: около ${Math.round(fps)} FPS; ${meets?'цель достигнута по модели':'до цели не хватает '+Math.round(target-fps)+' FPS'}. Это не игровой замер.`
 }
 const details=choice.recommendation_details
 if(details?.reference_status && details.game_requirements?.length){
  const status=details.reference_status==='below'?'Сборка ниже рекомендованного уровня.':
   details.reference_status==='meets_reference'?'Достигнут расчётный ориентир по требованиям.':'Сопоставление требований неполное.'
  const targets=details.game_requirements.filter(ref=>ref.target_fps).map(ref=>
   [ref.game,ref.target_resolution,ref.target_preset,ref.target_fps+' FPS'].filter(Boolean).join(' · '))
  const reference=targets.length?' Ориентир разработчика — '+targets.join(', ')+'.':''
  const requested=MODES.find(mode=>mode.value===choice.mode)?.label
  return (requested?'Выбран режим '+requested+'. ':'')+status+reference+' FPS этой сборки в выбранном режиме не подтверждён.'
 }
 const scenario=evidence?.requirements_anchored_estimate
 if(scenario?.available)return 'Есть экспериментальный сценарий около '+Math.round(scenario.scenario_fps)+' FPS; цель не подтверждена измерениями.'
 if(evidence?.result_type==='gpu_reference_only'||evidence?.gpu_oriented_fps!=null)
  return 'Есть только ориентир видеокарты; целевой FPS всей системы не проверен.'
 const {minimum,maximum}=choice.fps_outlook||{}
 if(!evidence&&Number.isFinite(minimum)&&Number.isFinite(maximum)){
  const range=rangeShown?'':`Оценочный диапазон ${minimum}–${maximum} FPS.`
  const central=Number.isFinite(choice.fps)?`Центральный прогноз — около ${Math.round(choice.fps)} FPS.`:''
  const conclusion=maximum<target?'Диапазон ниже цели.':
   minimum<target||!Number.isFinite(choice.fps)||choice.fps<target?'Цель не подтверждена.':'Диапазон по модели не ниже цели.'
  return [range,central,conclusion].filter(Boolean).join(' ')
 }
 return 'FPS всей системы для этой конфигурации не рассчитан; цель не подтверждена.'
}
