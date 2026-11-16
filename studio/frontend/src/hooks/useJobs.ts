import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type Job, type UpscaleEntry, type UpscaleResolution } from '../api'

/** A job plus the client timestamp of the last update (for smooth elapsed timers). */
export type ClientJob = Job & { _rx: number }

function sortJobs(list: ClientJob[]): ClientJob[] {
  return list.sort((a, b) => (b.created_at > a.created_at ? 1 : b.created_at < a.created_at ? -1 : 0))
}

/** Cinematic studio takes and their masters live in the Studio tab, never in the gallery. */
const isStudioJob = (job: Job) => job.scope === 'studio'

function toUpscaleEntry(up: Job): UpscaleEntry | null {
  const res = up.resolution
  if (res !== '1080p' && res !== '2k') return null
  return {
    resolution: res as UpscaleResolution,
    job_id: up.id,
    status: up.status,
    progress: up.progress,
    video_url: up.video_url,
  }
}

function mergeUpscale(parent: ClientJob, up: Job): ClientJob {
  const entry = toUpscaleEntry(up)
  if (!entry) return parent
  const list = parent.upscales ?? []
  const idx = list.findIndex((u) => u.job_id === entry.job_id)
  let next: UpscaleEntry[]
  if (idx >= 0) {
    next = list.map((u, i) => (i === idx ? { ...u, ...entry } : u))
  } else {
    // A new upscale at the same resolution supersedes an older (failed/cancelled) one.
    next = [...list.filter((u) => u.resolution !== entry.resolution), entry]
  }
  return { ...parent, upscales: next, _rx: Date.now() }
}

export function useJobs() {
  const [jobs, setJobs] = useState<ClientJob[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [connected, setConnected] = useState(false)
  const orphanUpscales = useRef(new Map<string, Job>())

  const ingest = useCallback((incoming: Job) => {
    if (isStudioJob(incoming)) return
    const now = Date.now()
    setJobs((prev) => {
      if (incoming.kind === 'upscale' || incoming.parent_id) {
        const parentId = incoming.parent_id
        if (!parentId) return prev
        const pIdx = prev.findIndex((j) => j.id === parentId)
        if (pIdx < 0) {
          orphanUpscales.current.set(incoming.id, incoming)
          return prev
        }
        const copy = prev.slice()
        copy[pIdx] = mergeUpscale(prev[pIdx], incoming)
        return copy
      }
      const idx = prev.findIndex((j) => j.id === incoming.id)
      let entry: ClientJob = { ...incoming, upscales: incoming.upscales ?? [], _rx: now }
      for (const [oid, orphan] of orphanUpscales.current) {
        if (orphan.parent_id === incoming.id) {
          entry = mergeUpscale(entry, orphan)
          orphanUpscales.current.delete(oid)
        }
      }
      if (idx >= 0) {
        const copy = prev.slice()
        copy[idx] = entry
        return copy
      }
      return sortJobs([entry, ...prev])
    })
  }, [])

  const refresh = useCallback(async () => {
    const startedAt = Date.now()
    try {
      const list = (await api.listJobs()).filter((j) => !isStudioJob(j))
      setJobs((prev) => {
        const byId = new Map(prev.map((j) => [j.id, j]))
        const merged: ClientJob[] = list.map((j) => {
          const existing = byId.get(j.id)
          // Keep live updates that arrived while the list request was in flight.
          if (existing && existing._rx > startedAt) return existing
          return { ...j, upscales: j.upscales ?? [], _rx: Date.now() }
        })
        const listed = new Set(list.map((j) => j.id))
        for (const j of prev) if (!listed.has(j.id) && j._rx > startedAt) merged.push(j)
        return sortJobs(merged)
      })
      setLoadError(null)
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : 'Failed to load jobs')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
    let first = true
    const unsubscribe = api.subscribe(
      (msg) => {
        if (msg.type === 'job') ingest(msg.job)
      },
      (isConnected) => {
        setConnected(isConnected)
        // Resync after a reconnect: we may have missed updates while disconnected.
        if (isConnected && !first) void refresh()
        if (isConnected) first = false
      },
    )
    return unsubscribe
  }, [ingest, refresh])

  const removeLocal = useCallback((id: string) => {
    setJobs((prev) => prev.filter((j) => j.id !== id))
  }, [])

  return { jobs, loading, loadError, connected, ingest, removeLocal, refresh }
}
