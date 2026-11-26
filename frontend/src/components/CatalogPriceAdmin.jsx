import { useEffect, useState } from 'react'
import { request } from '../api/client'

const sources = [
  ['regard', 'Регард'], ['e2e4', 'e2e4'], ['compday', 'CompDay'], ['xcom', 'X-Com'], ['kns', 'KNS'],
]

const formatSize = bytes => `${(bytes / 1024 / 1024).toFixed(1)} МБ`

export function CatalogPriceAdmin() {
  const [status, setStatus] = useState(null)
  const [source, setSource] = useState('regard')
  const [file, setFile] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [jobId, setJobId] = useState(() => sessionStorage.getItem('upgradelab:catalog-import'))
  const busy = uploading || Boolean(jobId)
  const [message, setMessage] = useState('')
  const selected = status?.sources?.find(item => item.source === source)
  const ready = Boolean(selected?.schema_ready && selected?.rights_ready)
  const uploadFormats = selected?.upload_formats || (source === 'regard' ? ['xlsx'] : ['csv', 'xlsx'])
  const accept = uploadFormats.map(ext => `.${ext}`).join(',')

  async function refresh() {
    const result = await request('/api/admin/catalog-import/status')
    setStatus(result)
  }

  useEffect(() => { refresh().catch(error => setMessage(error.message)) }, [])

  useEffect(() => {
    if (!jobId) return
    const controller = new AbortController()
    let timer

    function finish(message) {
      sessionStorage.removeItem('upgradelab:catalog-import')
      setMessage(message)
      setJobId(null)
      refresh().catch(() => {})
    }

    async function poll() {
      try {
        const job = await request(`/api/admin/catalog-import/jobs/${jobId}`, {
          signal: controller.signal, timeoutMs: 10000,
        })
        if (controller.signal.aborted) return
        if (job.status === 'processing') {
          setMessage('Файл получен. Сервер обрабатывает прайс…')
          timer = setTimeout(poll, 3000)
        } else if (job.status === 'failed') {
          finish(job.message)
        } else {
          finish(job.status === 'unchanged'
            ? `Прайс уже импортирован: ${job.published} предложений.`
            : `Импорт завершён: опубликовано ${job.published} предложений.`)
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if ([401, 403, 404].includes(error.status)) {
          finish(error.message)
          return
        }
        setMessage('Сервер пока не ответил. Проверим состояние импорта повторно…')
        timer = setTimeout(poll, 6000)
      }
    }

    poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [jobId])

  async function upload(event) {
    event.preventDefault()
    if (!file || busy) return
    const form = event.currentTarget
    setUploading(true)
    setMessage('Отправляем файл на сервер…')
    try {
      const extension = file.name.toLowerCase().split('.').pop()
      const type = extension === 'xlsx'
        ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        : extension === 'xls' ? 'application/vnd.ms-excel'
          : extension === 'zip' ? 'application/zip' : 'text/csv'
      const result = await request(`/api/admin/catalog-import/${source}?deferred=true`, {
        method: 'PUT', rawBody: file, headers: { 'Content-Type': type, 'X-Upload-Filename': file.name }, timeoutMs: 180000,
      })
      if (result.job_id) {
        sessionStorage.setItem('upgradelab:catalog-import', result.job_id)
        setJobId(result.job_id)
        setMessage('Файл получен. Сервер обрабатывает прайс…')
      } else {
        setMessage(`Импорт завершён: опубликовано ${result.published} предложений.`)
        refresh().catch(() => {})
      }
      setFile(null)
      form.reset()
    } catch (error) {
      setMessage(error.message || 'Не удалось импортировать прайс.')
      await refresh().catch(() => {})
    } finally { setUploading(false) }
  }

  return <section className="catalog-price-admin">
    <header className="page-heading">
      <p className="eyebrow">Управление каталогом</p>
      <h1>Загрузка прайсов</h1>
      <p>Загрузите прайс выбранного магазина. Сервер проверит формат и обновит каталог без перезапуска.</p>
    </header>
    <form className="panel catalog-price-upload" onSubmit={upload}>
      <label>Магазин<select value={source} disabled={busy} onChange={event => {
        setSource(event.target.value); setFile(null); setMessage('')
      }}>
        {sources.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>

      {selected && <div className="catalog-import-state" aria-live="polite">
        <span>Схема: {selected.schema_ready ? 'готова' : 'не загружена'}</span>
        <span>Права: {selected.rights_ready ? 'загружены' : 'не загружены'}</span>
        <span>Файл: {selected.price_ready ? `${selected.price_filename || 'Прайс'} · ${formatSize(selected.price_bytes)}` : 'ещё не загружен'}</span>
        <span>Импорт: {selected.last_import ? `${selected.last_import.published} предложений` : 'записи пока нет'}</span>
      </div>}

      {!ready && <div className="field-hint catalog-import-requirements">
        <strong>Загрузка пока закрыта:</strong> сначала разместите в постоянном хранилище backend-файлы
        <code>schema.json</code> и <code>rights.json</code> для выбранного магазина. Права на обработку файла
        и на его публичный показ подтверждаются отдельно; загрузка сама их не предоставляет.
      </div>}

      <label className="catalog-price-file">Файл прайса
        <input key={source} type="file" accept={accept}
          disabled={busy || !ready}
          onChange={event => setFile(event.target.files?.[0] || null)} />
      </label>
      <p className="field-hint">
        Принимаются: {uploadFormats.map(ext => ext.toUpperCase()).join(' или ')}. ZIP должен содержать один исходный прайс.
        Максимальный размер загрузки — {uploadFormats.includes('zip') ? 32 : 8}&nbsp;МБ.
      </p>
      {source === 'e2e4' && <p className="field-hint">
        Можно загрузить полученный региональный ZIP или XLSX. Код из колонки A используется для ссылки вида
        <code>e2e4online.ru/catalog/item/ID/</code>. «Приход/заказ» не считается наличием на складе.
      </p>}
      {source === 'kns' && <p className="field-hint">
        Можно загрузить исходный ZIP с XLS или сам XLS. В каталог попадают только строки с валютой RUB/RUR;
        USD и строки без валюты пропускаются без пересчёта. Ссылка ведёт на поиск товара в KNS, не на подтверждённую карточку.
      </p>}

      {message && <p role="status" className="field-hint">{message}</p>}
      <button className="primary-btn" disabled={busy || !file || !ready}>
        {busy ? 'Импортируем…' : 'Проверить и обновить каталог'}
      </button>
    </form>

    <section className="panel catalog-import-history"><h2>Последние импорты</h2>
      <button type="button" className="secondary-btn" onClick={()=>refresh().catch(error=>setMessage(error.message))}>Проверить статус</button>
      {status?.recent_imports?.length ? <ul>{status.recent_imports.map((item, index) => <li key={`${item.source}-${item.started_at}-${index}`}>
        <strong>{sources.find(([id]) => id === item.source)?.[1] || item.source}</strong><span>{item.status}</span>
        <time>{item.finished_at || item.started_at ? new Date(item.finished_at || item.started_at).toLocaleString('ru-RU') : 'Время неизвестно'}</time>
      </li>)}</ul> : <p className="field-hint">Импортов пока нет.</p>}
    </section>
  </section>
}
