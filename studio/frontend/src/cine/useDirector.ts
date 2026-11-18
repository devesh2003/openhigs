import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { useToast } from '../components/Toast'
import { ACTIVE_STATUSES, directorApi, type DirectorRun, type RunEvent, type StartOptions } from './director'

const MAX_EVENTS = 600

/** The project's latest Director run, its live event stream and the actions on it. */
export function useDirector(projectId: string | null) {
  const notify = useToast()
  const [run, setRun] = useState<DirectorRun | null>(null)
  const [events, setEvents] = useState<RunEvent[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const runRef = useRef<DirectorRun | null>(null)
  runRef.current = run

  const load = useCallback(async (rid: string) => {
    const r = await directorApi.get(rid)
    setRun(r.run)
    setEvents(r.events.slice(-MAX_EVENTS))
  }, [])

  useEffect(() => {
    setRun(null)
    setEvents([])
    if (!projectId) return
    let cancelled = false
    setLoading(true)
    directorApi
      .runs(projectId)
      .then((runs) => (runs[0] && !cancelled ? load(runs[0].id) : undefined))
      .catch(() => undefined)
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
    }
  }, [projectId, load])

  useEffect(() => {
    if (!projectId) return
    return api.subscribe(
      (msg) => {
        if (msg.type !== 'agent' || msg.project_id !== projectId) return
        const ev = msg.event as unknown as RunEvent
        const cur = runRef.current
        if (!cur || cur.id !== msg.run_id) {
          void load(msg.run_id)
          return
        }
        setEvents((prev) => [...prev, ev].slice(-MAX_EVENTS))
        if (ev.kind === 'result' || ev.kind === 'question' || ev.kind === 'review' || ev.kind === 'turn') {
          void directorApi.get(msg.run_id, 1e9).then((r) => setRun(r.run)).catch(() => undefined)
        }
      },
      () => undefined,
    )
  }, [projectId, load])

  const act = useCallback(
    async (key: string, fn: () => Promise<DirectorRun>) => {
      setBusy(key)
      try {
        const r = await fn()
        setRun(r)
        return r
      } catch (e) {
        notify(e instanceof Error ? e.message : String(e), 'error')
        return null
      } finally {
        setBusy(null)
      }
    },
    [notify],
  )

  const start = useCallback(
    async (opts: StartOptions) => {
      if (!projectId) return null
      setEvents([])
      const r = await act('start', () => directorApi.start(projectId, opts))
      if (r) void load(r.id)
      return r
    },
    [projectId, act, load],
  )

  const rid = run?.id
  return {
    run,
    events,
    loading,
    busy,
    active: !!run && ACTIVE_STATUSES.includes(run.status),
    start,
    answer: (answer: string, approve?: boolean) => (rid ? act('answer', () => directorApi.answer(rid, answer, approve)) : null),
    message: (text: string) => (rid ? act('message', () => directorApi.message(rid, text)) : null),
    stop: () => (rid ? act('stop', () => directorApi.stop(rid)) : null),
    setBudgets: (b: Partial<DirectorRun['budgets']>) => (rid ? act('budgets', () => directorApi.budgets(rid, b)) : null),
    newRun: () => {
      setRun(null)
      setEvents([])
    },
  }
}

export type DirectorState = ReturnType<typeof useDirector>
