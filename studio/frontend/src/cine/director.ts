/* The Director agent: run types and the /api/studio director endpoints (backend: app/agent_runner.py). */

import { ApiError } from '../api'

export type RunStatus = 'starting' | 'running' | 'needs_user' | 'resolved' | 'budget_exhausted' | 'blocked' | 'stopped' | 'error'

export interface RunQuestion {
  question: string
  options: string[]
  confirm: string | null
  wantsUpload: boolean
}

export interface ReviewCheck {
  name: string
  passed: boolean
  evidence: string
  frames: { path: string; url: string }[]
}

export interface Review {
  iteration: number
  at: number
  summary: string
  checks: ReviewCheck[]
  nextActions: string[]
  passed: boolean
}

export interface RunResult {
  status: string
  summary: string
  changes?: string[]
  open_issues?: string[]
  question?: string
}

export interface DirectorRun {
  id: string
  project_id: string
  goal: string
  status: RunStatus
  budgets: { gpuMinutes: number; renders: number; iterations: number }
  used: { gpuS: number; renders: number; iterations: number }
  approvals: string[]
  takes: string[]
  question: RunQuestion | null
  reviews: Review[]
  threadId: string | null
  result: RunResult | null
  watch?: boolean
  everyMinutes?: number | null
  model?: string | null
  route?: RouteId | null
  created_at: number
  updated_at: number
}

export interface EventImage {
  path: string
  url: string
}

export type RunEvent = { i?: number; t: number } & (
  | { kind: 'turn'; text: string; resume: boolean; said?: string } // said: what the user typed
  | { kind: 'message'; text: string }
  | { kind: 'thinking'; text: string }
  | { kind: 'shell'; status: string; command: string; output: string }
  | { kind: 'tool'; tool: string; status: string; args: Record<string, unknown>; result?: string; images?: EventImage[]; error?: string }
  | { kind: 'review'; review: Review }
  | { kind: 'question'; question: RunQuestion }
  | { kind: 'result'; status: RunStatus; result: RunResult; question?: RunQuestion | null }
  | { kind: 'error'; text: string }
  | { kind: 'usage'; usage: Record<string, number> }
  | { kind: 'plan'; items: unknown }
  | { kind: 'note'; text: string }
  | { kind: 'notice'; text: string } // e.g. the ChatGPT plan hit its limit and Azure took over
)

export const ACTIVE_STATUSES: RunStatus[] = ['starting', 'running']

export interface DirectorModel {
  id: string
  label: string
  vision: boolean
  note: string
  available: boolean
  reason: string | null // why it is unavailable
  routes: DirectorRoute[] // where else it can run, chosen per run (empty: only its own)
  default: boolean
}

/** Azure, or the signed-in ChatGPT plan (no fallback between them). */
export type RouteId = 'azure' | 'chatgpt'
export interface DirectorRoute {
  id: RouteId
  label: string
  available: boolean
  reason: string | null
}

/** A model or route change for the next turn of a run (unset: keep the run's). */
export interface NextTurn {
  model?: string
  route?: RouteId
}

export interface StartOptions {
  goal: string
  model?: string
  route?: RouteId
  budgets?: Partial<DirectorRun['budgets']>
  watch?: boolean
  approvals?: string[]
  everyMinutes?: number | null
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api/studio${path}`, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  } catch {
    throw new ApiError('Cannot reach the H3 Studio backend', 0)
  }
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`.trim()
    try {
      const json = (await res.json()) as { detail?: unknown }
      const d = json.detail
      if (typeof d === 'string') message = d
      else if (d && typeof d === 'object' && 'message' in d) message = String((d as { message: unknown }).message)
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(message, res.status)
  }
  return (await res.json()) as T
}

const id = encodeURIComponent

export const directorApi = {
  runs: async (pid: string) => (await request<{ runs: DirectorRun[] }>('GET', `/projects/${id(pid)}/director/runs`)).runs,
  start: (pid: string, opts: StartOptions) => request<DirectorRun>('POST', `/projects/${id(pid)}/director/runs`, opts),
  get: (rid: string, after = 0) => request<{ run: DirectorRun; events: RunEvent[] }>('GET', `/director/runs/${id(rid)}?after=${after}`),
  models: async () => (await request<{ models: DirectorModel[] }>('GET', '/director/models')).models,
  answer: (rid: string, answer: string, approve?: boolean, next?: NextTurn) =>
    request<DirectorRun>('POST', `/director/runs/${id(rid)}/answer`, {
      answer,
      approve: approve ?? null,
      model: next?.model ?? null,
      route: next?.route ?? null,
    }),
  message: (rid: string, text: string, next?: NextTurn) =>
    request<DirectorRun>('POST', `/director/runs/${id(rid)}/message`, { text, model: next?.model ?? null, route: next?.route ?? null }),
  stop: (rid: string) => request<DirectorRun>('POST', `/director/runs/${id(rid)}/stop`),
  budgets: (rid: string, b: Partial<DirectorRun['budgets']>) => request<DirectorRun>('POST', `/director/runs/${id(rid)}/budgets`, b),
  approve: (rid: string, keys: string[]) => request<DirectorRun>('POST', `/director/runs/${id(rid)}/approve`, { keys }),
}

/** The agent's final turn message is JSON (status, summary, changes, open_issues, question). */
export function parseFinal(text: string): RunResult | null {
  try {
    const v = JSON.parse(text) as RunResult
    return v && typeof v === 'object' && typeof v.summary === 'string' ? v : null
  } catch {
    return null
  }
}

export const STATUS_LABEL: Record<RunStatus, string> = {
  starting: 'Starting',
  running: 'Working',
  needs_user: 'Needs you',
  resolved: 'Done',
  budget_exhausted: 'Out of budget',
  blocked: 'Blocked',
  stopped: 'Stopped',
  error: 'Error',
}

/** What a confirmation key asks the user to allow. */
export function confirmLabel(key: string): string {
  if (key === 'master') return 'mastering to 1080p/2K'
  if (key === 'full_quality') return 'native-tier, standard/high quality renders'
  if (key.startsWith('takes:')) return `${key.slice(6)} takes per clip`
  if (key.startsWith('delete_')) return `deleting ${key.slice(7).replace(':', ' ')}`
  if (key.startsWith('compile_overwrite:')) return 'compiling over hand-edited briefs'
  return key
}
