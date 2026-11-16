import { useEffect, useState } from 'react'
import { api, DEFAULT_CONFIG, type Config, type Health } from '../api'

/** Loads /api/config, falling back to contract defaults and retrying until it succeeds. */
export function useConfig() {
  const [config, setConfig] = useState<Config>(DEFAULT_CONFIG)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const load = async () => {
      try {
        const c = await api.getConfig()
        if (cancelled) return
        setConfig({ ...DEFAULT_CONFIG, ...c, limits: { ...DEFAULT_CONFIG.limits, ...c.limits } })
        setLoaded(true)
      } catch {
        if (!cancelled) timer = setTimeout(load, 10000)
      }
    }
    void load()
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [])

  return { config, loaded }
}

export type HealthState = { status: 'loading' } | { status: 'offline' } | { status: 'ok'; health: Health }

/** Polls /api/health every 10 s. */
export function useHealth(intervalMs = 10000): HealthState {
  const [state, setState] = useState<HealthState>({ status: 'loading' })

  useEffect(() => {
    let cancelled = false
    const poll = async () => {
      try {
        const health = await api.getHealth()
        if (!cancelled) setState({ status: 'ok', health })
      } catch {
        if (!cancelled) setState({ status: 'offline' })
      }
    }
    void poll()
    const id = setInterval(poll, intervalMs)
    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [intervalMs])

  return state
}

/** Re-renders every `ms` while `active` is true. Returns Date.now(). */
export function useNow(active: boolean, ms = 1000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const id = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(id)
  }, [active, ms])
  return now
}
