import { request, ApiError } from './client.js'

const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
const retryable = error => !(error instanceof ApiError) || [429, 502, 503, 504].includes(error.status)
const browserStorage = () => { try { return globalThis.sessionStorage } catch { return null } }

export async function runSearch(kind, payload, { onProgress, onJob, signal, send = request, sleep = pause,
  storage = browserStorage(), timeoutMs = 240000, withSelection = false } = {}) {
  const key = `upgradelab:search:${kind}`
  const signature = JSON.stringify(payload)
  let saved
  try { saved = JSON.parse(storage?.getItem(key) || 'null') } catch { /* storage can be disabled */ }
  if (saved?.signature !== signature) saved = null
  const state = saved || { signature, requestId: globalThis.crypto.randomUUID().replaceAll('-', '_') }
  const persist = () => { try { storage?.setItem(key, JSON.stringify(state)) } catch { /* optional */ } }
  const clear = () => { try { storage?.removeItem(key) } catch { /* optional */ } }
  persist()
  const deadline = Date.now() + timeoutMs
  let failures = 0
  let earlyPoll = false
  while (Date.now() < deadline) {
    signal?.throwIfAborted()
    let job
    const submitting = !state.id
    try {
      job = state.id
        ? await send(`/api/search-jobs/${state.id}`, { timeoutMs: 12000, signal })
        : await send('/api/search-jobs', { method: 'POST', timeoutMs: 12000, signal,
          body: { kind, payload, client_request_id: state.requestId } })
      failures = 0
    } catch (error) {
      signal?.throwIfAborted()
      if (state.id && error instanceof ApiError && error.status === 404) {
        clear()
        throw new Error('Сервер больше не хранит этот поиск. Запустите подбор снова.')
      }
      if (!retryable(error)) {
        clear()
        if (error.status === 404) throw new Error('На backend ещё нет нового поиска. Загрузите обновлённый backend и пересоберите приложение Amvera.')
        throw error
      }
      failures += 1
      onProgress?.('Восстанавливаем связь с backend. Повторный поиск не создаётся.')
      if (failures >= 8) throw new Error('Backend Amvera недоступен. Поиск сохранён в этой вкладке; после запуска сервера нажмите повторить.')
      await sleep(2000)
      continue
    }
    state.id = job.id
    persist()
    signal?.throwIfAborted()
    onJob?.(job)
    onProgress?.(job.progress || 'Поиск выполняется на сервере')
    if (job.status === 'completed') {
      clear()
      if (!withSelection) return job.result
      const result = {...job.result, selection: {job_id: job.id}}
      if (kind === 'assemble' && result.alternatives) {
        result.alternatives = result.alternatives.map((alternative, index) => ({
          ...alternative, selection: {job_id: job.id, alternative: index},
        }))
      }
      return result
    }
    if (job.status === 'failed' || job.status === 'cancelled') {
      clear()
      const error = new Error(job.error || (job.status === 'cancelled' ? 'Поиск отменён.' : 'Поиск не завершился. Повторите подбор.'))
      if (job.status === 'cancelled') error.name = 'SearchCancelled'
      throw error
    }
    const checkEarly = kind === 'assemble' && submitting
    const interval = checkEarly ? 1000 : job.status === 'queued' && !earlyPoll ? 5000 : 4000
    earlyPoll = checkEarly
    await sleep(interval)
  }
  throw new Error('Поиск ещё выполняется на сервере. Нажмите повторить, чтобы получить его результат без создания нового поиска.')
}

export const cancelSearch = jobId => request(`/api/search-jobs/${jobId}`, {
  method:'DELETE', timeoutMs:12000,
})
