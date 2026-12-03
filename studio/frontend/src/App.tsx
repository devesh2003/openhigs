import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, inpaintApi, isDemoOnly, isMock, lookupUpload, type Asset, type Job, type Resolution, type Upload, type UpscaleResolution } from './api'
import type { PickAssets } from './cine/LibraryPanel'
import { StudioView } from './cine/StudioView'
import { AssetLibrary, type LibraryRequest } from './components/AssetLibrary'
import { Clipper, type ClipTarget } from './components/Clipper'
import { Composer } from './components/Composer'
import { Gallery } from './components/Gallery'
import { InpaintView } from './components/InpaintView'
import { JobModal } from './components/JobModal'
import { useToast } from './components/Toast'
import { TopBar, type AppView } from './components/TopBar'
import { useAssets } from './hooks/useAssets'
import { useConfig, useHealth } from './hooks/useBackend'
import { remainingSlots, toRequest, useComposer, type KeyframeSlot, type RefItem } from './hooks/useComposer'
import { useJobs, type ClientJob } from './hooks/useJobs'
import { cn, formatSeconds, resLabel } from './lib/utils'

const errMsg = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback)

let clipCounter = 0

const viewFromHash = (): AppView =>
  isDemoOnly ? (window.location.hash === '#generate' ? 'generate' : 'studio') : window.location.hash === '#studio' ? 'studio' : window.location.hash === '#inpaint' ? 'inpaint' : 'generate'

/** Active workspace, mirrored in the URL hash (`#studio`, `#inpaint`). */
function useView() {
  const [view, setViewState] = useState<AppView>(viewFromHash)
  useEffect(() => {
    const sync = () => setViewState(viewFromHash())
    window.addEventListener('hashchange', sync)
    window.addEventListener('popstate', sync)
    return () => {
      window.removeEventListener('hashchange', sync)
      window.removeEventListener('popstate', sync)
    }
  }, [])
  const setView = useCallback((v: AppView) => {
    if ((isDemoOnly && v === 'inpaint') || v === viewFromHash()) return
    const { pathname, search } = window.location
    window.history.pushState(null, '', v === 'generate' && !isDemoOnly ? `${pathname}${search}` : `${pathname}${search}#${v}`)
    setViewState(v)
  }, [])
  return [view, setView] as const
}

export default function App() {
  const notify = useToast()
  const [view, setView] = useView()
  const [studioMounted, setStudioMounted] = useState(view === 'studio')
  const [inpaintMounted, setInpaintMounted] = useState(view === 'inpaint')
  const [inpaintReuse, setInpaintReuse] = useState<{ job: Job; nonce: number } | null>(null)
  useEffect(() => {
    if (view === 'studio') setStudioMounted(true)
    if (view === 'inpaint') setInpaintMounted(true)
  }, [view])
  const { config } = useConfig()
  const health = useHealth(10000)
  const { jobs, loading, loadError, connected, ingest, removeLocal } = useJobs()
  const assets = useAssets()
  const [library, setLibrary] = useState<LibraryRequest | null>(null)
  const [clipQueue, setClipQueue] = useState<ClipTarget[]>([])

  const enqueueClip = useCallback((t: Omit<ClipTarget, 'id'>) => {
    setClipQueue((q) => (t.refKey && q.some((x) => x.refKey === t.refKey) ? q : [...q, { ...t, id: `c${clipCounter++}` }]))
  }, [])

  const composer = useComposer(config, notify, {
    onLongMedia: (refKey, upload) => enqueueClip({ source: upload, refKey, mode: 'attach', auto: true }),
    onAssetCreated: assets.upsert,
  })
  const [submitting, setSubmitting] = useState(false)
  const [versions, setVersions] = useState<Record<string, Resolution>>({})
  const [openId, setOpenId] = useState<string | null>(null)
  const asideRef = useRef<HTMLElement>(null)

  const composerState = composer.state
  const stateRef = useRef(composerState)
  stateRef.current = composerState
  const configRef = useRef(config)
  configRef.current = config

  const handleGenerate = useCallback(async () => {
    const req = toRequest(stateRef.current, configRef.current)
    if (!req.prompt.trim()) return
    const failedRefs = stateRef.current.references.filter((r) => r.status === 'error').length
    if (failedRefs) notify(`${failedRefs} reference${failedRefs > 1 ? 's' : ''} failed to upload and will be skipped.`)
    setSubmitting(true)
    try {
      const created = await api.generate(req)
      created.forEach(ingest)
      notify(created.length > 1 ? `Queued ${created.length} takes` : 'Generation queued', 'success')
    } catch (e) {
      notify(errMsg(e, 'Could not start generation'), 'error')
    } finally {
      setSubmitting(false)
    }
  }, [ingest, notify])

  const onCancel = useCallback(
    async (job: Job) => {
      try {
        ingest(await api.cancel(job.id))
      } catch (e) {
        notify(errMsg(e, 'Could not cancel job'), 'error')
      }
    },
    [ingest, notify],
  )

  const onDelete = useCallback(
    async (job: Job) => {
      try {
        await api.remove(job.id)
        removeLocal(job.id)
        setOpenId((id) => (id === job.id ? null : id))
      } catch (e) {
        notify(errMsg(e, 'Could not delete job'), 'error')
      }
    },
    [removeLocal, notify],
  )

  const onRetry = useCallback(
    async (job: Job) => {
      try {
        const created = job.params.mode === 'inpaint' ? await inpaintApi.again(job.id) : await api.generate({ ...job.params, takes: 1 })
        created.forEach(ingest)
        notify('Retry queued', 'success')
      } catch (e) {
        notify(errMsg(e, 'Could not retry'), 'error')
      }
    },
    [ingest, notify],
  )

  const { loadParams, patch } = composer
  const onReuse = useCallback(
    (job: Job) => {
      if (job.params.mode === 'inpaint') {
        setInpaintReuse({ job, nonce: Date.now() })
        setView('inpaint')
        return
      }
      setView('generate')
      loadParams(job.params, job.seed)
      notify('Settings loaded into the composer', 'success')
      asideRef.current?.scrollTo({ top: 0, behavior: 'smooth' })
      if (window.innerWidth < 1024) window.scrollTo({ top: 0, behavior: 'smooth' })
      setTimeout(() => document.getElementById('prompt')?.focus({ preventScroll: true }), 250)
    },
    [loadParams, notify, setView],
  )

  const onUpscale = useCallback(
    async (job: Job, resolution: UpscaleResolution) => {
      try {
        ingest(await api.upscale(job.id, resolution))
        notify(`Upscaling to ${resLabel(resolution)}…`)
      } catch (e) {
        notify(errMsg(e, 'Could not start upscale'), 'error')
      }
    },
    [ingest, notify],
  )

  const onVersion = useCallback((jobId: string, r: Resolution) => {
    setVersions((v) => ({ ...v, [jobId]: r }))
  }, [])

  const onOpen = useCallback((job: ClientJob) => setOpenId(job.id), [])

  const onExample = useCallback(
    (prompt: string) => {
      patch({ prompt })
      setTimeout(() => document.getElementById('prompt')?.focus(), 0)
    },
    [patch],
  )

  const { addUploads, setKeyframeUpload, applyClip } = composer

  const onChooseAssets = useCallback((target: 'references' | KeyframeSlot) => setLibrary({ mode: 'pick', target }), [])

  const onPick = useCallback(
    (picked: Asset[]) => {
      if (!library || library.mode !== 'pick') return
      if (library.target === 'studio') library.onPick(picked)
      else if (library.target === 'references') addUploads(picked)
      else if (picked[0]) setKeyframeUpload(library.target, picked[0])
      setLibrary(null)
    },
    [library, addUploads, setKeyframeUpload],
  )

  const onStudioPick = useCallback<PickAssets>(
    (req) =>
      setLibrary({
        ...req,
        mode: 'pick',
        target: 'studio',
        onPick: (picked) => {
          req.onPick(picked)
          setLibrary(null)
        },
      }),
    [],
  )

  const onAttachAsset = useCallback(
    (asset: Asset) => {
      if (addUploads([asset])) notify(`Attached “${asset.name}” to the prompt`, 'success')
    },
    [addUploads, notify],
  )

  const onClipAsset = useCallback((asset: Asset) => enqueueClip({ source: asset, mode: 'asset' }), [enqueueClip])

  /** Re-clip an attached reference, from its original when we can find it. */
  const onClipRef = useCallback(
    async (ref: RefItem) => {
      const up = ref.upload
      if (!up?.url) return
      let source: Upload = up
      let initial = up.clip ? { start: up.clip.start_s, end: up.clip.end_s } : undefined
      if (up.source_id) {
        const id = up.source_id
        const found =
          lookupUpload(id) ?? assets.assets.find((a) => a.id === id) ?? (await assets.refresh()).find((a) => a.id === id) ?? null
        if (found?.url) source = found
        else {
          initial = undefined
          notify("The original isn't available any more — clipping the current clip instead.")
        }
      }
      if (source.duration_s == null && source === up && ref.duration != null) source = { ...source, duration_s: ref.duration }
      enqueueClip({ source, refKey: ref.key, mode: 'attach', initial })
    },
    [assets, enqueueClip, notify],
  )

  const activeClip = clipQueue[0] ?? null

  const onClipDone = useCallback(
    (target: ClipTarget, result: Upload) => {
      assets.upsert(result)
      if (target.mode === 'attach') {
        applyClip(target.refKey, result)
        notify(`Clip attached · ${formatSeconds(result.duration_s ?? 0, 1)} s${result.is_asset ? ' · saved to assets' : ''}`, 'success')
      } else {
        notify(`Saved “${result.name ?? result.filename}” to assets`, 'success')
      }
      setClipQueue((q) => q.filter((x) => x.id !== target.id))
    },
    [assets, applyClip, notify],
  )

  const onClipCancel = useCallback((target: ClipTarget) => setClipQueue((q) => q.filter((x) => x.id !== target.id)), [])

  const clipOtherSeconds = useMemo(() => {
    if (!activeClip || activeClip.mode !== 'attach') return 0
    return composerState.references
      .filter((r) => r.kind === activeClip.source.kind && r.key !== activeClip.refKey && r.status !== 'error')
      .reduce((sum, r) => sum + (r.duration ?? 0), 0)
  }, [activeClip, composerState.references])

  const remaining = useMemo(() => remainingSlots(composerState.references, config.limits), [composerState.references, config.limits])
  const attachedIds = useMemo(
    () => new Set(composerState.references.map((r) => r.upload?.id).filter((id): id is string => !!id)),
    [composerState.references],
  )

  const generateJobs = useMemo(() => jobs.filter((j) => j.params.mode !== 'inpaint'), [jobs])
  const inpaintJobs = useMemo(() => jobs.filter((j) => j.params.mode === 'inpaint'), [jobs])
  const viewJobs = view === 'inpaint' ? inpaintJobs : generateJobs
  const doneJobs = useMemo(() => viewJobs.filter((j) => j.status === 'done'), [viewJobs])
  const openIdx = openId ? doneJobs.findIndex((j) => j.id === openId) : -1
  const openJob = openIdx >= 0 ? doneJobs[openIdx] : null
  const activeCount = generateJobs.filter((j) => j.status === 'queued' || j.status === 'running').length

  return (
    <div className="flex min-h-dvh flex-col pb-(--footer-h) lg:h-dvh lg:min-h-0">
      <TopBar
        health={health}
        connected={connected}
        mock={isMock}
        view={view}
        onViewChange={setView}
        onOpenAssets={() => setLibrary({ mode: 'browse' })}
      />

      {studioMounted && (
        <div className={cn('flex flex-1 flex-col lg:min-h-0', view !== 'studio' && 'hidden')}>
          <StudioView active={view === 'studio' && !library && !activeClip} onPickAssets={onStudioPick} />
        </div>
      )}

      {inpaintMounted && (
        <div className={cn('flex flex-1 flex-col lg:min-h-0', view !== 'inpaint' && 'hidden')}>
          <InpaintView
            config={config}
            jobs={inpaintJobs}
            versions={versions}
            loading={loading}
            loadError={loadError}
            onPickAssets={onStudioPick}
            notify={notify}
            ingest={ingest}
            reuse={inpaintReuse}
            onOpen={onOpen}
            onCancel={onCancel}
            onDelete={onDelete}
            onRetry={onRetry}
            onReuse={onReuse}
            onUpscale={onUpscale}
            onVersion={onVersion}
          />
        </div>
      )}

      <div className={cn('flex flex-1 flex-col lg:min-h-0 lg:flex-row', view !== 'generate' && 'hidden')}>
        <aside
          ref={asideRef}
          className="scroll-thin w-full shrink-0 border-b border-white/[0.06] bg-panel lg:w-[400px] lg:overflow-y-auto lg:border-r lg:border-b-0"
          aria-label="Composer"
        >
          <Composer
            config={config}
            composer={composer}
            health={health}
            submitting={submitting}
            onGenerate={handleGenerate}
            onChooseAssets={onChooseAssets}
            onClipRef={(ref) => void onClipRef(ref)}
          />
        </aside>

        <main className="scroll-thin min-w-0 flex-1 px-4 pt-5 pb-10 sm:px-6 lg:overflow-y-auto" aria-label="Generations">
          {generateJobs.length > 0 && (
            <div className="mb-5 flex items-baseline gap-3">
              <h1 className="text-[15px] font-semibold tracking-tight text-white/90">Generations</h1>
              <span className="text-[12px] text-white/35 tabular-nums">
                {generateJobs.length} total{activeCount > 0 && <span className="text-accent/80"> · {activeCount} rendering</span>}
              </span>
            </div>
          )}
          <Gallery
            jobs={generateJobs}
            config={config}
            versions={versions}
            loading={loading}
            loadError={loadError}
            onExample={onExample}
            onOpen={onOpen}
            onCancel={onCancel}
            onDelete={onDelete}
            onRetry={onRetry}
            onReuse={onReuse}
            onUpscale={onUpscale}
            onVersion={onVersion}
          />
        </main>
      </div>

      <footer className="fixed inset-x-0 bottom-0 z-30 flex h-(--footer-h) items-center justify-center border-t border-white/[0.05] bg-ink/90 pb-[env(safe-area-inset-bottom)] text-[11px] text-white/35 backdrop-blur">
        Powered by <span className="ml-1 font-medium text-white/55">MiniMax H3</span>
      </footer>

      {openJob && (
        <JobModal
          job={openJob}
          config={config}
          version={versions[openJob.id]}
          onClose={() => setOpenId(null)}
          onPrev={openIdx > 0 ? () => setOpenId(doneJobs[openIdx - 1].id) : undefined}
          onNext={openIdx < doneJobs.length - 1 ? () => setOpenId(doneJobs[openIdx + 1].id) : undefined}
          onDelete={onDelete}
          onReuse={onReuse}
          onUpscale={onUpscale}
          onVersion={onVersion}
        />
      )}

      {library && (
        <AssetLibrary
          request={library}
          library={assets}
          remaining={remaining}
          attachedIds={attachedIds}
          notify={notify}
          onClose={() => setLibrary(null)}
          onPick={onPick}
          onAttach={onAttachAsset}
          onClip={onClipAsset}
        />
      )}

      {activeClip && (
        <Clipper
          key={activeClip.id}
          target={activeClip}
          otherSeconds={clipOtherSeconds}
          queued={clipQueue.length - 1}
          onCancel={() => onClipCancel(activeClip)}
          onDone={(result) => onClipDone(activeClip, result)}
        />
      )}
    </div>
  )
}
