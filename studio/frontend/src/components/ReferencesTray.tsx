import { useEffect, useRef, useState } from 'react'
import { AlertTriangle, Film, Plus, Upload as UploadIcon, X } from 'lucide-react'
import type { Config } from '../api'
import type { RefItem } from '../hooks/useComposer'
import { cn, formatDuration, sanitizeName } from '../lib/utils'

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
    <label className="group/name flex h-6 items-center rounded-md px-1 text-[11.5px] transition-colors focus-within:bg-white/[0.06] hover:bg-white/[0.04]">
      <span className="text-accent/70">@</span>
      <input
        value={draft}
        aria-label={label}
        maxLength={32}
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

export function RefThumb({ item, className }: { item: RefItem; className?: string }) {
  if (item.kind === 'audio') {
    return (
      <div className={cn('flex flex-col items-center justify-center gap-1.5 bg-gradient-to-br from-violet-500/15 to-sky-500/10 text-violet-200/80', className)}>
        <Waveform seed={item.filename} />
        <span className="text-[10.5px] font-medium text-white/60 tabular-nums">{formatDuration(item.duration)}</span>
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
          <Film className="size-2.5" />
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
  onAdd: (files: FileList | File[]) => void
  onRemove: (key: string) => void
  onRename: (key: string, name: string) => void
}

export function ReferencesTray({ items, config, onAdd, onRemove, onRename }: Props) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const depth = useRef(0)
  const counts = { image: 0, video: 0, audio: 0 }
  items.forEach((i) => counts[i.kind]++)
  const full = items.length >= config.limits.total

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
        <button
          type="button"
          onClick={browse}
          className={cn(
            'group flex w-full flex-col items-center justify-center gap-2 rounded-2xl border border-dashed px-4 py-6 text-center transition',
            dragging ? 'border-accent/60 bg-accent/[0.06]' : 'border-white/[0.12] bg-white/[0.015] hover:border-white/25 hover:bg-white/[0.035]',
          )}
        >
          <span className="flex size-9 items-center justify-center rounded-xl bg-white/[0.06] text-white/60 transition group-hover:scale-105 group-hover:text-white">
            <UploadIcon className="size-4" />
          </span>
          <span className="text-[13px] font-medium text-white/75">Drop references or click to upload</span>
          <span className="text-[11.5px] text-white/35">
            Up to {config.limits.images} images · {config.limits.videos} videos · {config.limits.audios} audio
          </span>
        </button>
      ) : (
        <div className="grid grid-cols-4 gap-2">
          {items.map((item) => (
            <div key={item.key} className="group/ref animate-pop-in min-w-0">
              <div className="relative aspect-square overflow-hidden rounded-xl border border-white/[0.08]">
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
                <button
                  type="button"
                  onClick={() => onRemove(item.key)}
                  aria-label={`Remove @${item.name}`}
                  className="absolute top-1 right-1 flex size-5 items-center justify-center rounded-full bg-black/70 text-white/80 opacity-0 backdrop-blur transition group-hover/ref:opacity-100 hover:bg-white hover:text-black focus-visible:opacity-100"
                >
                  <X className="size-3" />
                </button>
              </div>
              <NameField value={item.name} label={`Reference name for ${item.filename}`} onCommit={(v) => onRename(item.key, v)} />
            </div>
          ))}
          {!full && (
            <div>
              <button
                type="button"
                onClick={browse}
                aria-label="Add reference"
                className={cn(
                  'flex aspect-square w-full items-center justify-center rounded-xl border border-dashed text-white/40 transition hover:border-white/25 hover:bg-white/[0.04] hover:text-white',
                  dragging ? 'border-accent/60 text-accent' : 'border-white/[0.12]',
                )}
              >
                <Plus className="size-5" />
              </button>
            </div>
          )}
        </div>
      )}

      {items.length > 0 && (
        <div className="mt-2 flex gap-3 px-1 text-[11px] text-white/35 tabular-nums">
          <span className={cn(counts.image >= config.limits.images && 'text-amber-300/80')}>
            {counts.image}/{config.limits.images} images
          </span>
          <span className={cn(counts.video >= config.limits.videos && 'text-amber-300/80')}>
            {counts.video}/{config.limits.videos} videos
          </span>
          <span className={cn(counts.audio >= config.limits.audios && 'text-amber-300/80')}>
            {counts.audio}/{config.limits.audios} audio
          </span>
          <span className={cn('ml-auto', full && 'text-amber-300/80')}>
            {items.length}/{config.limits.total}
          </span>
        </div>
      )}
    </div>
  )
}
