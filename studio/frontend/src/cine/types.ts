// Cinematic studio API contract (backend: studio/backend/app/cine/routes.py, prefix /api/studio).
// Shapes mirror cinematic-studios.md section 4.

import type { Asset, Job } from '../api'

export type Aspect = '16:9' | '9:16' | '1:1' | '4:3' | '3:4' | '21:9'
export type Policy = 'auto' | 'fixed' | 'max'
export type SeamMode = 'cut-only' | 'allow-in-shot'
/** cuts: shots are camera cuts. continuous: one unbroken take; every clip continues the previous take. */
export type Continuity = 'cuts' | 'continuous'
export type Tier = 'native' | 'draft' | 'rough'
export type MasterTarget = 'none' | '1080p' | '2k'
export type Quality = 'fast' | 'standard' | 'high'
export type CutResolution = 'draft' | '1080p' | '2k'
export type SubjectKind = 'character' | 'product' | 'location' | 'prop' | 'style' | 'motion'
export type Retention =
  | 'fully_preserved'
  | 'partially_preserved'
  | 'fully_copy'
  | 'partially_copy'
  | 'reference'
  | 'weak_reference'

export interface GenConfig {
  clip: {
    policy: Policy
    targetS: number
    minS: number
    maxS: number
    allowOutsideTrained: boolean
    seams: SeamMode
    continuity: Continuity
    overlapFrames: number
    maxChainDepth: number
  }
  output: { aspect: Aspect; tier: Tier }
  // quality picks the steps unless steps is set; see StudioOptions.qualities
  sampling: { quality: Quality; steps: number | null; turbo: boolean; hyperflow?: boolean }
  takes: number
  master: { target: MasterTarget }
  lora?: { name: string | null; strength: number } // style LoRA from options.loras
}

/** Deep-partial overrides; a null leaf in a PATCH means "reset to the inherited value". */
export type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> | null : T[K] | null }

export type LookField = 'director' | 'genre' | 'era' | 'tempo' | 'cameraBody' | 'lens' | 'aperture' | 'lighting' | 'palette'
/** Each field is an option id from StudioOptions.look[field], or "auto" (director also accepts "none"). */
export type LookSpec = Record<LookField, string> & { focalMm: number | null; paletteHex: string[] }

export interface AudioSpec {
  soundscape: string // "auto" or the user's own 1-4 sentences
  music: 'h3' | 'none'
  musicNote: string
  language: string // language of locked dialogue lines
}

export interface LookOption {
  id: string
  label: string
  description?: string
  style?: string
  shot?: string
  phrase?: string
  swatch?: string[] // palette
  camera?: { type: string; amplitude?: string; speed?: string } // movement
  extra?: string // movement
  levels?: string[] // emotion: 3 intensities, "{s}" = subject
  typical?: [number, number] // tempo hold seconds
  min?: number // tempo
}

export interface CostRow {
  frames: number
  seconds: number
  relCost: number
  relCostPerSecond: number
  seamsPerMinute: number
}

/** GET /api/studio/options */
export interface StudioOptions {
  look: Record<LookField | 'movement' | 'framing' | 'emotion', LookOption[]>
  defaults: { config: GenConfig; look: LookSpec; audio: AudioSpec }
  aspects: Aspect[]
  policies: Policy[]
  seams: SeamMode[]
  continuity?: Continuity[]
  tiers: Tier[]
  masterTargets: MasterTarget[]
  subjectKinds: SubjectKind[]
  languages: string[]
  grid: number[] // trained frame grid, 124..362
  fps: number
  costTable: CostRow[]
  qualities: { id: Quality; label: string; steps: [number, number] }[] // [text-only, with references]
  loras?: { id: string; label: string }[] // style LoRAs installed in ComfyUI
}

export interface Project {
  id: string
  name: string
  config: DeepPartial<GenConfig> // stored overrides of the defaults
  look: Partial<LookSpec>
  audio: Partial<AudioSpec>
  resolvedLook: Partial<Record<LookField, string>> // what "auto" resolved to (shown as "Auto: X")
  created_at: number
  updated_at: number
}

export interface ProjectSummary {
  id: string
  name: string
  updated_at: number
  scenes: number
}

export interface Subject {
  id: string
  project_id: string
  handle: string // without "@"
  kind: SubjectKind
  descriptor: string // "a young woman"
  details: string // canonical identity details, repeated verbatim in every brief
  assets: string[] // upload ids (images; short videos for motion/product)
  voice: string | null // audio upload id (timbre only)
  pinned: boolean // always routed into every clip
  tags: string[]
  /** motion subjects: how "@a and @b do @motion" is rendered (swap people into the clip, copy its moves, camera only) */
  motionMode?: 'swap' | 'transfer' | 'camera'
  /** motion subjects: who in the video each performer replaces, in order ("the woman on the left, the man on the right") */
  motionWho?: string
  assetInfo: Asset[] // resolved uploads, same order as assets (missing ones dropped)
  voiceInfo: Asset | null
}

export interface ShotDialogue {
  speaker: string | null // subject handle
  line: string // locked, verbatim
  delivery?: string
  voiceover?: boolean
}

export interface Shot {
  idx: number
  startS: number // scene time (clip-relative inside Clip.shots)
  framing: string // LookOption id from look.framing
  movement: string // LookOption id from look.movement
  camera: { lens?: string; aperture?: string; focalMm?: number | null } | null // per-shot override
  subjects: string[] // handles
  action: string // visible action, may contain @handles
  performance: { subject: string; emotion: string; intensity: 1 | 2 | 3 }[]
  dialogue: ShotDialogue[]
  sound: string // sync sound for the shot
  continues?: boolean // only in Clip.shots: shot began in the previous clip
}

export interface PlanMeta {
  hash: string
  method: 'llm' | 'heuristic'
  at: number
  summary: string
  soundscape: string
  music: string
  tempo: string
  continuity?: Continuity // what the shots were planned for; older plans are 'cuts'
  confidential?: ConfidentialRecord // set when planned in confidential mode
  resolvedLook: Partial<Record<LookField, string>>
  warnings: string[]
}

/** How a confidential plan was made. The withheld originals never reach the UI. */
export interface ConfidentialRecord {
  outcome: 'cloud' | 'local'
  model: string | null // hosted model that planned it
  level: 1 | 2 | 3 | null // redaction level the cloud saw
  tokens: number // private details kept on this server
  attempts: { level: number; model: string; outcome: 'ok' | 'refused' | 'error' | 'redact_failed' | 'audit_failed'; detail: string }[]
  sent: { model: string; level: number; user: string }[] // exactly what each hosted call received
  warnings: string[]
}

export interface RouterRef {
  upload_id: string
  kind: 'image' | 'video' | 'audio'
  subject: string | null // handle
  role: SubjectKind | 'voice'
  retention: Retention
  label: string // "<Picture 1>", "<Video 1>", "<Audio 1>"
  sheet: boolean // auto-built reference sheet of several angles
  name: string
  thumb_url: string | null
  url: string
  duration_s?: number | null
  trim?: [number, number]
  source_upload_id?: string
  source_slice?: [number, number]
  motionMode?: 'swap' | 'transfer' | 'camera'
  performers?: string[]
  figures?: string[]
}

export interface Guide {
  kind: 'tail' | 'head' // previous take's last frames at frame 0, or next take's first frames at -N
  take_id: string
  frame_idx: number
  frames: number
}

/** A take is a ComfyUI render of a clip: the generator's Job shape plus these fields. */
export type Take = Job & { scope: 'studio'; clip_id: string; take: number }

export type ClipStatus = 'idle' | 'waiting' | 'queued' | 'rendering' | 'done' | 'error'

export interface Clip {
  id: string
  scene_id: string
  idx: number
  kind: 'scene' | 'sequel' | 'prequel'
  anchor: string | null // clip id a sequel/prequel is attached to
  prompt: string // sequel/prequel direction
  startS: number // scene time span this clip covers
  endS: number
  renderFrames: number // 17k+5, covers leadFrames + span
  leadFrames: number // anchored overlap frames at the start (in-shot seam or sequel)
  keepStart: number // frames of the render kept at stitch: [keepStart, keepEnd)
  keepEnd: number
  startsInShot: boolean
  mode: 'ref2va' | 'fl2va'
  width: number
  height: number
  steps: number
  turbo?: boolean
  quality: Quality
  loras?: { name: string; strength: number }[]
  shots: Shot[] // clip-relative
  refs: RouterRef[]
  routerLog: string[]
  guides: Guide[]
  brief: string
  briefHash: string
  briefCustom: boolean
  warnings: string[]
  findings: string[] // brief validator notes
  configOverrides: DeepPartial<GenConfig>
  resolvedConfig: GenConfig
  selectedTake: string | null
  stale: boolean // takes were rendered from an older brief or predecessor
  status: ClipStatus
  waitingFor: string | null // clip id whose take this clip needs first
  pendingTakes: number
  estimateS: number
  takes: Take[]
}

export interface Cut {
  status: 'running' | 'done' | 'error'
  resolution: CutResolution
  url: string | null
  thumb_url: string | null
  duration_s: number | null
  error: string | null
  made_at: number
  seams: { atS: number; kind: 'cut' | 'crossfade' }[]
}

export interface Scene {
  id: string
  project_id: string
  idx: number
  title: string
  prompt: string // scene context; @handles and @speaks("...") locked lines
  durationS: number
  configOverrides: DeepPartial<GenConfig>
  lookOverrides: Partial<LookSpec>
  shots: Shot[]
  plan: PlanMeta | null
  sequence: string[] // clip ids in timeline order
  cuts: Partial<Record<CutResolution, Cut>>
  compiled: { at: number; hash: string } | null
  effective: { config: GenConfig; look: LookSpec }
  clips: Clip[] // in sequence order
  estimateS: number // remaining GPU seconds for un-rendered clips
  warnings: string[]
}

/** GET/POST/PATCH project responses */
export interface ProjectBundle {
  project: Project
  effective: { config: GenConfig; look: LookSpec; audio: AudioSpec }
  subjects: Subject[]
  scenes: Scene[]
}

export interface Estimate {
  totalS: number
  clips: { id: string; seconds: number }[]
  queueAhead: number
}

/** Websocket messages on /ws in addition to the generator's. */
export type StudioWsMessage =
  | { type: 'studio'; project_id: string; scene_id?: string } // refetch the bundle (debounce)
  | { type: 'job'; job: Take } // live take progress (job.scope === 'studio')
