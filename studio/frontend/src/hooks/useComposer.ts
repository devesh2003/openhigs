import { useCallback, useRef, useState } from 'react'
import {
  api,
  lookupUpload,
  type Aspect,
  type Config,
  type Creativity,
  type GenerateRequest,
  type Music,
  type QualityId,
  type Upload,
  type UploadKind,
} from '../api'
import { randomSeed, sanitizeName } from '../lib/utils'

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
  shots: 'auto' | number
  references: RefItem[]
  startFrame: RefItem | null
  endFrame: RefItem | null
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
  creativity: 'balanced',
  shots: 'auto',
  references: [],
  startFrame: null,
  endFrame: null,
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

function nextDefaultName(kind: UploadKind, taken: Set<string>): string {
  for (let i = 1; ; i++) {
    const n = `${kind}${i}`
    if (!taken.has(n)) return n
  }
}

function uniqueName(base: string, taken: Set<string>): string {
  if (!taken.has(base)) return base
  for (let i = 2; ; i++) {
    const n = `${base}-${i}`
    if (!taken.has(n)) return n
  }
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

function refFromUpload(upload: Upload, name: string): RefItem {
  return {
    key: newKey(),
    kind: upload.kind,
    name,
    status: 'ready',
    progress: 1,
    upload,
    previewUrl: upload.thumb_url ?? (upload.kind === 'image' ? upload.url : null),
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

export function toRequest(s: ComposerState): GenerateRequest {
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
    references: s.references
      .filter((r) => r.status === 'ready' && r.upload)
      .map((r) => ({ upload_id: r.upload!.id, name: r.name })),
    start_frame: s.startFrame?.status === 'ready' ? (s.startFrame.upload?.id ?? null) : null,
    end_frame: s.endFrame?.status === 'ready' ? (s.endFrame.upload?.id ?? null) : null,
  }
}

type Notify = (message: string, tone?: 'info' | 'success' | 'error') => void

export function useComposer(config: Config, notify: Notify) {
  const [state, setState] = useState<ComposerState>(DEFAULT_COMPOSER)
  const stateRef = useRef(state)
  stateRef.current = state

  const patch = useCallback((p: Partial<ComposerState>) => setState((s) => ({ ...s, ...p })), [])

  const updateRef = useCallback((key: string, p: Partial<RefItem>) => {
    setState((s) => ({ ...s, references: s.references.map((r) => (r.key === key ? { ...r, ...p } : r)) }))
  }, [])

  const addFiles = useCallback(
    (files: FileList | File[]) => {
      const list = Array.from(files)
      if (!list.length) return
      const current = stateRef.current.references
      const counts = { image: 0, video: 0, audio: 0 }
      current.forEach((r) => counts[r.kind]++)
      let total = current.length
      const taken = new Set(current.map((r) => r.name))
      const accepted: Array<{ file: File; item: RefItem }> = []
      const rejected: string[] = []

      for (const file of list) {
        const kind = fileKind(file)
        if (!kind) {
          rejected.push(`“${file.name}” isn't an image, video or audio file.`)
          continue
        }
        if (total >= config.limits.total) {
          rejected.push(`You can attach up to ${config.limits.total} references in total.`)
          break
        }
        const max = config.limits[KIND_LIMIT_KEY[kind]]
        if (counts[kind] >= max) {
          rejected.push(`Up to ${max} ${KIND_LABEL[kind]} per generation.`)
          continue
        }
        counts[kind]++
        total++
        const name = nextDefaultName(kind, taken)
        taken.add(name)
        const previewUrl = kind === 'image' ? URL.createObjectURL(file) : kind === 'video' ? URL.createObjectURL(file) : null
        accepted.push({
          file,
          item: {
            key: newKey(),
            kind,
            name,
            status: 'uploading',
            progress: 0,
            upload: null,
            previewUrl,
            filename: file.name,
            duration: null,
          },
        })
      }

      Array.from(new Set(rejected)).forEach((m) => notify(m, 'info'))
      if (!accepted.length) return

      setState((s) => ({ ...s, references: [...s.references, ...accepted.map((a) => a.item)] }))

      for (const { file, item } of accepted) {
        if (item.kind !== 'image') {
          const local = URL.createObjectURL(file)
          void probeDuration(local, item.kind).then((d) => {
            URL.revokeObjectURL(local)
            if (d != null) updateRef(item.key, { duration: d })
          })
        }
        api
          .upload(file, (p) => updateRef(item.key, { progress: p }))
          .then((upload) => {
            updateRef(item.key, {
              status: 'ready',
              progress: 1,
              upload,
              ...(upload.duration_s != null ? { duration: upload.duration_s } : {}),
            })
          })
          .catch((e: unknown) => {
            const msg = e instanceof Error ? e.message : 'Upload failed'
            updateRef(item.key, { status: 'error', error: msg })
            notify(`Couldn't upload “${file.name}”: ${msg}`, 'error')
          })
      }
    },
    [config.limits, notify, updateRef],
  )

  const removeRef = useCallback((key: string) => {
    setState((s) => {
      const r = s.references.find((x) => x.key === key)
      if (r?.previewUrl?.startsWith('blob:')) URL.revokeObjectURL(r.previewUrl)
      return { ...s, references: s.references.filter((x) => x.key !== key) }
    })
  }, [])

  /** Commit a rename; also rewrites `@old` tags in the prompt. */
  const renameRef = useCallback((key: string, rawName: string) => {
    setState((s) => {
      const ref = s.references.find((r) => r.key === key)
      if (!ref) return s
      const taken = new Set(s.references.filter((r) => r.key !== key).map((r) => r.name))
      let name = sanitizeName(rawName).slice(0, 32)
      if (!name) name = nextDefaultName(ref.kind, taken)
      name = uniqueName(name, taken)
      if (name === ref.name) return s
      const re = new RegExp(`@${escapeRegExp(ref.name)}(?![a-z0-9_-])`, 'g')
      return {
        ...s,
        prompt: s.prompt.replace(re, `@${name}`),
        references: s.references.map((r) => (r.key === key ? { ...r, name } : r)),
      }
    })
  }, [])

  const setKeyframe = useCallback(
    (slot: KeyframeSlot, file: File | null) => {
      const field = slot === 'start' ? 'startFrame' : 'endFrame'
      if (!file) {
        setState((s) => {
          const cur = s[field]
          if (cur?.previewUrl?.startsWith('blob:')) URL.revokeObjectURL(cur.previewUrl)
          return { ...s, [field]: null }
        })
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
      setState((s) => ({ ...s, [field]: item }))
      const update = (p: Partial<RefItem>) =>
        setState((s) => (s[field]?.key === item.key ? { ...s, [field]: { ...s[field]!, ...p } } : s))
      api
        .upload(file, (p) => update({ progress: p }))
        .then((upload) => update({ status: 'ready', progress: 1, upload }))
        .catch((e: unknown) => {
          const msg = e instanceof Error ? e.message : 'Upload failed'
          update({ status: 'error', error: msg })
          notify(`Couldn't upload keyframe: ${msg}`, 'error')
        })
    },
    [notify],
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
      return cached ? refFromUpload(cached, name) : refFromId(r.upload_id, name)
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
      creativity: p.creativity ?? 'balanced',
      shots: p.shots ?? 'auto',
      references,
      startFrame: frame(p.start_frame, 'start'),
      endFrame: frame(p.end_frame, 'end'),
    })
  }, [])

  const rollSeed = useCallback(() => patch({ seed: randomSeed(), seedLocked: true }), [patch])

  return { state, patch, addFiles, removeRef, renameRef, setKeyframe, loadParams, rollSeed }
}
