import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  AudioLines,
  Film,
  Image as ImageIcon,
  LibraryBig,
  Loader2,
  Pencil,
  Plus,
  RotateCcw,
  Scissors,
  Trash2,
  Upload as UploadIcon,
  X,
} from 'lucide-react'
import { api, ApiError, type Asset, type UploadKind } from '../api'
import type { AssetsApi } from '../hooks/useAssets'
import { fileKind, type Remaining } from '../hooks/useComposer'
import { cn, formatBytes, formatDuration, formatSeconds, NAME_MAX, sanitizeName } from '../lib/utils'
import type { Notify } from './Toast'
import { ProgressRing, Waveform } from './ReferencesTray'
import { CheckMark, Segmented, useModal } from './ui'

/** Pick request from the cinematic studio; the picked assets go to `onPick` instead of the composer. */
export interface StudioPickRequest {
  mode: 'pick'
  target: 'studio'
  title: string
  kinds: UploadKind[]
  multiple: boolean
  /** Upload ids already in use (shown as attached, not selectable). */
  exclude?: string[]
  confirmLabel?: string
  onPick: (assets: Asset[]) => void
}

export type LibraryRequest = { mode: 'browse' } | { mode: 'pick'; target: 'references' | 'start' | 'end' } | StudioPickRequest

type Filter = 'all' | UploadKind

interface Pending {
  key: string
  filename: string
  kind: UploadKind
  progress: number
  previewUrl: string | null
}

interface Props {
  request: LibraryRequest
  library: AssetsApi
  /** Free reference slots in the composer. */
  remaining: Remaining
  /** Upload ids already attached as references. */
  attachedIds: Set<string>
  notify: Notify
  onClose: () => void
  onPick: (assets: Asset[]) => void
  onAttach: (asset: Asset) => void
  onClip: (asset: Asset) => void
}

const KIND_WORD: Record<UploadKind, [string, string]> = {
  image: ['image', 'images'],
  video: ['video', 'videos'],
  audio: ['audio clip', 'audio clips'],
}
const ACCEPT = 'image/*,video/*,audio/*'

let pendingCounter = 0

function plural(n: number, kind: UploadKind) {
  return `${n} ${KIND_WORD[kind][n === 1 ? 0 : 1]}`
}

function AssetThumb({ asset, active }: { asset: Asset; active: boolean }) {
  const [failed, setFailed] = useState(false)
  if (asset.kind === 'audio') {
    return (
      <div className="flex size-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-violet-500/20 via-violet-500/5 to-sky-500/15 text-violet-200/80">
        <Waveform seed={asset.id} bars={26} className="h-9" />
      </div>
    )
  }
  const poster = asset.thumb_url ?? (asset.kind === 'image' ? asset.url : null)
  return (
    <div className="relative size-full bg-white/[0.03]">
      {poster && !failed ? (
        <img src={poster} alt="" loading="lazy" draggable={false} onError={() => setFailed(true)} className="size-full object-cover" />
      ) : (
        <div className="flex size-full items-center justify-center text-white/25">
          {asset.kind === 'video' ? <Film className="size-6" /> : <ImageIcon className="size-6" />}
        </div>
      )}
      {asset.kind === 'video' && active && asset.url && (
        <video src={asset.url} muted loop autoPlay playsInline preload="auto" className="animate-fade-in absolute inset-0 size-full object-cover" />
      )}
    </div>
  )
}

function AssetName({ asset, onRenamed, notify }: { asset: Asset; onRenamed: (a: Asset) => void; notify: Notify }) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(asset.name)
  const [saving, setSaving] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!editing) setDraft(asset.name)
  }, [asset.name, editing])
  useEffect(() => {
    if (editing) inputRef.current?.select()
  }, [editing])

  const commit = async () => {
    const next = sanitizeName(draft).slice(0, NAME_MAX)
    setEditing(false)
    if (!next || next === asset.name) {
      setDraft(asset.name)
      return
    }
    setSaving(true)
    try {
      onRenamed(await api.renameAsset(asset.id, next))
    } catch (e) {
      setDraft(asset.name)
      notify(`Couldn't rename: ${e instanceof Error ? e.message : 'unknown error'}`, 'error')
    } finally {
      setSaving(false)
    }
  }

  if (editing) {
    return (
      <input
        ref={inputRef}
        value={draft}
        maxLength={NAME_MAX}
        aria-label={`New name for ${asset.name}`}
        spellCheck={false}
        onChange={(e) => setDraft(sanitizeName(e.target.value.replace(/\s/g, '-')))}
        onBlur={() => void commit()}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault()
            e.currentTarget.blur()
          } else if (e.key === 'Escape') {
            e.preventDefault()
            e.stopPropagation()
            setDraft(asset.name)
            setEditing(false)
          }
        }}
        className="h-6 w-full min-w-0 rounded-md bg-white/[0.08] px-1.5 text-[12.5px] font-medium text-white outline-none ring-1 ring-accent/50 touch:h-8"
      />
    )
  }
  return (
    <button
      type="button"
      onClick={() => setEditing(true)}
      title="Rename"
      aria-label={`Rename ${asset.name}`}
      className="group/name flex h-6 w-full min-w-0 items-center gap-1 rounded-md px-1.5 text-left text-[12.5px] font-medium text-white/80 transition hover:bg-white/[0.05] hover:text-white touch:h-8"
    >
      <span className="truncate">{asset.name}</span>
      {saving ? (
        <Loader2 className="size-3 shrink-0 animate-spin text-white/40" />
      ) : (
        <Pencil className="size-3 shrink-0 text-white/0 transition group-hover/name:text-white/40 group-focus-visible/name:text-white/40 touch:text-white/35" />
      )}
    </button>
  )
}

function metaLine(a: Asset): string {
  const parts: string[] = []
  if (a.width && a.height) parts.push(`${a.width}×${a.height}`)
  if (a.kind !== 'image' && a.duration_s != null) parts.push(`${formatSeconds(a.duration_s, 1)} s`)
  const size = formatBytes(a.size)
  if (size) parts.push(size)
  return parts.join(' · ') || a.filename
}

interface CardProps {
  asset: Asset
  picking: boolean
  selected: boolean
  disabledReason: string | null
  attached: boolean
  canAttach: boolean
  error: string | undefined
  notify: Notify
  onToggle: () => void
  onAttach: () => void
  onClip: () => void
  onDelete: () => void
  onRenamed: (a: Asset) => void
  onDismissError: () => void
}

function AssetCard({
  asset,
  picking,
  selected,
  disabledReason,
  attached,
  canAttach,
  error,
  notify,
  onToggle,
  onAttach,
  onClip,
  onDelete,
  onRenamed,
  onDismissError,
}: CardProps) {
  const [hover, setHover] = useState(false)
  const clippable = asset.kind !== 'image'
  const disabled = picking && !!disabledReason && !selected
  const durationBadge = asset.kind !== 'image' && asset.duration_s != null

  return (
    <div
      className="group/asset animate-pop-in relative min-w-0"
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      onFocus={() => setHover(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node)) setHover(false)
      }}
    >
      <div
        className={cn(
          'relative aspect-[4/3] overflow-hidden rounded-xl border bg-raised transition duration-150',
          selected ? 'border-accent/80 shadow-[0_0_0_2px_rgb(198_255_61/0.35)]' : 'border-white/[0.07] group-hover/asset:border-white/20',
        )}
      >
        <div className={cn('size-full transition', disabled && 'opacity-35 grayscale-[40%]')}>
          <AssetThumb asset={asset} active={hover} />
        </div>
        <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/55 via-transparent to-black/35 opacity-0 transition-opacity duration-200 group-focus-within/asset:opacity-100 group-hover/asset:opacity-100" />

        {picking && (
          <button
            type="button"
            role="checkbox"
            aria-checked={selected}
            aria-disabled={disabled || undefined}
            aria-label={`Select ${asset.name}${disabledReason && !selected ? ` (${disabledReason})` : ''}`}
            title={disabled ? (disabledReason ?? undefined) : undefined}
            onClick={() => !disabled && onToggle()}
            className={cn('absolute inset-0 flex items-start p-2', disabled ? 'cursor-not-allowed' : 'cursor-pointer')}
          >
            <CheckMark checked={selected} className={cn(disabled && 'opacity-40')} />
          </button>
        )}

        <div className="pointer-events-none absolute bottom-2 left-2 flex items-center gap-1">
          {durationBadge && (
            <span className="flex items-center gap-1 rounded bg-black/65 px-1.5 py-px text-[10.5px] font-medium text-white/85 tabular-nums backdrop-blur">
              {asset.kind === 'video' ? <Film className="size-2.5" /> : <AudioLines className="size-2.5" />}
              {formatDuration(asset.duration_s)}
            </span>
          )}
          {asset.clip && (
            <span
              className="flex items-center gap-1 rounded bg-black/65 px-1.5 py-px text-[10.5px] font-medium text-accent/90 tabular-nums backdrop-blur"
              title={`Clipped ${formatSeconds(asset.clip.start_s, 1)}–${formatSeconds(asset.clip.end_s, 1)} s of the original`}
            >
              <Scissors className="size-2.5" />
              clip
            </span>
          )}
        </div>
        {attached && (
          <span className="pointer-events-none absolute top-2 left-2 rounded bg-accent/90 px-1.5 py-px text-[10px] font-semibold text-accent-ink" style={picking ? { left: 32 } : undefined}>
            Attached
          </span>
        )}

        <div className="absolute top-2 right-2 flex items-center gap-1 opacity-0 transition duration-150 group-focus-within/asset:opacity-100 group-hover/asset:opacity-100 touch:top-1.5 touch:right-1.5 touch:opacity-100">
          {!picking && canAttach && (
            <button
              type="button"
              onClick={onAttach}
              aria-label={`Attach ${asset.name} as a reference`}
              title="Attach as reference"
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-white/[0.08] bg-black/50 px-2 text-[12px] font-medium text-white/85 backdrop-blur transition hover:border-accent/40 hover:bg-accent/15 hover:text-accent touch:size-10 touch:justify-center touch:px-0"
            >
              <Plus className="size-3.5" />
            </button>
          )}
          {clippable && (
            <button
              type="button"
              onClick={onClip}
              aria-label={`Clip ${asset.name}`}
              title="Clip"
              className="inline-flex size-8 items-center justify-center rounded-lg border border-white/[0.08] bg-black/50 text-white/85 backdrop-blur transition hover:border-white/20 hover:bg-white/10 hover:text-white touch:size-10"
            >
              <Scissors className="size-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={onDelete}
            aria-label={`Delete ${asset.name}`}
            title="Delete"
            className="inline-flex size-8 items-center justify-center rounded-lg border border-white/[0.08] bg-black/50 text-white/75 backdrop-blur transition hover:border-rose-400/40 hover:bg-rose-500/20 hover:text-rose-200 touch:size-10"
          >
            <Trash2 className="size-3.5" />
          </button>
        </div>

        {error && (
          <div role="alert" className="animate-fade-in absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-rose-950/85 p-3 text-center backdrop-blur-sm">
            <AlertTriangle className="size-4 text-rose-300" />
            <p className="line-clamp-4 text-[11.5px] leading-snug text-rose-100/90" title={error}>
              {error}
            </p>
            <button
              type="button"
              onClick={onDismissError}
              className="mt-0.5 rounded-md bg-white/10 px-2 py-0.5 text-[11px] font-medium text-white/85 transition hover:bg-white/20"
            >
              OK
            </button>
          </div>
        )}
      </div>
      <div className="mt-1.5 min-w-0">
        <AssetName asset={asset} onRenamed={onRenamed} notify={notify} />
        <div className="truncate px-1.5 text-[11px] text-white/35 tabular-nums" title={asset.filename}>
          {metaLine(asset)}
        </div>
      </div>
    </div>
  )
}

/** Names the asset and what deleting means; the only way an asset leaves the library. */
function ConfirmDelete({ asset, purge, onCancel, onConfirm }: { asset: Asset; purge: boolean; onCancel: () => void; onConfirm: () => void }) {
  const keep = useRef<HTMLButtonElement>(null)
  useEffect(() => keep.current?.focus(), [])
  const length = asset.duration_s ? ` · ${formatDuration(asset.duration_s)}` : ''
  return (
    <div className="animate-fade-in fixed inset-0 z-20 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm" role="presentation" onClick={onCancel}>
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-delete-title"
        aria-describedby="confirm-delete-text"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.key === 'Escape' && (e.stopPropagation(), onCancel())}
        className="animate-pop-in w-full max-w-sm rounded-2xl border border-white/10 bg-[#18181b] p-5 shadow-2xl shadow-black"
      >
        <h3 id="confirm-delete-title" className="text-[15px] font-semibold text-white/90">
          {purge ? 'Delete for good?' : 'Move to Trash?'}
        </h3>
        <p className="mt-1 truncate text-[13px] font-medium text-white/75" title={asset.name}>
          “{asset.name}”
          <span className="font-normal text-white/40">
            {' '}
            · {asset.kind}
            {length}
          </span>
        </p>
        <p id="confirm-delete-text" className="mt-2 text-[12.5px] leading-relaxed text-white/50">
          {purge
            ? 'The file is removed from the server and cannot be recovered.'
            : 'You can restore it from Trash for 7 days. Clips already made from it stay in your library.'}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button
            ref={keep}
            type="button"
            onClick={onCancel}
            className="inline-flex h-9 items-center rounded-xl px-3.5 text-[13px] font-medium text-white/70 transition hover:bg-white/[0.08] hover:text-white touch:h-11"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-rose-500/90 px-3.5 text-[13px] font-semibold text-white transition hover:bg-rose-500 touch:h-11"
          >
            <Trash2 className="size-3.5" /> {purge ? 'Delete for good' : 'Move to Trash'}
          </button>
        </div>
      </div>
    </div>
  )
}

function daysLeft(iso: string | null | undefined): string {
  if (!iso) return ''
  const days = Math.max(0, Math.ceil((Date.parse(iso) - Date.now()) / 86400e3))
  return days <= 1 ? 'deleted within a day' : `deleted in ${days} days`
}

function TrashList({ items, onRestore, onPurge }: { items: Asset[] | null; onRestore: (a: Asset) => void; onPurge: (a: Asset) => void }) {
  if (items === null) return <div className="py-10 text-center text-[13px] text-white/40">Loading Trash…</div>
  if (!items.length)
    return (
      <div className="flex h-full min-h-[220px] flex-col items-center justify-center gap-2 text-center">
        <Trash2 className="size-5 text-white/30" />
        <p className="text-[13px] text-white/55">Trash is empty</p>
        <p className="max-w-xs text-[12px] text-white/35">Deleted assets wait here for 7 days before they are removed for good.</p>
      </div>
    )
  return (
    <ul className="divide-y divide-white/[0.06] rounded-xl border border-white/[0.07]">
      {items.map((a) => (
        <li key={a.id} className="flex items-center gap-3 px-3 py-2.5">
          <div className="size-12 shrink-0 overflow-hidden rounded-lg bg-white/[0.05]">
            {a.thumb_url && <img src={a.thumb_url} alt="" className="size-full object-cover opacity-70" />}
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] text-white/80">{a.name}</div>
            <div className="text-[11.5px] text-white/40">
              {a.kind}
              {a.duration_s ? ` · ${formatDuration(a.duration_s)}` : ''} · {daysLeft(a.purge_at)}
            </div>
          </div>
          <button
            type="button"
            onClick={() => onRestore(a)}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-white/[0.08] px-2.5 text-[12px] font-medium text-white/85 transition hover:bg-white/15 touch:h-10"
          >
            <RotateCcw className="size-3.5" /> Restore
          </button>
          <button
            type="button"
            onClick={() => onPurge(a)}
            aria-label={`Delete ${a.name} for good`}
            title="Delete for good"
            className="inline-flex size-8 items-center justify-center rounded-lg text-white/45 transition hover:bg-rose-500/20 hover:text-rose-200 touch:size-10"
          >
            <Trash2 className="size-3.5" />
          </button>
        </li>
      ))}
    </ul>
  )
}

function PendingCard({ item }: { item: Pending }) {
  return (
    <div className="animate-pop-in min-w-0">
      <div className="relative aspect-[4/3] overflow-hidden rounded-xl border border-white/[0.07] bg-raised">
        {item.previewUrl && item.kind === 'image' && <img src={item.previewUrl} alt="" className="size-full object-cover opacity-60" />}
        {item.previewUrl && item.kind === 'video' && <video src={item.previewUrl} muted playsInline preload="metadata" className="size-full object-cover opacity-60" />}
        {item.kind === 'audio' && <div className="skeleton-shimmer size-full" />}
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-black/45">
          <ProgressRing value={item.progress} size={32} />
          <span className="text-[11px] font-medium text-white/70 tabular-nums">{Math.round(item.progress * 100)}%</span>
        </div>
      </div>
      <div className="mt-1.5 truncate px-1.5 text-[12.5px] text-white/50">{item.filename}</div>
      <div className="px-1.5 text-[11px] text-white/30">Uploading…</div>
    </div>
  )
}

export function AssetLibrary({ request, library, remaining, attachedIds, notify, onClose, onPick, onAttach, onClip }: Props) {
  const dialogRef = useModal<HTMLDivElement>(onClose)
  const inputRef = useRef<HTMLInputElement>(null)
  const picking = request.mode === 'pick'
  const studio = request.mode === 'pick' && request.target === 'studio' ? request : null
  const keyframe = request.mode === 'pick' && (request.target === 'start' || request.target === 'end')
  const allowed: UploadKind[] = keyframe ? ['image'] : studio ? studio.kinds : ['image', 'video', 'audio']
  const single = keyframe || (!!studio && !studio.multiple)
  const excluded = useMemo(() => new Set(studio?.exclude ?? []), [studio])
  const isAttached = (id: string) => (studio ? excluded.has(id) : attachedIds.has(id))
  const [filter, setFilter] = useState<Filter>(allowed.length === 1 ? allowed[0] : 'all')
  const [selected, setSelected] = useState<Asset[]>([])
  const [pending, setPending] = useState<Pending[]>([])
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [dragging, setDragging] = useState(false)
  const [confirm, setConfirm] = useState<{ asset: Asset; purge: boolean } | null>(null)
  const [showTrash, setShowTrash] = useState(false)
  const [trash, setTrash] = useState<Asset[] | null>(null)
  const depth = useRef(0)
  const { assets, status, error, refresh, upsert, removeLocal } = library

  useEffect(() => {
    void refresh()
  }, [refresh])

  const loadTrash = () =>
    api.listTrash().then(setTrash, () => setTrash((t) => t ?? []))
  useEffect(() => {
    if (!picking) void loadTrash()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [picking])

  useEffect(() => {
    const ids = Object.keys(errors)
    if (!ids.length) return
    const t = setTimeout(() => setErrors({}), 7000)
    return () => clearTimeout(t)
  }, [errors])

  const studioKinds = studio?.kinds
  const counts = useMemo(() => {
    const c = { all: assets.length, image: 0, video: 0, audio: 0 }
    assets.forEach((a) => c[a.kind]++)
    if (studioKinds) c.all = studioKinds.reduce((n, k) => n + c[k], 0)
    return c
  }, [assets, studioKinds])
  const visible = useMemo(
    () => (filter === 'all' ? (studioKinds ? assets.filter((a) => studioKinds.includes(a.kind)) : assets) : assets.filter((a) => a.kind === filter)),
    [assets, filter, studioKinds],
  )

  /** Why `asset` can't be added to `current` selection, or null if it can. */
  const blockReason = (asset: Asset, current: Asset[]): string | null => {
    if (request.mode !== 'pick') return null
    if (keyframe) return asset.kind === 'image' ? null : 'Keyframes must be images'
    if (studio) {
      if (!studio.kinds.includes(asset.kind)) return `Only ${studio.kinds.map((k) => KIND_WORD[k][1]).join(' or ')} here`
      if (excluded.has(asset.id)) return 'Already added'
      return null
    }
    if (attachedIds.has(asset.id)) return 'Already attached'
    if (current.length >= remaining.total) return remaining.total === 0 ? 'Reference limit reached' : `Only ${remaining.total} more allowed`
    const sameKind = current.filter((a) => a.kind === asset.kind).length
    if (sameKind >= remaining[asset.kind]) return `No ${KIND_WORD[asset.kind][1]} slots left`
    return null
  }

  const toggle = (asset: Asset) => {
    setSelected((cur) => {
      if (cur.some((a) => a.id === asset.id)) return cur.filter((a) => a.id !== asset.id)
      if (single) return blockReason(asset, []) ? cur : [asset]
      return blockReason(asset, cur) ? cur : [...cur, asset]
    })
  }

  const uploadFiles = (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      const kind = fileKind(file)
      if (!kind) {
        notify(`“${file.name}” isn't an image, video or audio file.`, 'info')
        continue
      }
      const key = `p${pendingCounter++}`
      const previewUrl = kind === 'audio' ? null : URL.createObjectURL(file)
      setPending((p) => [{ key, filename: file.name, kind, progress: 0, previewUrl }, ...p])
      const done = () => {
        setPending((p) => p.filter((x) => x.key !== key))
        if (previewUrl) setTimeout(() => URL.revokeObjectURL(previewUrl), 2000)
      }
      api
        .uploadAsset(file, (progress) => setPending((p) => p.map((x) => (x.key === key ? { ...x, progress } : x))))
        .then((asset) => {
          done()
          upsert(asset)
          if (request.mode === 'pick') {
            setSelected((cur) => {
              if (single) return blockReason(asset, []) ? cur : [asset]
              return blockReason(asset, cur) ? cur : [...cur, asset]
            })
          }
        })
        .catch((e: unknown) => {
          done()
          notify(`Couldn't upload “${file.name}”: ${e instanceof Error ? e.message : 'Upload failed'}`, 'error')
        })
    }
  }

  const restore = async (asset: Asset) => {
    try {
      const back = await api.restoreAsset(asset.id)
      upsert(back)
      setTrash((t) => (t ?? []).filter((a) => a.id !== asset.id))
      notify(`Restored “${asset.name}”`, 'success')
    } catch (e) {
      notify(`Couldn't restore “${asset.name}”: ${e instanceof Error ? e.message : 'failed'}`, 'error')
    }
  }

  const purge = async (asset: Asset) => {
    try {
      await api.purgeAsset(asset.id)
      setTrash((t) => (t ?? []).filter((a) => a.id !== asset.id))
      notify(`Deleted “${asset.name}” for good`, 'success')
    } catch (e) {
      notify(`Couldn't delete “${asset.name}”: ${e instanceof Error ? e.message : 'failed'}`, 'error')
    }
  }

  const remove = async (asset: Asset) => {
    try {
      await api.deleteAsset(asset.id)
      removeLocal(asset.id)
      setSelected((cur) => cur.filter((a) => a.id !== asset.id))
      setTrash((t) => [{ ...asset, deleted_at: new Date().toISOString() }, ...(t ?? [])])
      notify(`Moved “${asset.name}” to Trash`, 'success', { label: 'Undo', onClick: () => void restore(asset) })
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Could not delete asset'
      if (e instanceof ApiError && e.status === 409) setErrors((m) => ({ ...m, [asset.id]: msg }))
      else notify(`Couldn't delete “${asset.name}”: ${msg}`, 'error')
    }
  }

  const title = !picking
    ? 'Assets'
    : studio
      ? studio.title
      : keyframe
        ? `Choose ${request.target === 'start' ? 'start' : 'end'} frame`
        : 'Choose references'
  let subtitle: string
  if (!picking) subtitle = 'Your uploads and clips, saved across sessions'
  else if (studio) subtitle = `Pick ${studio.multiple ? '' : 'one '}${studio.kinds.map((k) => KIND_WORD[k][studio.multiple ? 1 : 0]).join(' or ')}`
  else if (keyframe) subtitle = 'Pick one image'
  else if (remaining.total === 0) subtitle = 'Reference limit reached — remove one in the composer to add more'
  else {
    const kinds = (['image', 'video', 'audio'] as const).filter((k) => remaining[k] > 0).map((k) => plural(remaining[k], k))
    subtitle = `Up to ${remaining.total} more · ${kinds.join(' · ')}`
  }

  const allTabs: Array<{ value: UploadKind; label: string }> = [
    { value: 'image', label: 'Images' },
    { value: 'video', label: 'Videos' },
    { value: 'audio', label: 'Audio' },
  ]
  const kindTabs = allTabs.filter((t) => allowed.includes(t.value))
  const tabs: Array<{ value: Filter; label: string }> = kindTabs.length > 1 ? [{ value: 'all', label: 'All' }, ...kindTabs] : kindTabs
  const accept = allowed.map((k) => `${k}/*`).join(',')
  const emptyWord = filter === 'all' ? 'assets' : filter === 'audio' ? 'audio' : `${filter}s`

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center p-3 sm:p-6 sheet:bottom-(--footer-h) sheet:p-0!" role="presentation">
      <div className="animate-fade-in absolute inset-0 bg-black/75 backdrop-blur-md" onClick={onClose} />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="asset-library-title"
        tabIndex={-1}
        className="animate-pop-in relative flex h-[min(880px,100%)] w-full max-w-[1240px] flex-col overflow-hidden rounded-3xl border border-white/10 bg-[#0f0f11] shadow-2xl shadow-black outline-none sheet:h-full! sheet:rounded-none! sheet:border-0! sheet:pt-[env(safe-area-inset-top)] sheet:pr-[env(safe-area-inset-right)] sheet:pl-[env(safe-area-inset-left)]"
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
          if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files)
        }}
      >
        <input
          ref={inputRef}
          type="file"
          accept={picking ? accept : ACCEPT}
          multiple={!single}
          hidden
          onChange={(e) => {
            if (e.target.files?.length) uploadFiles(e.target.files)
            e.target.value = ''
          }}
        />

        <header className="flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-white/[0.06] px-5 py-3.5 max-sm:gap-x-2 max-sm:px-4 max-sm:py-3">
          <div className="mr-auto flex min-w-0 items-center gap-3 max-sm:flex-1 max-sm:basis-0">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-white/[0.06] text-white/70 max-sm:hidden">
              <LibraryBig className="size-4" />
            </span>
            <div className="min-w-0">
              <h2 id="asset-library-title" className="flex items-baseline gap-2 text-[15px] font-semibold tracking-tight text-white/90">
                {title}
                {!picking && status === 'ready' && <span className="text-[12px] font-normal text-white/35 tabular-nums">{assets.length}</span>}
              </h2>
              <p className={cn('truncate text-[11.5px]', picking && remaining.total === 0 && !keyframe && !studio ? 'text-amber-300/80' : 'text-white/40')}>{subtitle}</p>
            </div>
          </div>
          {tabs.length > 1 && (
            <div className="w-full max-sm:order-last sm:w-auto">
              <Segmented<Filter>
                ariaLabel="Filter assets"
                size="sm"
                value={filter}
                onChange={setFilter}
                options={tabs.map((t) => ({
                  value: t.value,
                  label: (
                    <span className="flex items-center justify-center gap-1.5 px-1">
                      {t.label}
                      <span className="text-[10.5px] text-white/35 tabular-nums">{counts[t.value]}</span>
                    </span>
                  ),
                }))}
              />
            </div>
          )}
          <div className="flex items-center gap-2">
            {!picking && (
              <button
                type="button"
                onClick={() => {
                  setShowTrash((v) => !v)
                  void loadTrash()
                }}
                aria-pressed={showTrash}
                className={cn(
                  'inline-flex h-9 items-center gap-1.5 rounded-xl border px-3 text-[13px] font-medium transition touch:h-10',
                  showTrash ? 'border-white/20 bg-white/[0.12] text-white' : 'border-white/10 bg-white/[0.03] text-white/65 hover:bg-white/10 hover:text-white',
                )}
              >
                <Trash2 className="size-3.5" /> Trash
                {!!trash?.length && <span className="text-[11px] text-white/45 tabular-nums">{trash.length}</span>}
              </button>
            )}
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.06] px-3 text-[13px] font-medium text-white/85 transition hover:bg-white/10 hover:text-white touch:h-10"
            >
              <UploadIcon className="size-3.5" /> Upload
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close assets"
              data-autofocus
              className="flex size-9 items-center justify-center rounded-xl text-white/50 transition hover:bg-white/10 hover:text-white touch:size-10 touch:bg-white/[0.06] touch:text-white/80"
            >
              <X className="size-4" />
            </button>
          </div>
        </header>

        <div className="scroll-thin relative min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-5 max-sm:px-3 max-sm:py-4">
          {showTrash && !picking ? (
            <TrashList items={trash} onRestore={(a) => void restore(a)} onPurge={(a) => setConfirm({ asset: a, purge: true })} />
          ) : status === 'loading' && assets.length === 0 ? (
            <div className="grid grid-cols-2 gap-x-3 gap-y-4 sm:grid-cols-[repeat(auto-fill,minmax(176px,1fr))]" aria-busy="true" aria-label="Loading assets">
              {Array.from({ length: 10 }, (_, i) => (
                <div key={i}>
                  <div className="skeleton-shimmer aspect-[4/3] rounded-xl border border-white/[0.05]" />
                  <div className="mt-2 h-3 w-2/3 rounded bg-white/[0.05]" />
                </div>
              ))}
            </div>
          ) : status === 'error' && assets.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
              <span className="flex size-10 items-center justify-center rounded-full bg-rose-500/15 text-rose-300">
                <AlertTriangle className="size-4" />
              </span>
              <p className="max-w-sm text-[13px] text-white/60">{error ?? 'Could not load assets.'}</p>
              <button
                type="button"
                onClick={() => void refresh()}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-white/[0.08] px-3 text-[12px] font-medium text-white/85 transition hover:bg-white/15"
              >
                <RotateCcw className="size-3.5" /> Retry
              </button>
            </div>
          ) : visible.length === 0 && pending.length === 0 ? (
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              className="group flex h-full min-h-[260px] w-full flex-col items-center justify-center gap-3 rounded-2xl border border-dashed border-white/[0.12] bg-white/[0.015] text-center transition hover:border-white/25 hover:bg-white/[0.03]"
            >
              <span className="flex size-12 items-center justify-center rounded-2xl bg-white/[0.06] text-white/60 transition group-hover:scale-105 group-hover:text-white">
                <UploadIcon className="size-5" />
              </span>
              <span className="text-[14px] font-medium text-white/80">{assets.length === 0 ? 'Your library is empty' : `No ${emptyWord} yet`}</span>
              <span className="max-w-xs text-[12px] leading-relaxed text-white/40">
                Drop {keyframe ? 'images' : studio ? studio.kinds.map((k) => KIND_WORD[k][1]).join(' or ') : 'images, videos or audio'} here or click to upload. Assets stay available for every generation.
              </span>
            </button>
          ) : (
            <div className="grid grid-cols-2 gap-x-3 gap-y-4 sm:grid-cols-[repeat(auto-fill,minmax(176px,1fr))]">
              {pending.filter((p) => filter === 'all' || p.kind === filter).map((p) => (
                <PendingCard key={p.key} item={p} />
              ))}
              {visible.map((asset) => {
                const isSelected = selected.some((a) => a.id === asset.id)
                return (
                  <AssetCard
                    key={asset.id}
                    asset={asset}
                    picking={picking}
                    selected={isSelected}
                    disabledReason={isSelected ? null : single ? blockReason(asset, []) : blockReason(asset, selected)}
                    attached={isAttached(asset.id)}
                    canAttach={!attachedIds.has(asset.id) && remaining.total > 0 && remaining[asset.kind] > 0}
                    error={errors[asset.id]}
                    notify={notify}
                    onToggle={() => toggle(asset)}
                    onAttach={() => onAttach(asset)}
                    onClip={() => onClip(asset)}
                    onDelete={() => setConfirm({ asset, purge: false })}
                    onRenamed={upsert}
                    onDismissError={() =>
                      setErrors((m) => {
                        const next = { ...m }
                        delete next[asset.id]
                        return next
                      })
                    }
                  />
                )
              })}
            </div>
          )}

          {confirm && (
            <ConfirmDelete
              asset={confirm.asset}
              purge={confirm.purge}
              onCancel={() => setConfirm(null)}
              onConfirm={() => {
                const { asset, purge: forGood } = confirm
                setConfirm(null)
                void (forGood ? purge(asset) : remove(asset))
              }}
            />
          )}

          {dragging && (
            <div className="animate-fade-in pointer-events-none absolute inset-3 flex flex-col items-center justify-center gap-2 rounded-2xl border-2 border-dashed border-accent/60 bg-[#0f0f11]/90 text-center">
              <UploadIcon className="size-6 text-accent" />
              <span className="text-[14px] font-medium text-white/85">Drop to upload to assets</span>
            </div>
          )}
        </div>

        {picking ? (
          <footer className="flex items-center gap-3 border-t border-white/[0.06] bg-[#0f0f11]/95 px-5 py-3 max-sm:gap-2 max-sm:px-4">
            <span className="text-[12.5px] text-white/55 tabular-nums">
              {selected.length > 0 ? (
                <>
                  <span className="font-medium text-white/85">{selected.length}</span> selected
                </>
              ) : keyframe ? (
                'Select an image'
              ) : studio ? (
                subtitle
              ) : (
                'Select assets to attach'
              )}
            </span>
            {selected.length > 0 && (
              <button type="button" onClick={() => setSelected([])} className="text-[12px] text-white/40 underline-offset-2 transition hover:text-white/80 hover:underline">
                Clear
              </button>
            )}
            <div className="ml-auto flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="inline-flex h-9 items-center rounded-xl px-3 text-[13px] font-medium text-white/60 transition hover:bg-white/[0.06] hover:text-white touch:h-11"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={selected.length === 0}
                onClick={() => (studio ? studio.onPick(selected) : onPick(selected))}
                className="inline-flex h-9 items-center gap-1.5 rounded-xl bg-accent px-4 text-[13px] font-semibold text-accent-ink transition hover:bg-accent-hover disabled:cursor-not-allowed disabled:bg-white/[0.06] disabled:text-white/30 touch:h-11"
              >
                {studio
                  ? `${studio.confirmLabel ?? 'Add'} ${studio.multiple && selected.length ? selected.length : ''}`.trim()
                  : keyframe
                    ? `Use as ${request.mode === 'pick' ? request.target : ''} frame`
                    : `Attach ${selected.length || ''}`.trim()}
              </button>
            </div>
          </footer>
        ) : (
          <footer className="flex items-center justify-between gap-3 border-t border-white/[0.06] px-5 py-2.5 text-[11px] text-white/30">
            <span className="touch:hidden">Drop files anywhere in this window to upload · 500 MB max per file</span>
            <span className="hidden touch:inline">500 MB max per file · tap ✂ to clip video or audio</span>
            <span className="hidden sm:inline touch:hidden!">Hover a card to preview · ✂ to clip video or audio</span>
          </footer>
        )}
      </div>
    </div>
  )
}
