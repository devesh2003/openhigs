/* Typed client for the H3 Studio backend. See docs/API.md */

export type Aspect = 'auto' | '21:9' | '16:9' | '4:3' | '1:1' | '3:4' | '9:16'
export type QualityId = 'fast' | 'standard' | 'high'
export type Creativity = 'restrained' | 'balanced' | 'bold' | 'extreme'
export type Music = 'auto' | 'none'
export type UploadKind = 'image' | 'video' | 'audio'
export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'
export type JobKind = 'draft' | 'upscale'
/** Drafts report `{short side}p` (768p for 16:9, 992p for 1:1, …); upscales are 1080p / 2k. */
export type Resolution = '768p' | '1080p' | '2k' | (string & {})
export type UpscaleResolution = '1080p' | '2k'

export interface QualityOption {
  id: QualityId
  label: string
  steps: number
}

/** Director profile for the prompt enhancer. `"none"` is always accepted by the backend. */
export interface StyleOption {
  id: string
  label: string
  description?: string
}

/** `auto` = professional multi-shot count from the duration, `writer` = LLM decides freely. */
export type Shots = 'auto' | 'writer' | number

export interface Config {
  aspect_ratios: Aspect[]
  draft_sizes: Partial<Record<Exclude<Aspect, 'auto'>, [number, number]>>
  legal_frames: number[]
  fps: number
  duration_range: [number, number]
  qualities: QualityOption[]
  creativity: Creativity[]
  limits: {
    images: number
    videos: number
    audios: number
    total: number
    takes: number
  }
  upscale_resolutions: UpscaleResolution[]
  llm_ready: boolean
  comfy_ready: boolean
  gpu_ready: boolean
  styles?: StyleOption[]
  default_style?: string
  shot_modes?: string[]
  /** Style LoRAs installed in ComfyUI (models/loras), usable on any render. */
  loras?: LoraOption[]
  lora_strength_range?: [number, number]
}

export interface LoraOption {
  id: string // file name, as ComfyUI lists it
  label: string
  /** What the LoRA was trained for and how to get the most from it, when known. */
  note?: string
}

export interface ClipRange {
  start_s: number
  end_s: number
}

/** v2 fields are optional so cached v1 uploads (localStorage) still type-check. */
export interface Upload {
  id: string
  kind: UploadKind
  filename: string
  url: string
  thumb_url: string | null
  width: number | null
  height: number | null
  duration_s: number | null
  name?: string
  size?: number | null
  is_asset?: boolean
  source_id?: string | null
  clip?: ClipRange | null
  created_at?: string
}

export interface Asset extends Upload {
  name: string
  is_asset: boolean
  /** Set while the asset sits in the trash; it is deleted for good at `purge_at`. */
  deleted_at?: string | null
  purge_at?: string | null
}

export interface ClipRequest {
  source_id: string
  start_s: number
  end_s: number
  save_as_asset: boolean
  name?: string
}

/** What an attached file is for (OpenH3-IR tray roles). Unset = read from the prompt at render time. */
export type RefRole =
  | 'subject'
  | 'environment'
  | 'style'
  | 'placed_subject'
  | 'replacement_subject'
  | 'structure'
  | 'edit_source'
  | 'continuation_source'
  | 'bgm'
  | 'music_style'
  | 'beat_reference'
  | 'sfx'
  | 'voice_timbre'

export interface ReferenceParam {
  upload_id: string
  name: string
  role?: RefRole | null
  /** replacement_subject only: who in the edited clip this one takes over from. */
  replaces?: string | null
}

export interface GenerateRequest {
  prompt: string
  enhance: boolean
  duration_s: number
  aspect: Aspect
  quality: QualityId
  takes: number
  seed: number | null
  music: Music
  creativity: Creativity
  shots: Shots
  /** Style id or `"none"`; only applied when `enhance` is true. */
  style?: string
  references: ReferenceParam[]
  start_frame: string | null
  end_frame: string | null
  lora?: string | null
  lora_strength?: number
  /** Set on jobs made in the Inpaint tab (their params carry the source clip and settings below). */
  mode?: 'inpaint'
  source?: { upload_id: string; start_s: number; end_s: number }
  strength?: number
  keep_outside?: boolean
  keep_audio?: boolean
  follow_motion?: boolean
}

export interface UpscaleEntry {
  resolution: UpscaleResolution
  job_id: string
  status: JobStatus
  progress: number
  video_url: string | null
}

export interface Job {
  id: string
  kind: JobKind
  parent_id: string | null
  status: JobStatus
  progress: number
  stage: string | null
  queue_position: number | null
  params: GenerateRequest
  brief: string | null
  seed: number | null
  width: number | null
  height: number | null
  frames: number | null
  duration_s: number | null
  video_url: string | null
  thumb_url: string | null
  resolution: Resolution | null
  error: string | null
  created_at: string
  finished_at: string | null
  elapsed_s: number | null
  upscales: UpscaleEntry[]
  /** What each reference was used as (picked by the user, or read from the prompt when left on Auto). */
  ref_roles?: Array<{ name: string; role: RefRole | ''; replaces: string }>
  /** `"studio"` for cinematic studio takes (and their masters); absent for generator jobs. */
  scope?: string
  clip_id?: string
  take?: number
}

export interface Health {
  ok: boolean
  comfy: boolean
  llm: boolean
  gpu: boolean
  llm_model?: string // 'qwen' or the selected Gemini id
  llm_local?: boolean
  llm_remote?: boolean
}

export type WsMessage =
  | { type: 'job'; job: Job }
  | { type: 'studio'; project_id: string; scene_id?: string }
  /** A Director run's event (see src/cine/director.ts for the event shapes). */
  | { type: 'agent'; project_id: string; run_id: string; event: Record<string, unknown> }

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export const BUILTIN_STYLES: StyleOption[] = [
  { id: 'commercial', label: 'Premium commercial', description: 'Polished product-ad look: clean light, confident camera, hero moments.' },
  { id: 'cinematic', label: 'Cinematic film', description: 'Film language: motivated light, deliberate lenses and blocking.' },
  { id: 'luxury', label: 'Luxury & beauty', description: 'Slow, glossy and sensual; macro detail and soft highlights.' },
  { id: 'energetic', label: 'Energetic social', description: 'Punchy motion, quick cuts and bold framing for social feeds.' },
  { id: 'documentary', label: 'Natural documentary', description: 'Observational, natural light, handheld honesty.' },
  { id: 'none', label: 'No style', description: 'Enhance the prompt without a director profile.' },
]

export const DEFAULT_CONFIG: Config = {
  aspect_ratios: ['auto', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16'],
  draft_sizes: {
    '21:9': [1504, 640],
    '16:9': [1344, 768],
    '4:3': [1152, 864],
    '1:1': [992, 992],
    '3:4': [864, 1152],
    '9:16': [768, 1344],
  },
  legal_frames: [124, 141, 158, 175, 192, 209, 226, 243, 260, 277, 294, 311, 328, 345, 362],
  fps: 24,
  duration_range: [5, 15],
  qualities: [
    { id: 'fast', label: 'Fast', steps: 8 },
    { id: 'standard', label: 'Standard', steps: 20 },
    { id: 'high', label: 'High', steps: 28 },
  ],
  creativity: ['restrained', 'balanced', 'bold', 'extreme'],
  limits: { images: 9, videos: 3, audios: 3, total: 12, takes: 4 },
  upscale_resolutions: ['1080p', '2k'],
  llm_ready: false,
  comfy_ready: false,
  gpu_ready: false,
  styles: BUILTIN_STYLES,
  default_style: 'commercial',
  shot_modes: ['auto', 'writer'],
}

/** Styles to offer: the backend list (plus `none`, which is always valid) or the built-in fallback. */
export function styleOptions(config: Config): StyleOption[] {
  const list = config.styles?.length ? config.styles : BUILTIN_STYLES
  return list.some((s) => s.id === 'none') ? list : [...list, BUILTIN_STYLES[BUILTIN_STYLES.length - 1]]
}

/** A known style id; falls back to the configured default for null/unknown ids. */
export function resolveStyle(style: string | null | undefined, config: Config): string {
  const options = styleOptions(config)
  if (style && options.some((s) => s.id === style)) return style
  const def = config.default_style
  return def && options.some((s) => s.id === def) ? def : (options[0]?.id ?? 'commercial')
}

export const isMock =
  typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('mock') === '1'

function errorMessage(body: unknown): string | null {
  if (body && typeof body === 'object' && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail))
      return detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : String(d)))
        .join('; ')
  } else if (body && typeof body === 'object' && 'error' in body) {
    return String((body as { error: unknown }).error)
  }
  return null
}

async function parseError(res: Response): Promise<ApiError> {
  let message = `${res.status} ${res.statusText}`.trim()
  try {
    message = errorMessage(await res.json()) ?? message
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(message, res.status)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      ...init,
      headers: init?.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json', ...init?.headers } : init?.headers,
    })
  } catch {
    throw new ApiError('Cannot reach the H3 Studio backend', 0)
  }
  if (!res.ok) throw await parseError(res)
  return (await res.json()) as T
}

/* ---------------------------------------------------------------- uploads cache
 * Job params only carry `upload_id` for references; we remember Upload objects
 * locally so "Reuse settings" can show thumbnails again. */
const UPLOAD_CACHE_KEY = 'h3studio.uploads.v1'

function readUploadCache(): Record<string, Upload> {
  try {
    return JSON.parse(localStorage.getItem(UPLOAD_CACHE_KEY) ?? '{}') as Record<string, Upload>
  } catch {
    return {}
  }
}

export function rememberUploads(list: Upload[]) {
  if (!list.length) return
  try {
    const cache = readUploadCache()
    for (const u of list) {
      delete cache[u.id]
      cache[u.id] = u
    }
    const entries = Object.entries(cache)
    const trimmed = entries.length > 300 ? Object.fromEntries(entries.slice(-300)) : cache
    localStorage.setItem(UPLOAD_CACHE_KEY, JSON.stringify(trimmed))
  } catch {
    /* storage full or unavailable */
  }
}

export function rememberUpload(u: Upload) {
  rememberUploads([u])
}

export function lookupUpload(id: string): Upload | null {
  return readUploadCache()[id] ?? null
}

/* ---------------------------------------------------------------- real client */
interface Client {
  getConfig(): Promise<Config>
  getHealth(): Promise<Health>
  listJobs(): Promise<Job[]>
  getJob(id: string): Promise<Job>
  generate(req: GenerateRequest): Promise<Job[]>
  upscale(id: string, resolution: UpscaleResolution): Promise<Job>
  cancel(id: string): Promise<Job>
  remove(id: string): Promise<void>
  upload(file: File, onProgress?: (fraction: number) => void, signal?: AbortSignal): Promise<Upload>
  listAssets(kind?: UploadKind): Promise<Asset[]>
  uploadAsset(file: File, onProgress?: (fraction: number) => void, signal?: AbortSignal, name?: string): Promise<Asset>
  renameAsset(id: string, name: string): Promise<Asset>
  deleteAsset(id: string): Promise<void>
  listTrash(): Promise<Asset[]>
  restoreAsset(id: string): Promise<Asset>
  purgeAsset(id: string): Promise<void>
  saveAsset(id: string): Promise<Asset>
  clip(req: ClipRequest): Promise<Upload>
  subscribe(onMessage: (msg: WsMessage) => void, onStatus: (connected: boolean) => void): () => void
}

function uploadXhr<T>(
  path: string,
  file: File,
  onProgress?: (f: number) => void,
  signal?: AbortSignal,
  name?: string,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    const form = new FormData()
    form.append('file', file)
    if (name) form.append('name', name)
    xhr.open('POST', path)
    xhr.responseType = 'json'
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(xhr.response as T)
      } else {
        const msg = errorMessage(xhr.response) ?? (xhr.status === 413 ? 'File is too large' : `Upload failed (${xhr.status})`)
        reject(new ApiError(msg, xhr.status))
      }
    }
    xhr.onerror = () => reject(new ApiError('Upload failed: backend unreachable', 0))
    xhr.onabort = () => reject(new ApiError('Upload cancelled', 0))
    signal?.addEventListener('abort', () => xhr.abort())
    xhr.send(form)
  })
}

function subscribeWs(onMessage: (msg: WsMessage) => void, onStatus: (connected: boolean) => void): () => void {
  let ws: WebSocket | null = null
  let closed = false
  let attempt = 0
  let timer: ReturnType<typeof setTimeout> | undefined

  const connect = () => {
    if (closed) return
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    ws = new WebSocket(`${proto}//${window.location.host}/ws`)
    ws.onopen = () => {
      attempt = 0
      onStatus(true)
    }
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data)) as WsMessage
        if (msg && msg.type === 'job' && msg.job) onMessage(msg)
        else if (msg && msg.type === 'studio' && typeof msg.project_id === 'string') onMessage(msg)
        else if (msg && msg.type === 'agent' && typeof msg.run_id === 'string' && msg.event) onMessage(msg)
      } catch {
        /* ignore malformed frames */
      }
    }
    ws.onclose = () => {
      onStatus(false)
      if (closed) return
      const delay = Math.min(15000, 500 * 2 ** attempt) + Math.random() * 400
      attempt += 1
      timer = setTimeout(connect, delay)
    }
    ws.onerror = () => ws?.close()
  }

  connect()
  return () => {
    closed = true
    if (timer) clearTimeout(timer)
    if (ws) {
      ws.onclose = null
      ws.onerror = null
      ws.onmessage = null
      ws.close()
    }
  }
}

const realClient: Client = {
  getConfig: () => request<Config>('/api/config'),
  getHealth: () => request<Health>('/api/health'),
  listJobs: async () => (await request<{ jobs: Job[] }>('/api/jobs')).jobs,
  getJob: (id) => request<Job>(`/api/jobs/${encodeURIComponent(id)}`),
  generate: async (req) =>
    (await request<{ jobs: Job[] }>('/api/generate', { method: 'POST', body: JSON.stringify(req) })).jobs,
  upscale: (id, resolution) =>
    request<Job>(`/api/jobs/${encodeURIComponent(id)}/upscale`, {
      method: 'POST',
      body: JSON.stringify({ resolution }),
    }),
  cancel: (id) => request<Job>(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),
  remove: async (id) => {
    await request<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },
  upload: (file, onProgress, signal) => uploadXhr<Upload>('/api/uploads', file, onProgress, signal),
  listAssets: async (kind) =>
    (await request<{ assets: Asset[] }>(`/api/assets${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`)).assets,
  uploadAsset: (file, onProgress, signal, name) => uploadXhr<Asset>('/api/assets', file, onProgress, signal, name),
  renameAsset: (id, name) =>
    request<Asset>(`/api/assets/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  deleteAsset: async (id) => {
    await request<{ ok: boolean }>(`/api/assets/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },
  listTrash: async () => (await request<{ assets: Asset[] }>('/api/assets?trash=true')).assets,
  restoreAsset: (id) => request<Asset>(`/api/assets/${encodeURIComponent(id)}/restore`, { method: 'POST' }),
  purgeAsset: async (id) => {
    await request<{ ok: boolean }>(`/api/assets/${encodeURIComponent(id)}?purge=true`, { method: 'DELETE' })
  },
  saveAsset: (id) => request<Asset>(`/api/assets/${encodeURIComponent(id)}/save`, { method: 'POST' }),
  clip: (req) => request<Upload>('/api/clip', { method: 'POST', body: JSON.stringify(req) }),
  subscribe: subscribeWs,
}

/* ---------------------------------------------------------------- runtime settings */
export type ThinkingUse = 'generate' | 'planner' | 'analysis'
export type Effort = 'low' | 'medium' | 'high'
export interface LlmModelOption {
  id: string
  label: string
  provider: 'qwen' | 'gemini' | 'azure'
  group: string // "This GPU", "Google", "Azure"
  available: boolean
  video: boolean // can watch reference videos
  efforts: Record<'off' | Effort, string> | null // reasoning_effort sent per level (null: local Qwen)
}
export interface Settings {
  llm: { model: string; effort: Effort; confidential: boolean; thinking: Record<ThinkingUse, boolean> }
  options: { models: LlmModelOption[]; efforts: Effort[] }
}
export type LlmPatch = { model?: string; effort?: Effort; confidential?: boolean; thinking?: Partial<Record<ThinkingUse, boolean>> }

export interface InpaintRequest {
  video: string
  start_s: number
  end_s: number
  /** PNG data URL the size of the source frame: opaque strokes mark what to replace. */
  mask: string
  prompt: string
  references: ReferenceParam[]
  quality: QualityId
  strength: number
  keep_outside: boolean
  keep_audio: boolean
  /** The new subject keeps the movement of what it replaces. */
  follow_motion: boolean
  seed?: number | null
  lora?: string | null
  lora_strength?: number
}

export const inpaintApi = {
  create: async (req: InpaintRequest) =>
    (await request<{ jobs: Job[] }>('/api/inpaint', { method: 'POST', body: JSON.stringify(req) })).jobs,
  /** Queue the same job again with a new seed (inpaints keep their painted mask). */
  again: async (id: string) => (await request<{ jobs: Job[] }>(`/api/jobs/${encodeURIComponent(id)}/again`, { method: 'POST' })).jobs,
}

export const settingsApi = {
  get: () => request<Settings>('/api/settings'),
  patchLlm: (llm: LlmPatch) => request<Settings>('/api/settings', { method: 'PATCH', body: JSON.stringify({ llm }) }),
}

/** Sign in with ChatGPT: Director runs can use the signed-in ChatGPT plan. */
export interface ChatGptStatus {
  signedIn: boolean
  email: string | null
  planUsage: boolean // the sign-in granted ChatGPT plan usage
  paused: { reason: string; code: string; at: number } | null // stopped after a usage limit or refusal
  needsSignIn: string | null // why the last sign-in ended
  registered: boolean
  usageUrl: string
  redirectUri: string
  note?: string | null
}

export const chatgptApi = {
  status: () => request<ChatGptStatus>('/api/chatgpt/status'),
  login: () => request<{ url: string; redirectUri: string }>('/api/chatgpt/login', { method: 'POST' }),
  /** The address the browser ended on, when the loopback callback cannot reach this server. */
  callback: (url: string) => request<ChatGptStatus>('/api/chatgpt/callback', { method: 'POST', body: JSON.stringify({ url }) }),
  logout: () => request<ChatGptStatus>('/api/chatgpt/logout', { method: 'POST' }),
  resume: () => request<ChatGptStatus>('/api/chatgpt/resume', { method: 'POST' }),
}

let clientPromise: Promise<Client> | null = null
function getClient(): Promise<Client> {
  if (!clientPromise) {
    clientPromise = isMock ? import('./mock').then((m) => m.mockClient) : Promise.resolve(realClient)
  }
  return clientPromise
}

export const api: Client = {
  getConfig: async () => (await getClient()).getConfig(),
  getHealth: async () => (await getClient()).getHealth(),
  listJobs: async () => (await getClient()).listJobs(),
  getJob: async (id) => (await getClient()).getJob(id),
  generate: async (req) => (await getClient()).generate(req),
  upscale: async (id, r) => (await getClient()).upscale(id, r),
  cancel: async (id) => (await getClient()).cancel(id),
  remove: async (id) => (await getClient()).remove(id),
  upload: async (file, onProgress, signal) => {
    const u = await (await getClient()).upload(file, onProgress, signal)
    rememberUpload(u)
    return u
  },
  listAssets: async (kind) => {
    const list = await (await getClient()).listAssets(kind)
    rememberUploads(list)
    return list
  },
  uploadAsset: async (file, onProgress, signal, name) => {
    const a = await (await getClient()).uploadAsset(file, onProgress, signal, name)
    rememberUpload(a)
    return a
  },
  renameAsset: async (id, name) => {
    const a = await (await getClient()).renameAsset(id, name)
    rememberUpload(a)
    return a
  },
  deleteAsset: async (id) => (await getClient()).deleteAsset(id),
  listTrash: async () => (await getClient()).listTrash(),
  restoreAsset: async (id) => (await getClient()).restoreAsset(id),
  purgeAsset: async (id) => (await getClient()).purgeAsset(id),
  saveAsset: async (id) => {
    const a = await (await getClient()).saveAsset(id)
    rememberUpload(a)
    return a
  },
  clip: async (req) => {
    const u = await (await getClient()).clip(req)
    rememberUpload(u)
    return u
  },
  subscribe: (onMessage, onStatus) => {
    let unsub: (() => void) | null = null
    let cancelled = false
    void getClient().then((c) => {
      if (!cancelled) unsub = c.subscribe(onMessage, onStatus)
    })
    return () => {
      cancelled = true
      unsub?.()
    }
  },
}

export type { Client }
