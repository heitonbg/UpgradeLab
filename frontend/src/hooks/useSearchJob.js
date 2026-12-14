import { useEffect, useRef, useState } from 'react'
import { cancelSearch } from '../api/searchJobs'

export function useSearchJob() {
  const operation = useRef(null)
  const [job, setJob] = useState(null)
  const [progress, setProgress] = useState('')
  const [cancelError, setCancelError] = useState('')
  useEffect(() => () => operation.current?.abort(), [])

  async function run(search) {
    if (operation.current) throw new Error('Поиск уже выполняется.')
    const controller = new AbortController()
    operation.current = controller
    setCancelError('')
    setProgress('')
    try {
      return await search({signal:controller.signal,onJob:setJob,onProgress:setProgress})
    } finally {
      operation.current = null
      if (!controller.signal.aborted) setJob(null)
    }
  }

  async function cancel() {
    if (!job) return
    const active = operation.current
    try {
      const state = await cancelSearch(job.id)
      if (operation.current === active) {
        setJob(state)
        setProgress(state.progress)
      }
    } catch (error) {
      if (operation.current === active) setCancelError(error.message)
    }
  }

  return {run,cancel,progress,cancelError,canCancel:['queued','running'].includes(job?.status)}
}
