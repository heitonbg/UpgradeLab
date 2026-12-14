import { publicSourceIds } from '../../lib/publicSources'
import { Select } from '../ui/Select'
import { GeoControls } from '../GeoControls'
import { useRef, useState } from 'react'
import { Button } from '../ui/Button'
import { HardwareSearch } from '../ui/HardwareSearch'
import { Modal } from '../ui/Modal'
import { GamePicker } from './GamePicker'
import { MODES } from '../../constants/game'
import { AutoDetectButton } from '../AutoDetectButton'
import { matchHardware, parseSystemReport } from '../../lib/hardware'
import { FlowSteps, TargetFps } from './FlowSteps'
import { Icon } from '../ui/Icon'

export function CalculatorForm({ cpus, gpus, onSubmit, loading, onExit }) {

  const [cpuId, setCpuId] = useState(null)
  const [gpuId, setGpuId] = useState(null)
  const [manual, setManual] = useState(() => {
    try { return JSON.parse(localStorage.getItem('upgradelab-installed-models')) || {} }
    catch { return {} }
  })
  function updateManual(next) {
    setManual(next)
    try { localStorage.setItem('upgradelab-installed-models', JSON.stringify(next)) } catch {}
  }
  const resolvedCpu = manual.cpu?.trim() ? matchHardware(cpus, manual.cpu)?.id : cpuId
  const resolvedGpu = manual.gpu?.trim() ? matchHardware(gpus, manual.gpu)?.id : gpuId
  const [installedParts,setInstalledParts] = useState({})
  const [step, setStep] = useState(0)
  const [game, setGame] = useState('')
  const [mode, setMode] = useState(MODES[0].value)
  const [gaming,setGaming]=useState(true)
  const [taskDescription,setTaskDescription]=useState('')
  const workPurpose = taskDescription.trim() ? 'programming' : ''
  const [memory,setMemory]=useState({capacity_gb:'',type:'',channels:''})
  const [budget, setBudget] = useState('')
  const [geo,setGeo]=useState({city_id:null,geo_mode:'all',max_price:null})
  const priceSources = geo.price_sources ?? publicSourceIds()
  const [targetFps, setTargetFps] = useState(60)
  const aiMode = 'off'
  const [pasteOpen, setPasteOpen] = useState(false)
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const [importInfo, setImportInfo] = useState('')
  const fileInput = useRef(null)
  const [lastCalculation,setLastCalculation]=useState('')
  const calculationKey=JSON.stringify([resolvedCpu,resolvedGpu,manual,game,mode,budget,geo,priceSources,targetFps,aiMode,installedParts,gaming,workPurpose,taskDescription,memory])

  function importReport(raw) {
    try {
      const report = parseSystemReport(raw)
      const cpu = report.cpus.map(c=>matchHardware(cpus, c.name)).find(Boolean)
      const gpu = report.gpus.map(g=>matchHardware(gpus, g.name)).find(Boolean)
      // Clear prior values: an unrecognized model must not leave an old choice.
      setCpuId(cpu?.id ?? null)
      setGpuId(gpu?.id ?? null)
      updateManual({cpu: cpu ? '' : String(report.cpus[0]?.name || '').slice(0,180),
        gpu: gpu ? '' : String(report.gpus[0]?.name || '').slice(0,180)})
      const mem = report.memory || {}
      const capacity = Number(mem.capacity_gb)
      const parts = [cpu ? `CPU: ${cpu.name}` : `CPU: ${report.cpus[0]?.name || 'не определён'} — выберите модель`, gpu ? `GPU: ${gpu.name}` : `GPU: ${report.gpus.map(g=>g.name).join(', ') || 'не определён'} — выберите модель`]
      setMemory({capacity_gb:Number.isInteger(capacity)&&capacity>=2&&capacity<=512?capacity:'',
        type:['DDR3','DDR4','DDR5'].includes(mem.type)?mem.type:'',
        channels:[1,2].includes(mem.channels)?mem.channels:mem.module_count===1&&['DDR3','DDR4'].includes(mem.type)?1:''})
      if (capacity >= 2) parts.push(`RAM: ${capacity} ГБ${mem.type ? ` ${mem.type}` : ''}.`)
      const models = report.installed || {}
      const memory = (mem.modules || []).map(m=>m.part_number).filter(Boolean).join(' + ')
      setInstalledParts(Object.fromEntries(Object.entries({...models,memory}).filter(([k,v])=>['motherboard','psu','cooler','memory','case'].includes(k) && typeof v==='string' && v.trim()).map(([k,name])=>[k,{name}])))
      if(mem.module_count) parts.push('Установлено модулей: '+mem.module_count)
      setImportInfo(parts.join('\n'))
      setError('');setPasteOpen(false);setText('')
    } catch (e) { setError(e.message || 'Не удалось прочитать отчёт.') }
  }

  async function importFile(event) {
    const file = event.target.files?.[0]
    if (!file) return
    if (file.size > 100000) { setError('Слишком большой файл. Выберите отчёт UpgradeLab до 100 КБ.'); return }
    try { importReport(await file.text()) } catch { setError('Не удалось прочитать файл.') }
    event.target.value = ''
  }

  async function submit(event) {
    event.preventDefault()
    if(loading)return
    if (step === 0 && (!(resolvedCpu || manual.cpu?.trim()) || !(resolvedGpu || manual.gpu?.trim()))) { setError('Укажите процессор и видеокарту.'); return }
    if (step === 1 && (gaming ? !game : !workPurpose)) { setError('Выберите игру или опишите рабочие задачи.'); return }
    const invalid = [...event.currentTarget.elements].find(field =>
      !field.closest('[hidden]') && field.willValidate && !field.validity.valid)
    if (invalid) {
      const details = invalid.closest('details')
      if (details) details.open = true
      invalid.reportValidity()
      return
    }
    if (step < 2) { setError(''); setStep(step + 1); return }
    if(lastCalculation===calculationKey)return
    if (!resolvedCpu || !resolvedGpu) {
      setError('Названия сохранены. Для расчёта нужны аппаратные показатели CPU и GPU, которых нет в справочнике.')
      return
    }
    if( (gaming && !game) || (!gaming && !workPurpose)){setError('Выберите CPU, GPU и укажите, для чего нужен апгрейд. Для игр выберите игру.');return}
    setError('')
    if(priceSources?.length===0){setError('Выберите хотя бы одну площадку.');return}
    const completed=await onSubmit({ geo, cpuId:resolvedCpu, gpuId:resolvedGpu, ramId: null,
      installedModels:Object.fromEntries(Object.entries(installedParts).filter(([,part])=>part?.name?.trim()).map(([category,part])=>[category,part.name.trim().slice(0,180)])),
      ramManual:memory.capacity_gb?{capacity_gb:Number(memory.capacity_gb),type:memory.type||null,channels:memory.channels?Number(memory.channels):null}:null,
      workPurpose,taskDescription,gaming,game, mode, budget: budget === '' ? null : Number(budget), aiMode, sellMode:'budget_only', targetFps: Number(targetFps), priceSources:publicSourceIds(priceSources), expectedSalePrice:null })
    if(completed===true)setLastCalculation(calculationKey)
  }

  return <div className="configuration-panel">
    <div hidden={step!==0}><details className="flow-import"><summary><Icon name="drive" size={18}/><span>Заполнить из отчёта компьютера<small>Импорт вместо ручного выбора</small></span><Icon name="plus" size={16}/></summary>
    <div className="detect-panel"><div><h3>Заполнить из данных компьютера</h3><p>Windows-скрипт заполнит доступные сведения о комплектующих. Запустите его, затем загрузите полученный JSON-файл.</p></div><div className="detect-actions"><a href="/scripts/run.bat" download="UpgradeLab-detect.bat" className="secondary-btn">Скачать скрипт</a><button type="button" className="secondary-btn" onClick={()=>fileInput.current?.click()}>Загрузить отчёт</button><button type="button" className="text-btn" onClick={()=>{setError('');setPasteOpen(true)}}>Вставить текст</button></div><input ref={fileInput} type="file" accept=".json,.txt,application/json" hidden onChange={importFile}/></div>
    {importInfo && <p className="import-summary" role="status">{importInfo}</p>}
    </details></div>
    {error && !pasteOpen && <p className="error" role="alert">{error}</p>}
    <form noValidate onSubmit={submit} className="configuration-form upgrade-flow">
      <FlowSteps labels={["Мой компьютер", "Цель", "Покупка"]} step={step} onBack={index=>{setError('');setStep(index)}}/>
      <div className="builder-step" hidden={step!==0}>
      <fieldset><legend>Мой компьютер</legend><div className="form-grid"><HardwareSearch label="Процессор" items={cpus} value={cpuId} onChange={id=>{setCpuId(id);if(id)updateManual({...manual,cpu:''})}} placeholder="Найти процессор"/><HardwareSearch label="Видеокарта" items={gpus} value={gpuId} onChange={id=>{setGpuId(id);if(id)updateManual({...manual,gpu:''})}} placeholder="Найти видеокарту" showVram={false}/></div><AutoDetectButton onDetect={(_, id)=>{setGpuId(id);if(id)updateManual({...manual,gpu:''})}}/>
      </fieldset>
      <details><summary>Остальное железо</summary><p className="field-hint">Укажите известные модели. Недостающие характеристики можно проверить перед покупкой.</p>{[['motherboard','Материнская плата'],['memory','Память'],['psu','Блок питания'],['cooler','Кулер'],['case','Корпус']].map(([category,label])=><div className="result-actions" key={category}><label>{label}<input maxLength={180} placeholder="Введите свою модель" value={installedParts[category]?.name||''} onChange={e=>setInstalledParts(parts=>({...parts,[category]:{name:e.target.value}}))}/></label>{installedParts[category]&&<button type="button" className="text-btn" onClick={()=>setInstalledParts(parts=>({...parts,[category]:null}))}>Сбросить</button>}</div>)}
        <div className="form-grid">
          <label>Объём RAM, ГБ<input type="number" min="2" max="512" value={memory.capacity_gb} onChange={e=>setMemory({...memory,capacity_gb:e.target.value})}/></label>
          <label>Тип RAM<Select value={memory.type} onChange={e=>setMemory({...memory,type:e.target.value})}><option value="">Не знаю</option>{['DDR3','DDR4','DDR5'].map(type=><option key={type}>{type}</option>)}</Select></label>
          <label>Каналы RAM<Select value={memory.channels} onChange={e=>setMemory({...memory,channels:e.target.value})}><option value="">Не знаю</option><option value="1">Один</option><option value="2">Два</option></Select></label>
        </div>
      </details>

      </div><div className="builder-step" hidden={step!==1}>
      <fieldset><legend>Что хотите улучшить</legend><div className="form-grid"><label className="checkbox-label"><input type="checkbox" checked={gaming} onChange={e=>setGaming(e.target.checked)}/>Игры</label>
      <label className="workload-description">{gaming?'Рабочие задачи, если есть':'Задачи и программы'}<textarea rows={gaming?2:3} maxLength={1000} value={taskDescription} onChange={e=>setTaskDescription(e.target.value)} placeholder="Например, Blender, локальные нейросети или Docker"/></label>
      {gaming&&<><GamePicker value={game} onChange={setGame}/><label>Разрешение и графика<Select value={mode} onChange={e=>setMode(e.target.value)}>{MODES.map(m=><option key={m.value} value={m.value}>{m.label}</option>)}</Select></label></>}
      <div className="upgrade-target-row"><label>Бюджет из собственных средств, ₽<input type="number" min="0" max="10000000" placeholder="Без ограничения" value={budget} onChange={e=>setBudget(e.target.value)}/><small>Продажу старых деталей можно учесть после расчёта.</small></label>
      {gaming&&<TargetFps value={targetFps} onChange={setTargetFps}/>}</div></div></fieldset>
      </div><div className="builder-step upgrade-purchase" hidden={step!==2}><h3>Где покупать</h3>
      <div className="purchase-controls"><GeoControls value={{...geo,price_sources:priceSources}} onChange={setGeo} compact/></div>

      </div>
      <div className="flow-footer"><Button type="button" variant="secondary" disabled={loading} onClick={step>0?()=>setStep(step-1):onExit}>{step>0?'Назад':'На главную'}</Button>
      <button type="submit" className="primary-btn upgrade-submit" disabled={loading||(step===2&&lastCalculation===calculationKey)}>{loading?'Подбираем…':step<2?'Продолжить':lastCalculation===calculationKey?'Параметры не изменились':'Подобрать апгрейд'}</button></div>
    </form>
    <Modal open={pasteOpen} onClose={()=>setPasteOpen(false)} title="Импорт конфигурации"><p className="field-hint">Вставьте JSON нового скрипта или текстовый отчёт предыдущей версии.</p><textarea className="report-input" rows="10" value={text} onChange={e=>setText(e.target.value)} placeholder={'{"cpus": [{"name": "AMD FX-6100"}], ...}'}/>{error && <p className="error" role="alert">{error}</p>}<div className="detect-actions"><Button disabled={!text.trim()} onClick={()=>importReport(text)}>Заполнить конфигурацию</Button><Button variant="secondary" onClick={()=>setPasteOpen(false)}>Отмена</Button></div></Modal>
  </div>
}
