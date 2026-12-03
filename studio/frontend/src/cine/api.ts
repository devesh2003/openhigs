/* Typed client for the cinematic studio endpoints (/api/studio). See src/cine/types.ts */

import { ApiError, isDemoOnly } from '../api'
import type {
  AudioSpec,
  CutResolution,
  DeepPartial,
  Estimate,
  GenConfig,
  LookSpec,
  ProjectBundle,
  ProjectSummary,
  Retention,
  Scene,
  Shot,
  StudioOptions,
  Subject,
  SubjectKind,
} from './types'

const BASE = '/api/studio'

/** An ApiError that keeps the raw `detail` payload (compile conflicts send an object). */
export class StudioApiError extends ApiError {
  detail: unknown
  constructor(message: string, status: number, detail: unknown) {
    super(message, status)
    this.detail = detail
  }
}

export interface CompileConflict {
  message: string
  customClips: string[]
}

/** The 409 payload of POST /scenes/{id}/compile when hand-edited briefs would be overwritten. */
export function compileConflict(e: unknown): CompileConflict | null {
  if (!(e instanceof StudioApiError) || e.status !== 409) return null
  const d = e.detail
  if (d && typeof d === 'object' && Array.isArray((d as { customClips?: unknown }).customClips)) {
    const c = d as { message?: unknown; customClips: unknown[] }
    return { message: typeof c.message === 'string' ? c.message : e.message, customClips: c.customClips.map(String) }
  }
  return null
}

function detailMessage(detail: unknown): string | null {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail))
    return detail.map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : String(d))).join('; ')
  if (detail && typeof detail === 'object' && 'message' in detail) return String((detail as { message: unknown }).message)
  return null
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (isDemoOnly) {
    if (method !== 'GET') throw new StudioApiError('This preview is read-only. Run the self-hosted Studio to edit or render.', 403, null)
    const { readStudioDemo } = await import('./demo')
    const demo = readStudioDemo(path)
    if (demo === undefined) throw new StudioApiError('This view needs the self-hosted Studio backend.', 404, null)
    return demo as T
  }

  let res: Response
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  } catch {
    throw new StudioApiError('Cannot reach the H3 Studio backend', 0, null)
  }
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`.trim()
    let detail: unknown = null
    try {
      const json: unknown = await res.json()
      if (json && typeof json === 'object' && 'detail' in json) {
        detail = (json as { detail: unknown }).detail
        message = detailMessage(detail) ?? message
      }
    } catch {
      /* non-JSON error body */
    }
    throw new StudioApiError(message, res.status, detail)
  }
  return (await res.json()) as T
}

const id = encodeURIComponent

/** PATCH bodies: deep-partial, and any leaf may be null to reset it to the inherited value. */
export type ConfigPatch = DeepPartial<GenConfig>
export type LookPatch = { [K in keyof LookSpec]?: LookSpec[K] | null }
export type AudioPatch = { [K in keyof AudioSpec]?: AudioSpec[K] | null }

export interface ProjectPatch {
  name?: string
  config?: ConfigPatch
  look?: LookPatch
  audio?: AudioPatch
}

export interface SubjectInput {
  handle: string
  kind: SubjectKind
  descriptor?: string
  details?: string
  assets?: string[]
  voice?: string | null
  pinned?: boolean
  motionMode?: 'swap' | 'transfer' | 'camera'
  motionWho?: string
}

export type SubjectPatch = Partial<SubjectInput> & { tags?: string[] }

export interface ScenePatch {
  title?: string
  prompt?: string
  durationS?: number
  configOverrides?: ConfigPatch
  lookOverrides?: LookPatch
  shots?: Shot[]
}

export interface ClipPatch {
  configOverrides?: ConfigPatch
  brief?: string | null
  selectedTake?: string
  retention?: Record<string, Retention>
}

export type PlanMethod = 'llm' | 'heuristic'

export const studioApi = {
  options: () => request<StudioOptions>('GET', '/options'),

  listProjects: async () => (await request<{ projects: ProjectSummary[] }>('GET', '/projects')).projects,
  createProject: (name: string) => request<ProjectBundle>('POST', '/projects', { name }),
  getProject: (pid: string) => request<ProjectBundle>('GET', `/projects/${id(pid)}`),
  patchProject: (pid: string, body: ProjectPatch) => request<ProjectBundle>('PATCH', `/projects/${id(pid)}`, body),
  deleteProject: (pid: string) => request<{ ok: boolean }>('DELETE', `/projects/${id(pid)}`),

  createSubject: (pid: string, body: SubjectInput) => request<Subject>('POST', `/projects/${id(pid)}/subjects`, body),
  patchSubject: (sid: string, body: SubjectPatch) => request<Subject>('PATCH', `/subjects/${id(sid)}`, body),
  describeSubject: (sid: string) => request<Subject>('POST', `/subjects/${id(sid)}/describe`),
  deleteSubject: (sid: string) => request<{ ok: boolean }>('DELETE', `/subjects/${id(sid)}`),

  createScene: (pid: string, body: { title?: string; prompt?: string; durationS?: number }) =>
    request<Scene>('POST', `/projects/${id(pid)}/scenes`, body),
  patchScene: (sceneId: string, body: ScenePatch) => request<Scene>('PATCH', `/scenes/${id(sceneId)}`, body),
  deleteScene: (sceneId: string) => request<{ ok: boolean }>('DELETE', `/scenes/${id(sceneId)}`),
  reorderScenes: (pid: string, ids: string[]) => request<ProjectBundle>('POST', `/projects/${id(pid)}/scenes/reorder`, { ids }),
  planScene: (sceneId: string, body: { method?: PlanMethod; force?: boolean }) =>
    request<Scene>('POST', `/scenes/${id(sceneId)}/plan`, body),
  compileScene: (sceneId: string, body: { overwriteCustom?: boolean } = {}) =>
    request<Scene>('POST', `/scenes/${id(sceneId)}/compile`, body),
  estimateScene: (sceneId: string) => request<Estimate>('GET', `/scenes/${id(sceneId)}/estimate`),
  renderScene: (sceneId: string, body: { clipIds?: string[]; takes?: number } = {}) =>
    request<Scene>('POST', `/scenes/${id(sceneId)}/render`, body),
  stitchScene: (sceneId: string, resolution: CutResolution) =>
    request<Scene>('POST', `/scenes/${id(sceneId)}/stitch`, { resolution }),

  patchClip: (clipId: string, body: ClipPatch) => request<Scene>('PATCH', `/clips/${id(clipId)}`, body),
  renderClip: (clipId: string, takes?: number) =>
    request<Scene>('POST', `/clips/${id(clipId)}/render`, takes != null ? { takes } : {}),
  deleteClip: (clipId: string) => request<Scene>('DELETE', `/clips/${id(clipId)}`),

  sequel: (takeId: string, body: { prompt?: string; seconds?: number }) => request<Scene>('POST', `/takes/${id(takeId)}/sequel`, body),
  prequel: (takeId: string, body: { prompt?: string; seconds?: number }) =>
    request<Scene>('POST', `/takes/${id(takeId)}/prequel`, body),
  master: (takeId: string, resolution: '1080p' | '2k') => request<Scene>('POST', `/takes/${id(takeId)}/master`, { resolution }),
  cancelTake: (takeId: string) => request<Scene>('POST', `/takes/${id(takeId)}/cancel`),
  deleteTake: (takeId: string) => request<Scene>('DELETE', `/takes/${id(takeId)}`),
}
