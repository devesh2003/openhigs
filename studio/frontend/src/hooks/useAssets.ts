import { useCallback, useRef, useState } from 'react'
import { api, type Asset, type Upload } from '../api'
import { nameFromFilename } from '../lib/utils'

export type AssetsStatus = 'idle' | 'loading' | 'ready' | 'error'

const byNewest = (a: Asset, b: Asset) => (b.created_at ?? '').localeCompare(a.created_at ?? '')

const normalize = (u: Upload): Asset => ({ ...u, name: u.name || nameFromFilename(u.filename) || u.kind, is_asset: true })

/** The persistent asset library, loaded lazily and kept in sync with local actions. */
export function useAssets() {
  const [assets, setAssets] = useState<Asset[]>([])
  const [status, setStatus] = useState<AssetsStatus>('idle')
  const [error, setError] = useState<string | null>(null)
  const inflight = useRef<Promise<Asset[]> | null>(null)

  const refresh = useCallback(async (): Promise<Asset[]> => {
    if (inflight.current) return inflight.current
    setStatus((s) => (s === 'ready' ? s : 'loading'))
    const p = api
      .listAssets()
      .then((raw) => {
        const list = raw.map(normalize)
        setAssets(list)
        setStatus('ready')
        setError(null)
        return list
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : 'Could not load assets')
        setStatus((s) => (s === 'ready' ? s : 'error'))
        return [] as Asset[]
      })
      .finally(() => {
        inflight.current = null
      })
    inflight.current = p
    return p
  }, [])

  /** Inserts or updates an asset (uploads explicitly marked `is_asset: false` are ignored). */
  const upsert = useCallback((u: Upload) => {
    if (u.is_asset === false) return
    const asset = normalize(u)
    setAssets((list) => (list.some((a) => a.id === asset.id) ? list.map((a) => (a.id === asset.id ? asset : a)) : [asset, ...list].sort(byNewest)))
  }, [])

  const removeLocal = useCallback((id: string) => setAssets((list) => list.filter((a) => a.id !== id)), [])

  return { assets, status, error, refresh, upsert, removeLocal }
}

export type AssetsApi = ReturnType<typeof useAssets>
