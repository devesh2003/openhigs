import { useCallback, useRef, useState } from 'react'
import {
  api,
  lookupUpload,
  resolveStyle,
  type Aspect,
  type Config,
  type Creativity,
  type GenerateRequest,
  type Music,
  type QualityId,
  type RefRole,
  type Shots,
  type Upload,
  type UploadKind,
} from '../api'
import { isOverClipMax, NAME_MAX, nameFromFilename, randomSeed, sanitizeName } from '../lib/utils'

export interface RefItem {
  key: string
  kind: UploadKind
  name: string
  status: 'uploading' | 'ready' | 'error'
  progress: number
  upload: Upload | null
  previewUrl: string | null
  filename: string
  duration: number | null
  error?: string
  /** The @name was suggested automatically (not typed by the user). */
  autoNamed?: boolean
  /** What the file is for; null = read from the prompt when the job runs. */
  role?: RefRole | null
  /** replacement_subject only: who in the edited clip it takes over from. */
  replaces?: string
}

export type KeyframeSlot = 'start' | 'end'

export interface ComposerState {
  prompt: string
  enhance: boolean
  duration: number
  aspect: Aspect
  quality: QualityId
  takes: number
  seed: number | null
  seedLocked: boolean
  music: Music
  creativity: Creativity
  shots: Shots
  /** Enhancer style id; null follows the configured default. */
  style: string | null
  references: RefItem[]
  startFrame: RefItem | null
  endFrame: RefItem | null
  /** Style LoRA file name (config.loras) or null for none. */
  lora: string | null
  loraStrength: number
}

export const DEFAULT_COMPOSER: ComposerState = {
  prompt: '',
  enhance: true,
  duration: 8,
  aspect: '16:9',
  quality: 'standard',
  takes: 1,
  seed: null,
  seedLocked: false,
  music: 'auto',
  creativity: 'bold',
  shots: 'auto',
  style: null,
  references: [],
  startFrame: null,
  endFrame: null,
  lora: null,
  loraStrength: 1,
}

const KIND_LIMIT_KEY = { image: 'images', video: 'videos', audio: 'audios' } as const
const KIND_LABEL = { image: 'images', video: 'videos', audio: 'audio clips' } as const

let keyCounter = 0
const newKey = () => `r${Date.now().toString(36)}${(keyCounter++).toString(36)}`

export function fileKind(file: File): UploadKind | null {
  const t = file.type
  if (t.startsWith('image/')) return 'image'
  if (t.startsWith('video/')) return 'video'
  if (t.startsWith('audio/')) return 'audio'
  const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
  if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'avif', 'heic'].includes(ext)) return 'image'
  if (['mp4', 'mov', 'webm', 'mkv', 'm4v', 'avi'].includes(ext)) return 'video'
  if (['mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac', 'opus'].includes(ext)) return 'audio'
  return null
}

export interface Remaining {
  image: number
  video: number
  audio: number
  total: number
}

/** Free reference slots per kind, already capped by the remaining total. */
export function remainingSlots(refs: RefItem[], limits: Config['limits']): Remaining {
  const counts = { image: 0, video: 0, audio: 0 }
  refs.forEach((r) => counts[r.kind]++)
  const total = Math.max(0, limits.total - refs.length)
  return {
    image: Math.max(0, Math.min(limits.images - counts.image, total)),
    video: Math.max(0, Math.min(limits.videos - counts.video, total)),
    audio: Math.max(0, Math.min(limits.audios - counts.audio, total)),
    total,
  }
}

/** Filters `items` to what still fits within the reference limits; returns user-facing reasons for the rest. */
function admit<T>(
  items: T[],
  kindOf: (t: T) => UploadKind | null,
  labelOf: (t: T) => string,
  current: RefItem[],
  limits: Config['limits'],
): { accepted: Array<{ item: T; kind: UploadKind }>; messages: string[] } {
  const counts = { image: 0, video: 0, audio: 0 }
  current.forEach((r) => counts[r.kind]++)
  let total = current.length
  const accepted: Array<{ item: T; kind: UploadKind }> = []
  const messages: string[] = []
  for (const item of items) {
    const kind = kindOf(item)
    if (!kind) {
      messages.push(`“${labelOf(item)}” isn't an image, video or audio file.`)
      continue
    }
    if (total >= limits.total) {
      messages.push(`You can attach up to ${limits.total} references in total.`)
      break
    }
    const max = limits[KIND_LIMIT_KEY[kind]]
    if (counts[kind] >= max) {
      messages.push(`Up to ${max} ${KIND_LABEL[kind]} per generation.`)
      continue
    }
    counts[kind]++
    total++
    accepted.push({ item, kind })
  }
  return { accepted, messages: Array.from(new Set(messages)) }
}

function nextDefaultName(kind: UploadKind, taken: Set<string>): string {
  for (let i = 1; ; i++) {
    const n = `${kind}${i}`
    if (!taken.has(n)) return n
  }
}

function uniqueName(base: string, taken: Set<string>): string {
  if (!taken.has(base)) return base
  for (let i = 2; ; i++) {
    const suffix = `-${i}`
    const n = `${base.slice(0, NAME_MAX - suffix.length)}${suffix}`
    if (!taken.has(n)) return n
  }
}

/** Default @name for an upload/asset: its `name`, else the filename stem, else `kindN`. */
function suggestedName(u: Pick<Upload, 'name' | 'filename' | 'kind'>, taken: Set<string>): string {
  const base = sanitizeName(u.name ?? '').slice(0, NAME_MAX) || nameFromFilename(u.filename) || nextDefaultName(u.kind, taken)
  return uniqueName(base, taken)
}

function probeDuration(url: string, kind: UploadKind): Promise<number | null> {
  if (kind === 'image') return Promise.resolve(null)
  return new Promise((resolve) => {
    const el = document.createElement(kind === 'audio' ? 'audio' : 'video')
    el.preload = 'metadata'
    el.onloadedmetadata = () => resolve(Number.isFinite(el.duration) ? el.duration : null)
    el.onerror = () => resolve(null)
    el.src = url
  })
}

function escapeRegExp(s: string) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function previewFor(upload: Upload): string | null {
  return upload.thumb_url ?? (upload.kind === 'image' ? upload.url : null)
}

function refFromUpload(upload: Upload, name: string): RefItem {
  return {
    key: newKey(),
    kind: upload.kind,
    name,
    status: 'ready',
    progress: 1,
    upload,
    previewUrl: previewFor(upload),
    filename: upload.filename,
    duration: upload.duration_s,
  }
}

/** Reference that we only know by id (not in the local upload cache). */
function refFromId(id: string, name: string, kind: UploadKind = 'image'): RefItem {
  return {
    key: newKey(),
    kind,
    name,
    status: 'ready',
    progress: 1,
    upload: { id, kind, filename: name, url: '', thumb_url: null, width: null, height: null, duration_s: null },
    previewUrl: null,
    filename: name,
    duration: null,
  }
}

/** Revokes a local preview blob; media URLs owned by the upload itself are left alone. */
function revokePreview(item: RefItem | null | undefined) {
  const url = item?.previewUrl
  if (!url?.startsWith('blob:') || url === item?.upload?.url || url === item?.upload?.thumb_url) return
  URL.revokeObjectURL(url)
}

/** Renames a reference and rewrites `@old` tags in the prompt. */
function withRename(s: ComposerState, key: string, rawName: string, auto: boolean): ComposerState {
  const ref = s.references.find((r) => r.key === key)
  if (!ref) return s
  const taken = new Set(s.references.filter((r) => r.key !== key).map((r) => r.name))
  let name = sanitizeName(rawName).slice(0, NAME_MAX)
  if (!name) name = nextDefaultName(ref.kind, taken)
  name = uniqueName(name, taken)
  if (name === ref.name) return ref.autoNamed === auto ? s : { ...s, references: s.references.map((r) => (r.key === key ? { ...r, autoNamed: auto } : r)) }
  const re = new RegExp(`@${escapeRegExp(ref.name)}(?![a-z0-9_-])`, 'g')
  return {
    ...s,
    prompt: s.prompt.replace(re, `@${name}`),
    references: s.references.map((r) => (r.key === key ? { ...r, name, autoNamed: auto } : r)),
  }
}

export function toRequest(s: ComposerState, config: Config): GenerateRequest {
  return {
    prompt: s.prompt,
    enhance: s.enhance,
    duration_s: s.duration,
    aspect: s.aspect,
    quality: s.quality,
    takes: s.takes,
    seed: s.seedLocked && s.seed != null ? s.seed : null,
    music: s.music,
    creativity: s.creativity,
    shots: s.shots,
    style: resolveStyle(s.style, config),
    references: s.references
      .filter((r) => r.status === 'ready' && r.upload)
      .map((r) => ({
        upload_id: r.upload!.id,
        name: r.name,
        role: r.role ?? null,
        replaces: r.role === 'replacement_subject' ? (r.replaces ?? '').trim() || null : null,
      })),
    start_frame: s.startFrame?.status === 'ready' ? (s.startFrame.upload?.id ?? null) : null,
    end_frame: s.endFrame?.status === 'ready' ? (s.endFrame.upload?.id ?? null) : null,
    lora: s.lora && config.loras?.some((l) => l.id === s.lora) ? s.lora : null,
    lora_strength: s.loraStrength,
  }
}

type Notify = (message: string, tone?: 'info' | 'success' | 'error') => void

export interface ComposerOptions {
  /** A video/audio reference longer than the clip maximum was attached. */
  onLongMedia?: (refKey: string, upload: Upload) => void
  /** A file dropped/picked in the composer was saved to the asset library. */
  onAssetCreated?: (upload: Upload) => void
}

export function useComposer(config: Config, notify: Notify, options: ComposerOptions = {}) {
  const [state, setState] = useState<ComposerState>(DEFAULT_COMPOSER)
  const stateRef = useRef(state)
  stateRef.current = state
  const optionsRef = useRef(options)
  optionsRef.current = options

  const patch = useCallback((p: Partial<ComposerState>) => setState((s) => ({ ...s, ...p })), [])

  const updateRef = useCallback((key: string, p: Partial<RefItem>) => {
    setState((s) => ({ ...s, references: s.references.map((r) => (r.key === key ? { ...r, ...p } : r)) }))
  }, [])

  /** Uploads files to the asset library and attaches them as references. */
  const addFiles = useCallback(
    (files: FileList | File[]) => {
      const list = Array.from(files)
      if (!list.length) return
      const current = stateRef.current.references
      const { accepted, messages } = admit(list, fileKind, (f) => f.name, current, config.limits)
      messages.forEach((m) => notify(m, 'info'))
      if (!accepted.length) return

      const taken = new Set(current.map((r) => r.name))
      const items = accepted.map(({ item: file, kind }) => {
        const name = suggestedName({ name: undefined, filename: file.name, kind }, taken)
        taken.add(name)
        const ref: RefItem = {
          key: newKey(),
          kind,
          name,
          status: 'uploading',
          progress: 0,
          upload: null,
          previewUrl: kind === 'audio' ? null : URL.createObjectURL(file),
          filename: file.name,
          duration: null,
          autoNamed: true,
        }
        return { file, ref }
      })
      setState((s) => ({ ...s, references: [...s.references, ...items.map((i) => i.ref)] }))

      for (const { file, ref } of items) {
        let probed: number | null = null
        if (ref.kind !== 'image') {
          const local = URL.createObjectURL(file)
          void probeDuration(local, ref.kind).then((d) => {
            URL.revokeObjectURL(local)
            probed = d
            if (d != null) updateRef(ref.key, { duration: d })
          })
        }
        api
          .uploadAsset(file, (p) => updateRef(ref.key, { progress: p }))
          .then((upload) => {
            const duration = upload.duration_s ?? probed
            updateRef(ref.key, { status: 'ready', progress: 1, upload, ...(duration != null ? { duration } : {}) })
            const live = stateRef.current.references.find((r) => r.key === ref.key)
            if (live?.autoNamed && upload.name && sanitizeName(upload.name) !== live.name)
              setState((s) => withRename(s, ref.key, upload.name ?? '', true))
            optionsRef.current.onAssetCreated?.(upload)
            if (live && ref.kind !== 'image' && isOverClipMax(duration)) optionsRef.current.onLongMedia?.(ref.key, { ...upload, duration_s: duration })
          })
          .catch((e: unknown) => {
            const msg = e instanceof Error ? e.message : 'Upload failed'
            updateRef(ref.key, { status: 'error', error: msg })
            notify(`Couldn't upload “${file.name}”: ${msg}`, 'error')
          })
      }
    },
    [config.limits, notify, updateRef],
  )

  /** Attaches existing uploads/assets as references. Returns how many were attached. */
  const addUploads = useCallback(
    (uploads: Upload[]): number => {
      const current = stateRef.current.references
      const attached = new Set(current.map((r) => r.upload?.id))
      const fresh = uploads.filter((u) => !attached.has(u.id))
      const { accepted, messages } = admit(fresh, (u) => u.kind, (u) => u.filename, current, config.limits)
      messages.forEach((m) => notify(m, 'info'))
      if (!accepted.length) return 0
      const taken = new Set(current.map((r) => r.name))
      const items = accepted.map(({ item }) => {
        const name = suggestedName(item, taken)
        taken.add(name)
        return { ...refFromUpload(item, name), autoNamed: true }
      })
      setState((s) => ({ ...s, references: [...s.references, ...items] }))
      for (const it of items) {
        if (it.upload && it.kind !== 'image' && isOverClipMax(it.duration)) optionsRef.current.onLongMedia?.(it.key, it.upload)
      }
      return items.length
    },
    [config.limits, notify],
  )

  /** Swaps a reference's media for a rendered clip, keeping its @name; attaches it if the reference is gone. */
  const applyClip = useCallback(
    (refKey: string | undefined, clip: Upload) => {
      if (!refKey || !stateRef.current.references.some((r) => r.key === refKey)) {
        addUploads([clip])
        return
      }
      setState((s) => ({
        ...s,
        references: s.references.map((r) => {
          if (r.key !== refKey) return r
          revokePreview(r)
          return {
            ...r,
            status: 'ready',
            progress: 1,
            upload: clip,
            previewUrl: previewFor(clip),
            filename: clip.filename,
            duration: clip.duration_s,
            error: undefined,
          }
        }),
      }))
    },
    [addUploads],
  )

  const removeRef = useCallback((key: string) => {
    setState((s) => {
      revokePreview(s.references.find((x) => x.key === key))
      return { ...s, references: s.references.filter((x) => x.key !== key) }
    })
  }, [])

  const setRefRole = useCallback((key: string, role: RefRole | null, replaces?: string) => {
    setState((s) => ({
      ...s,
      references: s.references.map((r) =>
        r.key === key ? { ...r, role, replaces: replaces ?? (role === 'replacement_subject' ? r.replaces : '') } : r,
      ),
    }))
  }, [])

  /** Commit a rename; also rewrites `@old` tags in the prompt. */
  const renameRef = useCallback((key: string, rawName: string) => {
    setState((s) => withRename(s, key, rawName, false))
  }, [])

  const setKeyframeUpload = useCallback(
    (slot: KeyframeSlot, upload: Upload | null) => {
      const field = slot === 'start' ? 'startFrame' : 'endFrame'
      if (upload && upload.kind !== 'image') {
        notify('Keyframes must be images.', 'info')
        return
      }
      setState((s) => {
        revokePreview(s[field])
        return { ...s, [field]: upload ? refFromUpload(upload, slot) : null }
      })
    },
    [notify],
  )

  const setKeyframe = useCallback(
    (slot: KeyframeSlot, file: File | null) => {
      const field = slot === 'start' ? 'startFrame' : 'endFrame'
      if (!file) {
        setKeyframeUpload(slot, null)
        return
      }
      if (fileKind(file) !== 'image') {
        notify('Keyframes must be images.', 'info')
        return
      }
      const item: RefItem = {
        key: newKey(),
        kind: 'image',
        name: slot,
        status: 'uploading',
        progress: 0,
        upload: null,
        previewUrl: URL.createObjectURL(file),
        filename: file.name,
        duration: null,
      }
      setState((s) => {
        revokePreview(s[field])
        return { ...s, [field]: item }
      })
      const update = (p: Partial<RefItem>) =>
        setState((s) => (s[field]?.key === item.key ? { ...s, [field]: { ...s[field]!, ...p } } : s))
      api
        .uploadAsset(file, (p) => update({ progress: p }))
        .then((upload) => {
          update({ status: 'ready', progress: 1, upload })
          optionsRef.current.onAssetCreated?.(upload)
        })
        .catch((e: unknown) => {
          const msg = e instanceof Error ? e.message : 'Upload failed'
          update({ status: 'error', error: msg })
          notify(`Couldn't upload keyframe: ${msg}`, 'error')
        })
    },
    [notify, setKeyframeUpload],
  )

  /** Load a previous job's params back into the composer. */
  const loadParams = useCallback((p: GenerateRequest, jobSeed?: number | null) => {
    const taken = new Set<string>()
    const references = (p.references ?? []).map((r) => {
      const cached = lookupUpload(r.upload_id)
      const kind = cached?.kind ?? 'image'
      const wanted = sanitizeName((r.name ?? '').replace(/^@/, ''))
      const name = wanted ? uniqueName(wanted, taken) : nextDefaultName(kind, taken)
      taken.add(name)
      const item = cached ? refFromUpload(cached, name) : refFromId(r.upload_id, name)
      return { ...item, role: r.role ?? null, replaces: r.replaces ?? '' }
    })
    const frame = (id: string | null, slot: KeyframeSlot) => {
      if (!id) return null
      const cached = lookupUpload(id)
      return cached ? refFromUpload(cached, slot) : refFromId(id, slot)
    }
    const seed = p.seed ?? jobSeed ?? null
    setState({
      prompt: p.prompt ?? '',
      enhance: p.enhance ?? true,
      duration: Math.round(p.duration_s ?? DEFAULT_COMPOSER.duration),
      aspect: p.aspect ?? DEFAULT_COMPOSER.aspect,
      quality: p.quality ?? DEFAULT_COMPOSER.quality,
      takes: p.takes ?? 1,
      seed,
      seedLocked: seed != null,
      music: p.music ?? 'auto',
      creativity: p.creativity ?? DEFAULT_COMPOSER.creativity,
      shots: p.shots ?? 'auto',
      style: p.style ?? null,
      references,
      startFrame: frame(p.start_frame, 'start'),
      endFrame: frame(p.end_frame, 'end'),
      lora: p.lora ?? null,
      loraStrength: p.lora_strength ?? 1,
    })
  }, [])

  const rollSeed = useCallback(() => patch({ seed: randomSeed(), seedLocked: true }), [patch])

  return {
    state,
    patch,
    addFiles,
    addUploads,
    applyClip,
    removeRef,
    renameRef,
    setRefRole,
    setKeyframe,
    setKeyframeUpload,
    loadParams,
    rollSeed,
  }
}
