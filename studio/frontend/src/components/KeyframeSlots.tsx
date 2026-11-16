import { useRef, useState } from 'react'
import { AlertTriangle, LibraryBig, Upload as UploadIcon, X } from 'lucide-react'
import type { KeyframeSlot, RefItem } from '../hooks/useComposer'
import { cn } from '../lib/utils'
import { ProgressRing } from './ReferencesTray'

const slotBtn =
  'inline-flex h-7 items-center gap-1 rounded-lg border px-2 text-[11px] font-medium backdrop-blur transition focus-visible:opacity-100 touch:h-10 max-sm:w-10 max-sm:justify-center max-sm:px-0'

function Slot({
  label,
  item,
  onFile,
  onChoose,
  onClear,
}: {
  label: string
  item: RefItem | null
  onFile: (f: File) => void
  onChoose: () => void
  onClear: () => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const lower = label.toLowerCase()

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
          over ? 'border-accent/60 bg-accent/[0.06]' : !item && 'border-white/[0.12] bg-white/[0.015]',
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

        <div
          className={cn(
            'absolute inset-0 flex flex-col items-center justify-center gap-1.5 transition',
            item &&
              'bg-black/0 opacity-0 group-focus-within/slot:bg-black/50 group-focus-within/slot:opacity-100 group-hover/slot:bg-black/50 group-hover/slot:opacity-100 touch:bg-black/40 touch:opacity-100',
          )}
        >
          <span className={cn('text-[11.5px] font-medium', item ? 'text-white/80' : over ? 'text-accent' : 'text-white/45')}>
            {over ? 'Drop image' : item ? `Replace ${lower}` : label}
          </span>
          <div className="flex gap-1.5">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              aria-label={`${item ? 'Replace' : 'Add'} ${lower}: upload to assets`}
              title="Upload to assets"
              className={cn(slotBtn, 'border-white/10 bg-white/[0.06] text-white/70 hover:bg-white/15 hover:text-white')}
            >
              <UploadIcon className="size-3" /> <span className="max-sm:hidden">Upload</span>
            </button>
            <button
              type="button"
              onClick={onChoose}
              aria-label={`${item ? 'Replace' : 'Add'} ${lower}: choose from assets`}
              title="Choose from assets"
              className={cn(slotBtn, 'border-white/10 bg-white/[0.06] text-white/70 hover:bg-white/15 hover:text-white')}
            >
              <LibraryBig className="size-3" /> <span className="max-sm:hidden">Assets</span>
            </button>
          </div>
        </div>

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
            aria-label={`Remove ${lower}`}
            className="absolute top-1.5 right-1.5 flex size-5 items-center justify-center rounded-full bg-black/70 text-white/80 opacity-0 backdrop-blur transition group-hover/slot:opacity-100 hover:bg-white hover:text-black focus-visible:opacity-100 touch:size-8 touch:opacity-100"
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
  onChoose,
}: {
  start: RefItem | null
  end: RefItem | null
  onSet: (slot: KeyframeSlot, file: File | null) => void
  onChoose: (slot: KeyframeSlot) => void
}) {
  return (
    <div className="flex gap-3">
      <Slot label="Start frame" item={start} onFile={(f) => onSet('start', f)} onChoose={() => onChoose('start')} onClear={() => onSet('start', null)} />
      <Slot label="End frame" item={end} onFile={(f) => onSet('end', f)} onChoose={() => onChoose('end')} onClear={() => onSet('end', null)} />
    </div>
  )
}
