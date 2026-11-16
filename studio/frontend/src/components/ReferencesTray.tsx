import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, Film, LibraryBig, Scissors, Upload as UploadIcon, X } from 'lucide-react'
import type { Config, RefRole } from '../api'
import type { RefItem } from '../hooks/useComposer'
import {
  CLIP_MAX_S,
  CLIP_MIN_S,
  cn,
  DURATION_TOLERANCE_S,
  formatDuration,
  formatSeconds,
  isOverClipMax,
  NAME_MAX,
  sanitizeName,
} from '../lib/utils'

const ACCEPT = 'image/*,video/*,audio/*'

export function ProgressRing({ value, size = 28 }: { value: number; size?: number }) {
  const r = (size - 4) / 2
  const c = 2 * Math.PI * r
  return (
    <svg width={size} height={size} className="-rotate-90" aria-hidden>
      <circle cx={size / 2} cy={size / 2} r={r} stroke="rgb(255 255 255 / 0.15)" strokeWidth={2.5} fill="none" />
      <circle
        cx={size / 2}
        cy={size / 2}
        r={r}
        stroke="var(--color-accent)"
        strokeWidth={2.5}
        fill="none"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - Math.max(0.04, Math.min(1, value)))}
        className="transition-[stroke-dashoffset] duration-200"
      />
    </svg>
  )
}

export function Waveform({ seed, bars = 14, className }: { seed: string; bars?: number; className?: string }) {
  let h = 0
  for (const ch of seed) h = (h * 31 + ch.charCodeAt(0)) >>> 0
  const heights = Array.from({ length: bars }, (_, i) => {
    h = (h * 1103515245 + 12345 + i) >>> 0
    return 0.25 + ((h >>> 8) % 1000) / 1333
  })
  return (
    <span className={cn('flex h-6 items-center gap-[2px]', className)} aria-hidden>
      {heights.map((v, i) => (
        <span key={i} className="w-[2px] rounded-full bg-current" style={{ height: `${Math.round(v * 100)}%` }} />
      ))}
    </span>
  )
}

function NameField({ value, onCommit, label }: { value: string; onCommit: (v: string) => void; label: string }) {
  const [draft, setDraft] = useState(value)
  const [editing, setEditing] = useState(false)
  useEffect(() => {
    if (!editing) setDraft(value)
  }, [value, editing])
  return (
    <label
      title={`@${value}`}
      className="group/name flex h-6 items-center rounded-md px-1 text-[11.5px] transition-colors focus-within:bg-white/[0.06] hover:bg-white/[0.04] touch:h-8"
    >
      <span className="text-accent/70">@</span>
      <input
        value={draft}
        aria-label={label}
        maxLength={NAME_MAX}
        onFocus={() => setEditing(true)}
        onChange={(e) => setDraft(sanitizeName(e.target.value))}
        onBlur={() => {
          setEditing(false)
          onCommit(draft)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.currentTarget.blur()
          if (e.key === 'Escape') {
            setDraft(value)
            setTimeout(() => (e.target as HTMLInputElement).blur())
          }
        }}
        className="w-full min-w-0 bg-transparent font-medium text-white/80 outline-none placeholder:text-white/25 focus-visible:outline-none"
        spellCheck={false}
      />
    </label>
  )
}

const ROLE_OPTIONS: Record<RefItem['kind'], Array<{ id: RefRole | ''; label: string; hint: string }>> = {
  image: [
    { id: '', label: 'Auto', hint: 'Read from your prompt when the video is made' },
    { id: 'subject', label: 'In the video', hint: 'This person or thing appears in the new video' },
    { id: 'replacement_subject', label: 'Replaces someone', hint: 'Takes the place of a person in the clip being edited' },
    { id: 'placed_subject', label: 'Added to the clip', hint: 'Put into the clip being edited, next to who is there' },
    { id: 'environment', label: 'Setting', hint: 'The place the video happens in' },
    { id: 'style', label: 'Style only', hint: 'Copy the look, colours and medium, not the contents' },
  ],
  video: [
    { id: '', label: 'Auto', hint: 'Read from your prompt when the video is made' },
    { id: 'edit_source', label: 'Edit this clip', hint: 'Keep its motion, timing and camera; swap people or change things in it' },
    { id: 'subject', label: 'Copy what is in it', hint: 'Its people, products or place appear in a new video' },
    { id: 'structure', label: 'Copy camera only', hint: 'Copy how it is shot and cut, nothing in it' },
    { id: 'continuation_source', label: 'Continue it', hint: 'The new video picks up where this clip ends' },
  ],
  audio: [
    { id: '', label: 'Auto', hint: 'Play it as the soundtrack' },
    { id: 'bgm', label: 'Play it', hint: 'Use this track as the soundtrack' },
    { id: 'music_style', label: 'Match its style', hint: 'A new score in the style of this track' },
    { id: 'beat_reference', label: 'Cut to its beat', hint: 'Time the cuts to this track' },
    { id: 'sfx', label: 'Sound effect', hint: 'Use it as a sound effect' },
    { id: 'voice_timbre', label: 'Voice to match', hint: 'Speak in this voice' },
  ],
}

function RoleField({ item, onRole }: { item: RefItem; onRole: (role: RefRole | null, replaces?: string) => void }) {
  const options = ROLE_OPTIONS[item.kind]
  const current = options.find((o) => o.id === (item.role ?? '')) ?? options[0]
  return (
    <div className="space-y-1">
      <select
        value={item.role ?? ''}
        title={current.hint}
        aria-label={`What @${item.name} is for`}
        onChange={(e) => onRole((e.target.value || null) as RefRole | null)}
        className={cn(
          'h-6 w-full min-w-0 cursor-pointer rounded-md border border-white/[0.08] bg-white/[0.03] px-1 text-[11px] outline-none transition hover:border-white/20 focus-visible:border-accent/60 touch:h-8',
          item.role ? 'text-white/80' : 'text-white/45',
        )}
      >
        {options.map((o) => (
          <option key={o.id} value={o.id} className="bg-neutral-900 text-white">
            {o.label}
          </option>
        ))}
      </select>
      {item.role === 'replacement_subject' && (
        <input
          defaultValue={item.replaces ?? ''}
          placeholder="who? e.g. the man on the left"
          aria-label={`Who @${item.name} replaces`}
          maxLength={120}
          onBlur={(e) => onRole('replacement_subject', e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
          className="h-6 w-full min-w-0 rounded-md border border-white/[0.08] bg-white/[0.03] px-1.5 text-[11px] text-white/80 outline-none placeholder:text-white/30 focus-visible:border-accent/60 touch:h-8"
        />
      )}
    </div>
  )
}

export function RefThumb({ item, className }: { item: RefItem; className?: string }) {
  const clipped = !!item.upload?.clip
  if (item.kind === 'audio') {
    return (
      <div className={cn('flex flex-col items-center justify-center gap-1.5 bg-gradient-to-br from-violet-500/15 to-sky-500/10 text-violet-200/80', className)}>
        <Waveform seed={item.filename} />
        <span className="flex items-center gap-1 text-[10.5px] font-medium text-white/60 tabular-nums">
          {clipped && <Scissors className="size-2.5 text-accent/80" />}
          {formatDuration(item.duration)}
        </span>
      </div>
    )
  }
  if (item.kind === 'video') {
    return (
      <div className={cn('relative bg-white/[0.04]', className)}>
        {item.previewUrl?.startsWith('blob:') ? (
          <video src={item.previewUrl} muted playsInline preload="metadata" className="size-full object-cover" />
        ) : item.previewUrl ? (
          <img src={item.previewUrl} alt="" className="size-full object-cover" />
        ) : (
          <div className="flex size-full items-center justify-center text-white/30">
            <Film className="size-5" />
          </div>
        )}
        <span className="absolute bottom-1 left-1 flex items-center gap-1 rounded bg-black/60 px-1 py-px text-[9.5px] font-medium text-white/80 tabular-nums backdrop-blur">
          {clipped ? <Scissors className="size-2.5 text-accent/90" /> : <Film className="size-2.5" />}
          {item.duration != null ? formatDuration(item.duration) : 'video'}
        </span>
      </div>
    )
  }
  return (
    <div className={cn('bg-white/[0.04]', className)}>
      {item.previewUrl ? (
        <img src={item.previewUrl} alt={item.filename} className="size-full object-cover" draggable={false} />
      ) : (
        <div className="flex size-full items-center justify-center px-1 text-center text-[10px] text-white/35">{item.filename}</div>
      )}
    </div>
  )
}

interface Props {
  items: RefItem[]
  config: Config
  /** Upload files to the asset library and attach them. */
  onAdd: (files: FileList | File[]) => void
  /** Open the asset library in picker mode. */
  onChoose: () => void
  onRemove: (key: string) => void
  onRename: (key: string, name: string) => void
  onRole: (key: string, role: RefRole | null, replaces?: string) => void
  onClip: (item: RefItem) => void
}

const attachBtn =
  'inline-flex h-9 items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.05] px-3 text-[12.5px] font-medium text-white/85 transition hover:border-white/20 hover:bg-white/10 hover:text-white touch:h-10'

/** Problems the backend would reject at generate time, phrased for the user. */
function mediaWarnings(items: RefItem[]): string[] {
  const out: string[] = []
  for (const kind of ['video', 'audio'] as const) {
    const refs = items.filter((r) => r.kind === kind && r.status !== 'error' && r.duration != null)
    for (const r of refs) {
      if (isOverClipMax(r.duration)) out.push(`@${r.name} is ${formatSeconds(r.duration!, 1)} s — clip it to ${CLIP_MAX_S} s or less.`)
      else if (r.duration! < CLIP_MIN_S) out.push(`@${r.name} is shorter than ${CLIP_MIN_S} s.`)
    }
    const total = refs.reduce((sum, r) => sum + (r.duration ?? 0), 0)
    if (refs.length > 1 && total > CLIP_MAX_S + DURATION_TOLERANCE_S)
      out.push(`${kind === 'video' ? 'Videos' : 'Audio clips'} total ${formatSeconds(total, 1)} s — the limit is ${CLIP_MAX_S} s per type.`)
  }
  return out
}

export function ReferencesTray({ items, config, onAdd, onChoose, onRemove, onRename, onRole, onClip }: Props) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const depth = useRef(0)
  const counts = { image: 0, video: 0, audio: 0 }
  const seconds = { video: 0, audio: 0 }
  items.forEach((i) => {
    counts[i.kind]++
    if (i.kind !== 'image') seconds[i.kind] += i.duration ?? 0
  })
  const full = items.length >= config.limits.total
  const warnings = mediaWarnings(items)

  const browse = () => inputRef.current?.click()

  return (
    <div
      onDragEnter={(e) => {
        if (!e.dataTransfer.types.includes('Files')) return
        e.preventDefault()
        depth.current++
        setDragging(true)
      }}
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) e.preventDefault()
      }}
      onDragLeave={() => {
        depth.current = Math.max(0, depth.current - 1)
        if (depth.current === 0) setDragging(false)
      }}
      onDrop={(e) => {
        e.preventDefault()
        depth.current = 0
        setDragging(false)
        if (e.dataTransfer.files.length) onAdd(e.dataTransfer.files)
      }}
      className={cn('relative rounded-2xl transition', dragging && 'ring-2 ring-accent/60 ring-offset-2 ring-offset-panel')}
    >
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        multiple
        hidden
        onChange={(e) => {
          if (e.target.files?.length) onAdd(e.target.files)
          e.target.value = ''
        }}
      />

      {items.length === 0 ? (
        <div
          className={cn(
            'flex w-full flex-col items-center justify-center gap-3 rounded-2xl border border-dashed px-4 py-5 text-center transition',
            dragging ? 'border-accent/60 bg-accent/[0.06]' : 'border-white/[0.12] bg-white/[0.015]',
          )}
        >
          <div className="flex flex-wrap justify-center gap-2">
            <button type="button" onClick={browse} className={attachBtn}>
              <UploadIcon className="size-3.5" /> Upload to assets
            </button>
            <button type="button" onClick={onChoose} className={attachBtn}>
              <LibraryBig className="size-3.5" /> Choose from assets
            </button>
          </div>
          <span className="text-[11.5px] leading-relaxed text-white/35">
            {dragging ? <span className="text-accent/90">Drop to upload and attach</span> : 'or drop files here'} · Up to {config.limits.images} images ·{' '}
            {config.limits.videos} videos · {config.limits.audios} audio
          </span>
        </div>
      ) : (
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-4">
          {items.map((item) => {
            const long = item.kind !== 'image' && isOverClipMax(item.duration)
            const clippable = item.kind !== 'image' && item.status === 'ready' && !!item.upload?.url
            return (
              <div key={item.key} className="group/ref animate-pop-in min-w-0">
                <div className={cn('relative aspect-square overflow-hidden rounded-xl border', long ? 'border-amber-400/50' : 'border-white/[0.08]')}>
                  <RefThumb item={item} className="size-full" />
                  {item.status === 'uploading' && (
                    <div className="absolute inset-0 flex items-center justify-center bg-black/55 backdrop-blur-[1px]">
                      <ProgressRing value={item.progress} />
                    </div>
                  )}
                  {item.status === 'error' && (
                    <div
                      className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-rose-950/70 text-rose-200"
                      title={item.error}
                    >
                      <AlertTriangle className="size-4" />
                      <span className="text-[10px] font-medium">Failed</span>
                    </div>
                  )}
                  {long && item.status === 'ready' && (
                    <span className="pointer-events-none absolute inset-x-1 top-1 rounded bg-amber-400/90 px-1 py-px text-center text-[9.5px] font-semibold text-black">
                      Over {CLIP_MAX_S} s
                    </span>
                  )}
                  {clippable && (
                    <button
                      type="button"
                      onClick={() => onClip(item)}
                      aria-label={`Clip @${item.name}`}
                      title={item.upload?.source_id ? 'Re-clip from the original' : 'Clip'}
                      className={cn(
                        'absolute right-1 bottom-1 flex size-6 items-center justify-center rounded-full backdrop-blur transition focus-visible:opacity-100 touch:size-8',
                        long
                          ? 'bg-amber-400 text-black hover:bg-amber-300'
                          : 'bg-black/70 text-white/85 opacity-0 group-hover/ref:opacity-100 hover:bg-white hover:text-black touch:opacity-100',
                      )}
                    >
                      <Scissors className="size-3" />
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onRemove(item.key)}
                    aria-label={`Remove @${item.name}`}
                    className={cn(
                      'absolute right-1 flex size-5 items-center justify-center rounded-full bg-black/70 text-white/80 opacity-0 backdrop-blur transition group-hover/ref:opacity-100 hover:bg-white hover:text-black focus-visible:opacity-100 touch:size-8 touch:opacity-100',
                      long && item.status === 'ready' ? 'top-6' : 'top-1',
                    )}
                  >
                    <X className="size-3" />
                  </button>
                </div>
                <NameField value={item.name} label={`Reference name for ${item.filename}`} onCommit={(v) => onRename(item.key, v)} />
                <RoleField item={item} onRole={(role, replaces) => onRole(item.key, role, replaces)} />
              </div>
            )
          })}
          {!full && (
            <div
              className={cn(
                'flex aspect-square w-full flex-col overflow-hidden rounded-xl border border-dashed transition',
                dragging ? 'border-accent/60 bg-accent/[0.06]' : 'border-white/[0.12]',
              )}
            >
              <button
                type="button"
                onClick={browse}
                aria-label="Upload to assets and attach"
                title="Upload to assets"
                className="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10.5px] font-medium text-white/45 transition hover:bg-white/[0.05] hover:text-white"
              >
                <UploadIcon className="size-3.5" />
                Upload
              </button>
              <span className="h-px bg-white/[0.08]" aria-hidden />
              <button
                type="button"
                onClick={onChoose}
                aria-label="Choose from assets"
                title="Choose from assets"
                className="flex flex-1 flex-col items-center justify-center gap-0.5 text-[10.5px] font-medium text-white/45 transition hover:bg-white/[0.05] hover:text-white"
              >
                <LibraryBig className="size-3.5" />
                Assets
              </button>
            </div>
          )}
        </div>
      )}

      {items.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 px-1 text-[11px] text-white/35 tabular-nums">
          <span className={cn(counts.image >= config.limits.images && 'text-amber-300/80')}>
            {counts.image}/{config.limits.images} images
          </span>
          <span className={cn(counts.video >= config.limits.videos && 'text-amber-300/80')}>
            {counts.video}/{config.limits.videos} videos
            {seconds.video > 0 && <span className="text-white/25"> · {formatSeconds(seconds.video, 1)} s</span>}
          </span>
          <span className={cn(counts.audio >= config.limits.audios && 'text-amber-300/80')}>
            {counts.audio}/{config.limits.audios} audio
            {seconds.audio > 0 && <span className="text-white/25"> · {formatSeconds(seconds.audio, 1)} s</span>}
          </span>
          <span className={cn('ml-auto', full && 'text-amber-300/80')}>
            {items.length}/{config.limits.total}
          </span>
        </div>
      )}
      {warnings.length > 0 && (
        <ul className="mt-2 space-y-1 rounded-xl border border-amber-400/20 bg-amber-400/[0.05] px-3 py-2 text-[11.5px] leading-snug text-amber-100/85">
          {warnings.map((w) => (
            <li key={w} className="flex items-start gap-1.5">
              <AlertTriangle className="mt-px size-3 shrink-0 text-amber-300" />
              {w}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

