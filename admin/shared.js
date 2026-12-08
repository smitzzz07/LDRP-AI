import { useCallback, useEffect, useState } from 'react'

export async function api(path, { token, body, download, stream, ...options } = {}) {
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const form = body instanceof FormData
  if (body && !form) headers['Content-Type'] = 'application/json'
  let response
  try {
    response = await fetch(`/api${path}`, {
      ...options, headers, cache: 'no-store',
      body: body && (form ? body : JSON.stringify(body)),
    })
  } catch {
    throw new Error('The administration API is unreachable. Try again.')
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    const detail = Array.isArray(data.detail) ? data.detail.map((item) => item.msg).join(' ') : data.detail
    const error = new Error(detail || `The request failed (HTTP ${response.status}).`)
    error.status = response.status
    throw error
  }
  if (stream) return response
  if (download) {
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url
    link.download = download
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    return
  }
  return response.json()
}

export function useData(load, dependency = 0, keepPrevious = false) {
  const [version, setVersion] = useState(0)
  const [result, setResult] = useState({})
  const refresh = useCallback(() => setVersion((value) => value + 1), [])
  const loading = result.version !== version || result.load !== load || result.dependency !== dependency
  useEffect(() => {
    let active = true
    load().then((data) => {
      if (active) setResult({ load, version, dependency, data })
    }).catch((error) => {
      if (active) setResult((previous) => ({
        load, version, dependency, error: error.message,
        data: keepPrevious && previous.load === load ? previous.data : null,
      }))
    })
    return () => { active = false }
  }, [load, version, dependency, keepPrevious])
  return {
    data: result.load === load && (keepPrevious || result.dependency === dependency) ? result.data : null,
    error: loading ? '' : result.error,
    loading,
    refresh,
  }
}

export function useKnowledgeUpdates(request) {
  const [state, setState] = useState({ connection: 'Connecting', cursors: {} })
  useEffect(() => {
    const controller = new AbortController()
    let retry
    const wait = () => new Promise((resolve) => {
      retry = window.setTimeout(resolve, 3000)
      if (controller.signal.aborted) window.clearTimeout(retry)
    })
    async function listen() {
      while (!controller.signal.aborted) {
        try {
          const response = await request('/admin/knowledge/updates', { stream: true, signal: controller.signal })
          const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
          let pending = ''
          while (!controller.signal.aborted) {
            const { value, done } = await reader.read()
            if (done) break
            const lines = (pending + value).split('\n')
            pending = lines.pop()
            for (const line of lines) {
              if (!line || controller.signal.aborted) continue
              const cursors = JSON.parse(line)
              setState({ connection: 'Live', cursors: { ...cursors, index: JSON.stringify(cursors.index) } })
            }
          }
        } catch (error) {
          if (controller.signal.aborted) return
          if (error.status === 401 || error.status === 403) {
            setState((current) => ({ ...current, connection: 'Disconnected' }))
            return
          }
          setState((current) => ({ ...current, connection: 'Reconnecting' }))
          await wait()
        }
      }
    }
    listen()
    return () => {
      controller.abort()
      window.clearTimeout(retry)
    }
  }, [request])
  return state
}

export function useAction(refresh) {
  const [state, setState] = useState({})
  async function run(key, operation, message) {
    setState({ busy: key })
    try {
      await operation()
      setState({ message })
      if (message) refresh?.()
    } catch (error) {
      setState({ error: error.message })
    }
  }
  return { ...state, run }
}

export const localTime = (value) => {
  if (!value) return '—'
  const date = typeof value === 'number' ? new Date(value * 1000)
    : new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString()
}
