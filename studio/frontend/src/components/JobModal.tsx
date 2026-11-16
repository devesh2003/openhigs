import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, ChevronLeft, ChevronRight, Copy, Download, SlidersHorizontal, X } from 'lucide-react'
import { styleOptions, type Config, type Resolution } from '../api'
import type { ClientJob } from '../hooks/useJobs'
import { activeUpscales, downloadName, elapsedFor, pickVersion, playableVersions } from '../lib/jobs'
import { cn, copyText, formatElapsed, formatSeconds, jobRatio, resLabel } from '../lib/utils'
import { DeleteButton, UpscaleMenu, VersionToggle } from './JobControls'
import type { JobHandlers } from './JobCard'

interface Props extends Omit<JobHandlers, 'onOpen' | 'onCancel' | 'onRetry'> {
  job: ClientJob
  config: Config
  version: Resolution | undefined
  onClose: () => void
  onPrev?: () => void
  onNext?: () => void
}

const ROLE_WORDS: Record<string, string> = {
  subject: 'in the video',
  environment: 'the setting',
  style: 'style only',
  placed_subject: 'added into the edited clip',
  replacement_subject: 'swapped into the edited clip',
  structure: 'camera movement only',
  edit_source: 'the clip being edited (its motion and timing are kept)',
  continuation_source: 'continued from',
  bgm: 'soundtrack',
  music_style: 'music style',
  beat_reference: 'beat to cut to',
  sfx: 'sound effect',
  voice_timbre: 'voice',
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      onClick={async () => {
        if (await copyText(text)) {
          setCopied(true)
          setTimeout(() => setCopied(false), 1400)
        }
      }}
      aria-label={label}
      className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] font-medium text-white/45 transition hover:bg-white/[0.07] hover:text-white touch:h-8 touch:px-2"
    >
      {copied ? <Check className="size-3 text-accent" /> : <Copy className="size-3" />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

function Meta({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2">
      <div className="text-[10.5px] tracking-wide text-white/35 uppercase">{label}</div>
      <div className="mt-0.5 truncate text-[13px] font-medium text-white/85 tabular-nums">{value}</div>
    </div>
  )
}

const QUALITY_LABEL: Record<string, string> = { fast: 'Fast', standard: 'Standard', high: 'High' }

export function JobModal({ job, config, version, onClose, onPrev, onNext, onDelete, onReuse, onUpscale, onVersion }: Props) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const [briefOpen, setBriefOpen] = useState(false)
  const current = pickVersion(job, version)
  const versions = playableVersions(job)
  const upscaling = activeUpscales(job)

  useEffect(() => {
    const prevFocus = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prevOverflow
      prevFocus?.focus?.()
    }
  }, [])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      } else if (!typing && e.key === 'ArrowLeft' && onPrev && !(target instanceof HTMLVideoElement)) {
        onPrev()
      } else if (!typing && e.key === 'ArrowRight' && onNext && !(target instanceof HTMLVideoElement)) {
        onNext()
      } else if (e.key === 'Tab' && dialogRef.current) {
        const focusables = dialogRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), a[href], video[controls], [tabindex]:not([tabindex="-1"]), input, textarea',
        )
        if (!focusables.length) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault()
          last.focus()
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault()
          first.focus()
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, onPrev, onNext])

  useEffect(() => setBriefOpen(false), [job.id])

  const created = new Date(job.created_at)

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center p-3 sm:p-6 sheet:bottom-(--footer-h) sheet:p-0!" role="presentation">
      <div className="animate-fade-in absolute inset-0 bg-black/80 backdrop-blur-md" onClick={onClose} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Video details"
        className="animate-pop-in relative flex max-h-full w-full max-w-[1400px] flex-col overflow-hidden rounded-3xl border border-white/10 bg-[#0f0f11] shadow-2xl shadow-black lg:h-[min(860px,100%)] lg:flex-row sheet:h-full! sheet:rounded-none! sheet:border-0! sheet:pt-[env(safe-area-inset-top)] sheet:pr-[env(safe-area-inset-right)] sheet:pl-[env(safe-area-inset-left)]"
        style={{ ['--ratio' as string]: jobRatio(job, config) }}
      >
        <div className="group/player relative flex min-h-[240px] flex-1 items-center justify-center bg-black max-lg:aspect-(--ratio) max-lg:max-h-[50dvh] max-lg:min-h-0 max-lg:flex-none">
          {current?.url ? (
            <video
              key={current.url}
              src={current.url}
              poster={job.thumb_url ?? undefined}
              controls
              autoPlay
              loop
              playsInline
              className="size-full object-contain"
            />
          ) : (
            <div className="text-[13px] text-white/40">Video unavailable</div>
          )}
          {onPrev && (
            <button
              type="button"
              onClick={onPrev}
              aria-label="Previous video"
              className="absolute top-1/2 left-3 flex size-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-black/50 text-white/70 opacity-0 backdrop-blur transition group-hover/player:opacity-100 hover:bg-white/15 hover:text-white focus-visible:opacity-100 touch:left-2 touch:opacity-100"
            >
              <ChevronLeft className="size-5" />
            </button>
          )}
          {onNext && (
            <button
              type="button"
              onClick={onNext}
              aria-label="Next video"
              className="absolute top-1/2 right-3 flex size-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/10 bg-black/50 text-white/70 opacity-0 backdrop-blur transition group-hover/player:opacity-100 hover:bg-white/15 hover:text-white focus-visible:opacity-100 touch:right-2 touch:opacity-100"
            >
              <ChevronRight className="size-5" />
            </button>
          )}
        </div>

        <aside className="scroll-thin flex w-full shrink-0 flex-col overflow-y-auto overscroll-contain border-t border-white/[0.06] max-lg:min-h-0 max-lg:flex-auto max-lg:shrink lg:w-[380px] lg:border-t-0 lg:border-l">
          <div className="sticky top-0 z-10 flex items-center justify-between gap-2 border-b border-white/[0.06] bg-[#0f0f11]/95 px-5 py-3.5 backdrop-blur max-sm:px-4 max-sm:py-2.5">
            <div className="min-w-0">
              <div className="text-[13px] font-semibold text-white/90">Generation</div>
              <div className="text-[11px] text-white/35">
                {created.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
              </div>
            </div>
            <button
              ref={closeRef}
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="flex size-8 items-center justify-center rounded-lg text-white/50 transition hover:bg-white/10 hover:text-white touch:size-10 touch:bg-white/[0.06] touch:text-white/80"
            >
              <X className="size-4" />
            </button>
          </div>

          <div className="space-y-5 px-5 py-5 max-sm:px-4 max-sm:py-4">
            {(versions.length > 1 || upscaling.length > 0) && current && (
              <div className="flex flex-wrap items-center gap-2">
                {versions.length > 1 && (
                  <VersionToggle size="md" versions={versions} value={current.resolution} onChange={(r) => onVersion(job.id, r)} />
                )}
                {upscaling.map((u) => (
                  <span key={u.job_id} className="text-[11.5px] font-medium text-accent/80 tabular-nums">
                    Upscaling {resLabel(u.resolution)} · {Math.round((u.progress ?? 0) * 100)}%
                  </span>
                ))}
              </div>
            )}

            <div className="flex flex-wrap gap-2 max-sm:grid max-sm:grid-cols-2 max-sm:*:justify-center">
              {current?.url && (
                <a
                  href={current.url}
                  download={downloadName(job, current.resolution, current.url)}
                  className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-accent px-3.5 text-[13px] font-semibold text-accent-ink transition hover:bg-accent-hover touch:h-11"
                >
                  <Download className="size-3.5" /> Download {resLabel(current.resolution)}
                </a>
              )}
              <UpscaleMenu
                job={job}
                resolutions={config.upscale_resolutions}
                onUpscale={onUpscale}
                variant="button"
                align="left"
                className="touch:h-11 max-sm:w-full"
              />
              <button
                type="button"
                onClick={() => {
                  onReuse(job)
                  onClose()
                }}
                className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.05] px-3 text-[13px] font-medium text-white/85 transition hover:bg-white/10 touch:h-11"
              >
                <SlidersHorizontal className="size-3.5" /> Reuse
              </button>
              <DeleteButton
                variant="button"
                className="touch:h-11"
                onConfirm={() => {
                  onDelete(job)
                  onClose()
                }}
              />
            </div>

            <div className="grid grid-cols-2 gap-2">
              <Meta
                label="Resolution"
                value={
                  current ? (
                    <>
                      {resLabel(current.resolution)}
                      {current.base && job.width && job.height && (
                        <span className="ml-1 text-white/35">
                          {job.width}×{job.height}
                        </span>
                      )}
                    </>
                  ) : (
                    '—'
                  )
                }
              />
              <Meta
                label="Duration"
                value={
                  job.duration_s != null ? (
                    <>
                      {formatSeconds(job.duration_s)} s{job.frames ? <span className="ml-1 text-white/35">{job.frames} fr</span> : null}
                    </>
                  ) : (
                    '—'
                  )
                }
              />
              <Meta
                label="Seed"
                value={
                  job.seed != null ? (
                    <span className="flex items-center gap-1">
                      {job.seed}
                      <CopyButton text={String(job.seed)} label="Copy seed" />
                    </span>
                  ) : (
                    '—'
                  )
                }
              />
              <Meta label="Quality" value={QUALITY_LABEL[job.params.quality] ?? job.params.quality} />
              <Meta label="Elapsed" value={formatElapsed(elapsedFor(job, Date.now()))} />
              <Meta label="Aspect" value={job.params.aspect === 'auto' ? 'Auto' : job.params.aspect} />
            </div>

            <section>
              <div className="mb-1.5 flex items-center justify-between">
                <h3 className="text-[12px] font-medium tracking-wide text-white/55">Prompt</h3>
                <CopyButton text={job.params.prompt} label="Copy prompt" />
              </div>
              <p className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3 text-[13px] leading-relaxed whitespace-pre-wrap text-white/80">
                {job.params.prompt}
              </p>
              {(job.params.references?.length ?? 0) > 0 && !job.ref_roles?.length && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {job.params.references.map((r) => (
                    <span key={r.upload_id} className="rounded-md bg-accent/10 px-1.5 py-0.5 text-[11px] font-medium text-accent/90">
                      @{(r.name ?? '').replace(/^@/, '') || 'ref'}
                    </span>
                  ))}
                </div>
              )}
              {!!job.ref_roles?.length && (
                <ul className="mt-2 space-y-1 text-[11.5px] text-white/55">
                  {job.ref_roles.map((r) => (
                    <li key={r.name} className="flex flex-wrap items-baseline gap-1.5">
                      <span className="rounded-md bg-accent/10 px-1.5 py-0.5 font-medium text-accent/90">@{r.name}</span>
                      <span>
                        {ROLE_WORDS[r.role] ?? r.role}
                        {r.replaces && <span className="text-white/40"> · replaces {r.replaces}</span>}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {job.brief && (
              <section className="rounded-xl border border-white/[0.06] bg-white/[0.02]">
                <div className="flex items-center gap-2 px-3.5 py-2.5">
                  <button
                    type="button"
                    aria-expanded={briefOpen}
                    onClick={() => setBriefOpen((o) => !o)}
                    className="flex flex-1 items-center gap-2 text-left text-[12px] font-medium tracking-wide text-white/60 transition hover:text-white"
                  >
                    <ChevronDown className={cn('size-3.5 transition-transform', briefOpen && 'rotate-180')} />
                    Compiled brief
                    <span className="rounded bg-white/[0.06] px-1 py-px text-[10px] font-normal text-white/40">Context-IR</span>
                  </button>
                  <CopyButton text={job.brief} label="Copy compiled brief" />
                </div>
                {briefOpen && (
                  <pre className="scroll-thin animate-fade-in max-h-80 overflow-auto border-t border-white/[0.06] px-3.5 py-3 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap text-white/65">
                    {job.brief}
                  </pre>
                )}
              </section>
            )}

            <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-white/30">
              <span>{job.params.enhance ? 'Enhanced' : 'Raw prompt'}</span>
              {job.params.enhance && job.params.style && (
                <span>Style: {styleOptions(config).find((s) => s.id === job.params.style)?.label ?? job.params.style}</span>
              )}
              <span>Music: {job.params.music}</span>
              <span>Creativity: {job.params.creativity}</span>
              <span>Shots: {String(job.params.shots)}</span>
              <span className="font-mono">{job.id}</span>
            </div>
          </div>
        </aside>
      </div>
    </div>
  )
}
