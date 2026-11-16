import { useCallback, useMemo, useRef, useState } from 'react'
import { api, isMock, type Job, type Resolution, type UpscaleResolution } from './api'
import { Composer } from './components/Composer'
import { Gallery } from './components/Gallery'
import { JobModal } from './components/JobModal'
import { useToast } from './components/Toast'
import { TopBar } from './components/TopBar'
import { useConfig, useHealth } from './hooks/useBackend'
import { toRequest, useComposer } from './hooks/useComposer'
import { useJobs, type ClientJob } from './hooks/useJobs'
import { resLabel } from './lib/utils'

const errMsg = (e: unknown, fallback: string) => (e instanceof Error && e.message ? e.message : fallback)

export default function App() {
  const notify = useToast()
  const { config } = useConfig()
  const health = useHealth(10000)
  const { jobs, loading, loadError, connected, ingest, removeLocal } = useJobs()
  const composer = useComposer(config, notify)
  const [submitting, setSubmitting] = useState(false)
  const [versions, setVersions] = useState<Record<string, Resolution>>({})
  const [openId, setOpenId] = useState<string | null>(null)
  const asideRef = useRef<HTMLElement>(null)

  const composerState = composer.state
  const stateRef = useRef(composerState)
  stateRef.current = composerState

  const handleGenerate = useCallback(async () => {
    const req = toRequest(stateRef.current)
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
        const created = await api.generate({ ...job.params, takes: 1 })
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
      loadParams(job.params, job.seed)
      notify('Settings loaded into the composer', 'success')
      asideRef.current?.scrollTo({ top: 0, behavior: 'smooth' })
      if (window.innerWidth < 1024) window.scrollTo({ top: 0, behavior: 'smooth' })
      setTimeout(() => document.getElementById('prompt')?.focus({ preventScroll: true }), 250)
    },
    [loadParams, notify],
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

  const doneJobs = useMemo(() => jobs.filter((j) => j.status === 'done'), [jobs])
  const openIdx = openId ? doneJobs.findIndex((j) => j.id === openId) : -1
  const openJob = openIdx >= 0 ? doneJobs[openIdx] : null
  const activeCount = jobs.filter((j) => j.status === 'queued' || j.status === 'running').length

  return (
    <div className="flex min-h-dvh flex-col pb-7 lg:h-dvh lg:min-h-0">
      <TopBar health={health} connected={connected} mock={isMock} />

      <div className="flex flex-1 flex-col lg:min-h-0 lg:flex-row">
        <aside
          ref={asideRef}
          className="scroll-thin w-full shrink-0 border-b border-white/[0.06] bg-panel lg:w-[400px] lg:overflow-y-auto lg:border-r lg:border-b-0"
          aria-label="Composer"
        >
          <Composer config={config} composer={composer} health={health} submitting={submitting} onGenerate={handleGenerate} />
        </aside>

        <main className="scroll-thin min-w-0 flex-1 px-4 pt-5 pb-10 sm:px-6 lg:overflow-y-auto" aria-label="Generations">
          {jobs.length > 0 && (
            <div className="mb-5 flex items-baseline gap-3">
              <h1 className="text-[15px] font-semibold tracking-tight text-white/90">Generations</h1>
              <span className="text-[12px] text-white/35 tabular-nums">
                {jobs.length} total{activeCount > 0 && <span className="text-accent/80"> · {activeCount} rendering</span>}
              </span>
            </div>
          )}
          <Gallery
            jobs={jobs}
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

      <footer className="fixed inset-x-0 bottom-0 z-30 flex h-7 items-center justify-center border-t border-white/[0.05] bg-ink/90 text-[11px] text-white/35 backdrop-blur">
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
    </div>
  )
}
