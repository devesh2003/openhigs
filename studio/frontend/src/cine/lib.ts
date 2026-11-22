import { versionsOf, type Version } from '../lib/jobs'
import type { Clip, ClipStatus, LookField, LookOption, StudioOptions, Take } from './types'

export type Path = readonly string[]

/** Reads a nested value; undefined when any segment is missing. */
export function getIn(obj: unknown, path: Path): unknown {
  let cur: unknown = obj
  for (const key of path) {
    if (!cur || typeof cur !== 'object') return undefined
    cur = (cur as Record<string, unknown>)[key]
  }
  return cur
}

/** True when an override document sets this leaf (null/undefined mean "inherited"). */
export function hasOverride(over: unknown, path: Path): boolean {
  const v = getIn(over, path)
  return v !== undefined && v !== null
}

/** `{a: {b: value}}` for path ['a', 'b'] — a PATCH body for one leaf. */
export function nest<T = Record<string, unknown>>(path: Path, value: unknown): T {
  let out: unknown = value
  for (let i = path.length - 1; i >= 0; i--) out = { [path[i]]: out }
  return out as T
}

export function sec(s: number | null | undefined, digits = 1): string {
  if (s == null || !Number.isFinite(s)) return '—'
  return `${parseFloat(s.toFixed(digits))}`
}

/** A subject @handle the way the backend stores it: accents dropped ("émile" -> "emile"), anything but
 *  letters, digits, - and _ turned into "-", at most 32 characters. `typing` keeps a trailing "-". */
export function toHandle(raw: string, typing = false): string {
  const h = raw
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/^@/, '')
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/^[-_]+/, '')
    .slice(0, 32)
  return typing ? h : h.replace(/[-_]+$/, '')
}

const MENTION = /(?<![A-Za-z0-9_.-])@([A-Za-z0-9][A-Za-z0-9_-]{0,31})/g
const LINE_MARKERS = new Set(['speaks', 'narrates'])

/** @handles in `text` (and on `shots`) that name no subject: they are silently dropped from briefs. */
export function unknownHandles(text: string, known: string[], shots: { subjects: string[] }[] = []): string[] {
  const have = new Set(known)
  const seen = new Set<string>()
  for (const m of text.matchAll(MENTION)) seen.add(m[1].toLowerCase())
  for (const s of shots) for (const h of s.subjects) seen.add(h.toLowerCase())
  return [...seen].filter((h) => !have.has(h) && !LINE_MARKERS.has(h))
}

/** "1 take", "3 takes" */
export function countOf(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? '' : 's'}`
}

export function clipSeconds(clip: Clip): number {
  return Math.max(0, clip.endS - clip.startS)
}

export function minutes(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '0 min'
  if (seconds < 60) return `${Math.round(seconds)} s`
  const m = seconds / 60
  return `${m < 10 ? m.toFixed(1) : Math.round(m)} min`
}

export const STATUS_TONE: Record<ClipStatus | Take['status'], string> = {
  idle: 'border-white/[0.08] bg-white/[0.04] text-white/50',
  waiting: 'border-sky-400/25 bg-sky-400/10 text-sky-200',
  queued: 'border-amber-400/25 bg-amber-400/10 text-amber-200',
  rendering: 'border-accent/30 bg-accent/10 text-accent',
  running: 'border-accent/30 bg-accent/10 text-accent',
  done: 'border-emerald-400/25 bg-emerald-400/10 text-emerald-200',
  error: 'border-rose-400/30 bg-rose-400/10 text-rose-200',
  cancelled: 'border-white/[0.08] bg-white/[0.04] text-white/40',
}

export function isLive(status: string): boolean {
  return status === 'queued' || status === 'running'
}

export function selectedTakeOf(clip: Clip | null | undefined): Take | null {
  if (!clip) return null
  return clip.takes.find((t) => t.id === clip.selectedTake) ?? null
}

/** A finished version of the take at `resolution`, falling back to the draft render. */
export function playableTake(take: Take | null, resolution?: string): Version | null {
  if (!take) return null
  const ok = versionsOf(take).filter((v) => v.status === 'done' && v.url)
  return ok.find((v) => v.resolution === resolution) ?? ok.find((v) => v.base) ?? ok[0] ?? null
}

export function lookOptions(options: StudioOptions | null, field: LookField | 'movement' | 'framing' | 'emotion'): LookOption[] {
  return options?.look?.[field] ?? []
}

export function optionLabel(options: StudioOptions | null, field: LookField | 'movement' | 'framing' | 'emotion', value: string | null | undefined): string {
  if (!value) return '—'
  if (value === 'auto') return 'Auto'
  if (value === 'none') return 'None'
  return lookOptions(options, field).find((o) => o.id === value)?.label ?? value
}

export const LOOK_LABEL: Record<LookField, string> = {
  director: 'Director',
  genre: 'Genre',
  era: 'Era',
  tempo: 'Tempo',
  cameraBody: 'Camera body',
  lens: 'Lens',
  aperture: 'Aperture',
  lighting: 'Lighting',
  palette: 'Palette',
}

/** Visual references take preservation markers; audio references take copy/reference markers. */
export const RETENTION_VISUAL = ['fully_preserved', 'partially_preserved'] as const
export const RETENTION_AUDIO = ['fully_copy', 'partially_copy', 'reference', 'weak_reference'] as const

export function retentionLabel(r: string): string {
  return r.replace(/_/g, ' ')
}

/** Ignore single-key shortcuts while the user is typing. */
export function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false
  const tag = el.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable
}
