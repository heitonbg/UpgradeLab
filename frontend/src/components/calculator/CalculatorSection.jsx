import { useRequirementsRefresh } from '../../hooks/useSteamRequirements'
import { useState } from 'react'
import { calculateUpgrade } from '../../api/calculate'
import { runSearch } from '../../api/searchJobs'
import { useSearchJob } from '../../hooks/useSearchJob'
import { Spinner } from '../ui/Spinner'
import { CalculatorForm } from './CalculatorForm'
import { CalculatorResult } from './CalculatorResult'
import { AdditionalUpgrades } from './AdditionalUpgrades'
import { LoadingPanel } from '../ui/LoadingPanel'
import { UpgradeChoices } from './UpgradeChoices'
import { offerLink } from '../../lib/shoppingList'

export function CalculatorSection({ cpus, gpus, rams, hardwareLoading, onFindOnMarketplace, onSaveBuild, onExit, active = true }) {
  const [result, setResult] = useState(null)
  const [workResult,setWorkResult]=useState(null)
  const [loading, setLoading] = useState(false)
  const search = useSearchJob()
  const [error, setError] = useState(null)
  const [choicesOpen, setChoicesOpen] = useState(false)
  const [resaleMode, setResaleMode] = useState('component')
  const [revealUpgradeParts, setRevealUpgradeParts] = useState(false)
  useRequirementsRefresh(result?.game, result?.fps_result?.current?.requirements_enrichment?.version, loading, async()=>{
    if (!result?.config) return
    const config=result.config
    const data=await calculateUpgrade({...config,refresh_avito_prices:false})
    setResult(previous=>previous?.config===config?{...previous,...data}:previous)
  })

  const editResale = (platform = false) => {
    setChoicesOpen(false)
    setResaleMode(platform ? 'platform' : 'component')
    setTimeout(() => {
      const input = document.getElementById(platform === true ? 'platform-sale-input' : 'resale-price-input')
      input?.focus()
    }, 50)
  }

  const handleCalculate = async ({ geo, cpuId, gpuId, currentPsuOfferId, currentCoolerOfferId, currentMemoryOfferId, currentMotherboardOfferId, currentCaseOfferId, ramId, ramManual, game, mode, budget, aiMode, sellMode, targetFps, priceSources, manualCpu, manualGpu, expectedSalePrice, installedModels, gaming = true, workPurpose, taskDescription }) => {
    setLoading(true)
    setRevealUpgradeParts(false)
    setWorkResult(null)
    setError(null)
    try {
      // Если ручной ввод — ищем похожие в списке
      let finalCpuId = cpuId
      let finalGpuId = gpuId
      
      if (manualCpu) {
        const found = cpus.find(c => 
          c.name.toLowerCase().includes(manualCpu.toLowerCase()) ||
          manualCpu.toLowerCase().includes(c.name.toLowerCase())
        )
        if (found) finalCpuId = found.id
      }
      
      if (manualGpu) {
        const found = gpus.find(g => 
          g.name.toLowerCase().includes(manualGpu.toLowerCase()) ||
          manualGpu.toLowerCase().includes(g.name.toLowerCase())
        )
        if (found) finalGpuId = found.id
      }
      
      if (!finalCpuId && !manualCpu) {
        setError('Укажите процессор')
        setLoading(false)
        return
      }
      if (!finalGpuId && !manualGpu) {
        setError('Укажите видеокарту')
        setLoading(false)
        return
      }
      if (!finalCpuId || !finalGpuId) {
        setError('Модель не найдена в каталоге. Выберите комплектующие из списка.')
        return
      }

      const payload = {
        ...geo,
        catalog_only: true,
        cpu_id: finalCpuId,
        gpu_id: finalGpuId,
        ram_id: ramId,
        ram_manual: ramManual,
        current_psu_offer_id: currentPsuOfferId,
        current_cooler_offer_id: currentCoolerOfferId,
        current_memory_offer_id: currentMemoryOfferId,
        current_motherboard_offer_id: currentMotherboardOfferId,
        current_case_offer_id: currentCaseOfferId,
        installed_models:installedModels,
        game,
        mode,
        budget,
        ai_mode: aiMode,
        sell_mode: sellMode,
        target_fps: targetFps,
        price_sources: priceSources,
        refresh_avito_prices: false,
        expected_sale_price: expectedSalePrice ?? null,
      }
      if (workPurpose) {
        try {
          setWorkResult(await search.run(options=>runSearch('calculate_work',
            {...payload,purpose:workPurpose,task_description:taskDescription},{...options,withSelection:true})))
        } catch (error) {
          if (!gaming || ['AbortError','SearchCancelled'].includes(error.name)) throw error
          setWorkResult({error:error.message})
        }
      }
      if (!gaming) {
        setChoicesOpen(false)
        setResult(null)
        return true
      }
      const data = await search.run(options=>calculateUpgrade(payload,options))
      const cpu = cpus.find((c) => c.id === finalCpuId)
      const gpu = gpus.find((g) => g.id === finalGpuId)
      const ram = rams.find((r) => r.id === Number(ramId))
      
      setResult({
        ...data,
        config: payload,
        budget,
        cpuName: cpu?.name ?? manualCpu ?? 'CPU',
        gpuName: gpu?.name ?? manualGpu ?? 'GPU',
        cpuSocket: cpu?.socket,
        ramType: ram?.ram_type ?? ramManual?.type,
        ramCapacity: ram?.ram_capacity_gb ?? ramManual?.capacity_gb,
        game,
        graphicsMode: mode,
      })
      setChoicesOpen((data.alternatives?.length || 0) > 1 && data.current_fps < targetFps)
      return true
    } catch (e) {
      setError(e.message ?? 'Не удалось рассчитать')
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  const selectChoice = async choice => {
    setChoicesOpen(false)
    setLoading(true)
    setError(null)
    try {
      const config = { ...result.config, refresh_avito_prices: false,
        selected_upgrade_id: choice.kind === 'platform' ? null : choice.id,
        selected_platform: choice.kind === 'platform' ? choice.platform_selection : null }
      const data = await search.run(options=>calculateUpgrade(config,options))
      setResult(previous => ({ ...previous, ...data, config,
        price_search_status: previous.price_search_status,
        price_search_summary: previous.price_search_summary }))
      setRevealUpgradeParts(true)
    } catch (e) { setError(e.message ?? 'Вариант больше недоступен. Повторите расчёт.') }
    finally { setLoading(false) }
  }

  const includeResalePrice = async (price, platform = false) => {
    if (!result) return
    setChoicesOpen(false)
    setLoading(true)
    setError(null)
    try {
      const config={...result.config, sell_mode:platform?'budget_only':'budget_plus_sell', expected_sale_price:platform?null:price,
        refresh_avito_prices:false, selected_upgrade_id:null, selected_platform:null}
      config.expected_platform_sale_price=platform?price:null
      const data=await search.run(options=>calculateUpgrade(config,options))
      setResult(previous=>({...previous,...data,config,
        price_search_status:previous.price_search_status,
        price_search_summary:previous.price_search_summary}))
      setChoicesOpen(Boolean(data.alternatives?.length))
    } catch(e) { setError(e.message ?? 'Не удалось пересчитать бюджет продажи.') }
    finally { setLoading(false) }
  }

  return (
    <section className="space-y-6">
      {hardwareLoading ? (
        <Spinner label="Загружаю комплектующие..." />
      ) : (
        <CalculatorForm
          cpus={cpus}
          gpus={gpus}
          rams={rams}
          loading={loading}
          onSubmit={handleCalculate}
          onExit={onExit}
          active={active}
        />
      )}

      {error && (
        <div className="text-sm text-red-400 border border-red-400/30 rounded-md px-3 py-2">
          {error}
        </div>
      )}

      {loading && <LoadingPanel title="Рассчитываем апгрейд" description={search.progress}
        onCancel={search.canCancel?search.cancel:null} cancelError={search.cancelError}/>}
      {workResult && !loading && <section className="panel builder-step">
        <h2>Апгрейд для работы</h2>
        {workResult.error ? <p role="alert">{workResult.error}</p> : <>
          {workResult.detected_workloads?.length > 0 && <p className="field-hint">Учтённые задачи · {workResult.detected_workloads.join(', ')}</p>}
          {workResult.options.length ? <div className="upgrade-choice-grid">{workResult.options.map((item,index)=><article className="upgrade-choice-card" key={`${item.type}-${item.offer_id||item.name}`}>
            <p className="eyebrow">{item.type==='bundle'?'Комплект модернизации':item.type==='memory'?'Память':item.type==='CPU'?'Процессор':'Видеокарта'}</p>
            <h3>{item.name}</h3><div className="upgrade-choice-price"><strong>{item.price.toLocaleString('ru-RU')} ₽</strong></div>
            <p>{item.benefit || `Аппаратный балл выше примерно на ${item.gain_percent}%. Скорость конкретных программ не измерялась.`}</p>
            {item.parts?.length>1&&<ul>{item.parts.map(part=><li key={part.type}>{part.name} · {part.price.toLocaleString('ru-RU')} ₽</li>)}</ul>}
            {offerLink(item.price_url)&&<a href={offerLink(item.price_url)} target="_blank" rel="noopener noreferrer">Открыть предложение ↗</a>}
            <div className="result-actions"><button type="button" className="secondary-btn" onClick={()=>onSaveBuild({selection:{...workResult.selection,alternative:index}})}>Сохранить вариант</button></div>
          </article>)}</div> : <p>В выбранных источниках нет подходящего предложения в этом бюджете.</p>}
          {workResult.options.length>0 && <p className="field-hint">Перед покупкой проверьте совместимость, наличие и цену выбранных деталей.</p>}
          {workResult.memory_hint && <p>{workResult.memory_hint}</p>}
        </>}
      </section>}
      {result && !loading && (
        <div className="space-y-6 result-reveal">

          
          {/* Результат с ценой и апгрейдом */}
      <CalculatorResult
            result={result}
            onFind={onFindOnMarketplace}
            onSave={() => onSaveBuild(result)}
            onCompare={result.alternatives?.length ? () => setChoicesOpen(true) : null}
            onResolveResale={editResale}
            onSetResalePrice={includeResalePrice}
            saleMode={resaleMode}
            onSaleModeChange={setResaleMode}
            revealParts={revealUpgradeParts}
            onPartsRevealed={() => setRevealUpgradeParts(false)}
          />
          <UpgradeChoices open={choicesOpen} choices={result.alternatives || []} targetFps={result.target_fps} currentFps={result.current_fps} onSelect={selectChoice} onClose={() => setChoicesOpen(false)} resaleNotice={result.resale_notice} onResolveResale={editResale}/>
          
          {/* Дополнительные улучшения */}
          <AdditionalUpgrades
            result={result}
            cpuName={result.cpuName}
            gpuName={result.gpuName}
            cpuSocket={result.cpuSocket}
            ramType={result.ramType}
            ramCapacity={result.ramCapacity}
          />
        </div>
      )}
    </section>
  )
}
