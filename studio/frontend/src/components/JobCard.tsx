import { memo, useEffect, useRef, useState } from 'react'
import { AlertTriangle, Ban, Download, Loader2, Play, RotateCcw, SlidersHorizontal, X } from 'lucide-react'
import type { Config, Resolution, UpscaleResolution, Job } from '../api'
import type { ClientJob } from '../hooks/useJobs'
import { useNow } from '../hooks/useBackend'
import { activeUpscales, downloadName, elapsedFor, isActive, pickVersion, playableVersions } from '../lib/jobs'
import { cn, formatElapsed, formatSeconds, jobRatio, resLabel } from '../lib/utils'
import { DeleteButton, UpscaleMenu, VersionToggle } from './JobControls'

export interface JobHandlers {
  onOpen: (job: ClientJob) => void
  onCancel: (job: Job) => void
  onDelete: (job: Job) => void
  onRetry: (job: Job) => void
  onReuse: (job: Job) => void
  onUpscale: (job: Job, r: UpscaleResolution) => void
  onVersion: (jobId: string, r: Resolution) => void
}

interface Props extends JobHandlers {
  job: ClientJob
  config: Config
  version: Resolution | undefined
}

const QUALITY_LABEL: Record<string, string> = { fast: 'Fast', standard: 'Standard', high: 'High' }

function ActionButton({
  label,
  onClick,
  children,
  href,
  download,
}: {
  label: string
  onClick?: () => void
  children: React.ReactNode
  href?: string
  download?: string
}) {
  const cls =
    'inline-flex size-8 items-center justify-center rounded-lg border border-white/[0.08] bg-black/40 text-white/80 backdrop-blur transition hover:border-white/20 hover:bg-white/10 hover:text-white touch:size-10 touch:bg-black/55'
  if (href) {
    return (
      <a href={href} download={download} aria-label={label} title={label} className={cls} onClick={(e) => e.stopPropagation()}>
        {children}
      </a>
    )
  }
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={cls}
      onClick={(e) => {
        e.stopPropagation()
        onClick?.()
      }}
    >
      {children}
    </button>
  )
}

function ProgressView({ job }: { job: ClientJob }) {
  const now = useNow(true, 1000)
  const queued = job.status === 'queued'
  const pct = Math.round(Math.max(0, Math.min(1, job.progress ?? 0)) * 100)
  return (
    <div className="skeleton-shimmer absolute inset-0 flex flex-col justify-end p-4">
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_30%_20%,rgb(198_255_61/0.06),transparent_60%)]" />
      <div className="relative">
        <div className="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-white/80">
          {queued ? (
            <span className="size-1.5 rounded-full bg-white/40" />
          ) : (
            <Loader2 className="size-3.5 animate-spin text-accent" />
          )}
          <span className="truncate">
            {queued
              ? job.queue_position
                ? `Queued · #${job.queue_position + 1} in line`
                : 'Queued · up next'
              : job.stage || 'Starting…'}
          </span>
        </div>
        <div className="h-1 overflow-hidden rounded-full bg-white/[0.08]" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
          <div
            className={cn('h-full rounded-full bg-accent transition-[width] duration-500 ease-out', queued && 'opacity-40')}
            style={{ width: `${queued ? 2 : Math.max(2, pct)}%` }}
          />
        </div>
        <div className="mt-1.5 flex justify-between text-[11px] text-white/40 tabular-nums">
          <span>{queued ? 'Waiting' : `${pct}%`}</span>
          <span>{formatElapsed(elapsedFor(job, now))}</span>
        </div>
      </div>
    </div>
  )
}

function JobCardInner({ job, config, version, onOpen, onCancel, onDelete, onRetry, onReuse, onUpscale, onVersion }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [hover, setHover] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [loadedFrame, setLoadedFrame] = useState(false)
  const ratio = jobRatio(job, config)
  const active = isActive(job.status)
  const done = job.status === 'done'
  const failed = job.status === 'error'
  const cancelled = job.status === 'cancelled'
  const current = done ? pickVersion(job, version) : null
  const versions = done ? playableVersions(job) : []
  const upscaling = activeUpscales(job)
  const poster = job.thumb_url ?? undefined

  useEffect(() => {
    const v = videoRef.current
    if (!v) return
    if (hover) {
      const p = v.play()
      if (p) p.catch(() => {})
    } else {
      v.pause()
      try {
        v.currentTime = 0
      } catch {
        /* not seekable yet */
      }
    }
  }, [hover, current?.url])

  const open = () => done && onOpen(job)

  return (
    <article
      className={cn(
        'group/card relative animate-pop-in max-sm:mx-auto max-sm:w-full max-sm:max-w-[calc(70dvh*var(--ratio))]',
        (menuOpen || hover) && 'z-20',
      )}
      style={{ ['--ratio' as string]: ratio }}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
    >
      <div
        role={done ? 'button' : undefined}
        tabIndex={done ? 0 : undefined}
        aria-label={done ? `Open video: ${job.params.prompt.slice(0, 80)}` : undefined}
        onClick={open}
        onKeyDown={(e) => {
          if (done && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault()
            open()
          }
        }}
        onFocus={() => done && setHover(true)}
        onBlur={(e) => {
          if (!e.currentTarget.parentElement?.contains(e.relatedTarget as Node)) setHover(false)
        }}
        className={cn(
          'relative overflow-hidden rounded-2xl border bg-raised transition duration-300',
          done ? 'cursor-pointer border-white/[0.06] hover:border-white/15' : 'border-white/[0.06]',
          failed && 'border-rose-400/15',
        )}
        style={{ aspectRatio: String(ratio) }}
      >
        {done && (
          <>
            {current?.url ? (
              <video
                ref={videoRef}
                key={current.url}
                src={current.url}
                poster={poster}
                muted
                loop
                playsInline
                preload="metadata"
                onLoadedData={() => setLoadedFrame(true)}
                className="size-full object-cover"
              />
            ) : poster ? (
              <img src={poster} alt="" className="size-full object-cover" />
            ) : null}
            {!poster && !loadedFrame && <div className="skeleton-shimmer absolute inset-0" />}
            <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/60 via-transparent to-black/30 opacity-0 transition-opacity duration-300 group-hover/card:opacity-100 group-focus-within/card:opacity-100 touch:opacity-100" />
            <div className="pointer-events-none absolute right-2.5 bottom-2.5 flex items-center gap-1 rounded-md bg-black/55 px-1.5 py-0.5 text-[10.5px] font-medium text-white/85 tabular-nums backdrop-blur transition-opacity group-hover/card:opacity-0">
              <Play className="size-2.5 fill-current" />
              {job.duration_s != null ? `${formatSeconds(job.duration_s, 1)}s` : ''}
            </div>
          </>
        )}

        {active && <ProgressView job={job} />}

        {(failed || cancelled) && (
          <div
            className={cn(
              'absolute inset-0 flex flex-col items-center justify-center gap-3 p-5 text-center',
              failed ? 'bg-[radial-gradient(ellipse_at_center,rgb(244_63_94/0.08),transparent_70%)]' : 'bg-white/[0.015]',
            )}
          >
            <span
              className={cn(
                'flex size-9 items-center justify-center rounded-full',
                failed ? 'bg-rose-500/15 text-rose-300' : 'bg-white/[0.06] text-white/45',
              )}
            >
              {failed ? <AlertTriangle className="size-4" /> : <Ban className="size-4" />}
            </span>
            <p className={cn('line-clamp-3 max-w-[90%] text-[12px] leading-relaxed', failed ? 'text-rose-200/80' : 'text-white/45')} title={job.error ?? undefined}>
              {failed ? job.error || 'Generation failed' : 'Cancelled'}
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => onRetry(job)}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-white/[0.08] px-3 text-[12px] font-medium text-white/85 transition hover:bg-white/15 hover:text-white touch:h-10 touch:px-4"
              >
                <RotateCcw className="size-3.5" /> Retry
              </button>
              <DeleteButton onConfirm={() => onDelete(job)} className="touch:h-10 touch:min-w-10" />
            </div>
          </div>
        )}

        {done && versions.length > 1 && current && (
          <div className="absolute bottom-2.5 left-2.5">
            <VersionToggle versions={versions} value={current.resolution} onChange={(r) => onVersion(job.id, r)} />
          </div>
        )}

        {upscaling.length > 0 && (
          <div className="absolute top-2.5 left-2.5 flex flex-col gap-1">
            {upscaling.map((u) => (
              <span
                key={u.job_id}
                className="inline-flex items-center gap-1.5 rounded-md border border-accent/20 bg-black/65 px-1.5 py-0.5 text-[10.5px] font-semibold text-accent backdrop-blur tabular-nums"
              >
                <Loader2 className="size-3 animate-spin" />
                {resLabel(u.resolution)} {u.status === 'queued' ? 'queued' : `${Math.round((u.progress ?? 0) * 100)}%`}
              </span>
            ))}
          </div>
        )}
      </div>

      {active && (
        <button
          type="button"
          onClick={() => onCancel(job)}
          aria-label="Cancel generation"
          title="Cancel"
          className="absolute top-2.5 right-2.5 inline-flex h-7 items-center gap-1 rounded-lg border border-white/[0.08] bg-black/50 px-2 text-[11.5px] font-medium text-white/70 opacity-70 backdrop-blur transition hover:border-rose-400/40 hover:bg-rose-500/20 hover:text-rose-100 hover:opacity-100 focus-visible:opacity-100 touch:h-10 touch:px-3 touch:opacity-100"
        >
          <X className="size-3.5" /> Cancel
        </button>
      )}

      {done && (
        <div
          className={cn(
            'absolute top-2.5 right-2.5 flex items-center gap-1.5 transition-all duration-200',
            menuOpen
              ? 'opacity-100'
              : 'pointer-events-none -translate-y-1 opacity-0 group-focus-within/card:pointer-events-auto group-focus-within/card:translate-y-0 group-focus-within/card:opacity-100 group-hover/card:pointer-events-auto group-hover/card:translate-y-0 group-hover/card:opacity-100 touch:pointer-events-auto touch:translate-y-0 touch:opacity-100',
          )}
        >
          {current?.url && (
            <ActionButton label={`Download ${resLabel(current.resolution)}`} href={current.url} download={downloadName(job, current.resolution, current.url)}>
              <Download className="size-3.5" />
            </ActionButton>
          )}
          <UpscaleMenu job={job} resolutions={config.upscale_resolutions} onUpscale={onUpscale} onOpenChange={setMenuOpen} className="touch:h-10 touch:bg-black/55 touch:px-2.5" />
          <ActionButton label="Reuse settings" onClick={() => onReuse(job)}>
            <SlidersHorizontal className="size-3.5" />
          </ActionButton>
          <DeleteButton onConfirm={() => onDelete(job)} className="touch:h-10 touch:min-w-10" />
        </div>
      )}

      <div className="mt-2 px-1">
        <p className="line-clamp-1 text-[12.5px] text-white/60 max-sm:line-clamp-2 max-sm:text-[13.5px] max-sm:leading-snug max-sm:text-white/70" title={job.params.prompt}>
          {job.params.prompt}
        </p>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[11px] text-white/30 tabular-nums max-sm:mt-1 max-sm:text-[12px] max-sm:text-white/45">
          {job.width && job.height ? (
            <span>
              {job.width}×{job.height}
            </span>
          ) : (
            <span>{job.params.aspect === 'auto' ? 'Auto' : job.params.aspect}</span>
          )}
          <span>·</span>
          <span>{QUALITY_LABEL[job.params.quality] ?? job.params.quality}</span>
          {job.duration_s != null && (
            <>
              <span>·</span>
              <span>{formatSeconds(job.duration_s, 2)}s</span>
            </>
          )}
          {done && job.elapsed_s != null && (
            <>
              <span>·</span>
              <span>took {formatElapsed(job.elapsed_s)}</span>
            </>
          )}
        </div>
      </div>
    </article>
  )
}

export const JobCard = memo(JobCardInner)
