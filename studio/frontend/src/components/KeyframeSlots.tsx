import { useRef, useState } from 'react'
import { AlertTriangle, ImagePlus, X } from 'lucide-react'
import type { KeyframeSlot, RefItem } from '../hooks/useComposer'
import { cn } from '../lib/utils'
import { ProgressRing } from './ReferencesTray'

function Slot({
  label,
  item,
  onFile,
  onClear,
}: {
  label: string
  item: RefItem | null
  onFile: (f: File) => void
  onClear: () => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)

  return (
    <div className="min-w-0 flex-1">
      <div
        onDragOver={(e) => {
          if (!e.dataTransfer.types.includes('Files')) return
          e.preventDefault()
          e.stopPropagation()
          setOver(true)
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault()
          e.stopPropagation()
          setOver(false)
          const f = e.dataTransfer.files[0]
          if (f) onFile(f)
        }}
        className={cn(
          'group/slot relative aspect-video overflow-hidden rounded-xl border transition',
          item ? 'border-white/10' : 'border-dashed',
          over ? 'border-accent/60 bg-accent/[0.06]' : !item && 'border-white/[0.12] hover:border-white/25 hover:bg-white/[0.03]',
        )}
      >
        <input
          ref={inputRef}
          type="file"
          accept="image/*"
          hidden
          onChange={(e) => {
            const f = e.target.files?.[0]
            if (f) onFile(f)
            e.target.value = ''
          }}
        />
        {item?.previewUrl ? (
          <img src={item.previewUrl} alt={`${label}: ${item.filename}`} className="size-full object-cover" />
        ) : item ? (
          <div className="flex size-full items-center justify-center px-2 text-center text-[11px] text-white/45">{item.filename}</div>
        ) : null}
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          aria-label={item ? `Replace ${label.toLowerCase()}` : `Add ${label.toLowerCase()}`}
          className={cn(
            'absolute inset-0 flex flex-col items-center justify-center gap-1 text-[11.5px] transition',
            item ? 'bg-black/0 text-transparent hover:bg-black/40 hover:text-white/85 focus-visible:bg-black/40 focus-visible:text-white/85' : 'text-white/40 hover:text-white/80',
          )}
        >
          <ImagePlus className="size-4" />
          <span className="font-medium">{item ? 'Replace' : label}</span>
        </button>
        {item?.status === 'uploading' && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/55">
            <ProgressRing value={item.progress} />
          </div>
        )}
        {item?.status === 'error' && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-1 bg-rose-950/70 text-[11px] text-rose-200">
            <AlertTriangle className="size-3.5" /> Upload failed
          </div>
        )}
        {item && (
          <button
            type="button"
            onClick={onClear}
            aria-label={`Remove ${label.toLowerCase()}`}
            className="absolute top-1.5 right-1.5 flex size-5 items-center justify-center rounded-full bg-black/70 text-white/80 opacity-0 backdrop-blur transition group-hover/slot:opacity-100 hover:bg-white hover:text-black focus-visible:opacity-100"
          >
            <X className="size-3" />
          </button>
        )}
      </div>
      {item && <div className="mt-1.5 truncate px-0.5 text-[11px] text-white/40">{label}</div>}
    </div>
  )
}

export function KeyframeSlots({
  start,
  end,
  onSet,
}: {
  start: RefItem | null
  end: RefItem | null
  onSet: (slot: KeyframeSlot, file: File | null) => void
}) {
  return (
    <div className="flex gap-3">
      <Slot label="Start frame" item={start} onFile={(f) => onSet('start', f)} onClear={() => onSet('start', null)} />
      <Slot label="End frame" item={end} onFile={(f) => onSet('end', f)} onClear={() => onSet('end', null)} />
    </div>
  )
}
