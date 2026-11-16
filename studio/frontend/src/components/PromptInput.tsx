import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { AudioLines, Film, Image as ImageIcon, MessageSquareQuote } from 'lucide-react'
import type { RefItem } from '../hooks/useComposer'
import { cn } from '../lib/utils'

interface Props {
  value: string
  onChange: (v: string) => void
  maxChars: number
  references: RefItem[]
  onSubmit?: () => void
}

type PickerOption = { type: 'ref'; ref: RefItem } | { type: 'speaks' }

interface PickerState {
  start: number // index of '@'
  query: string
}

const TOKEN_RE = /@speaks\((?:"[^"\n]*"?\)?)?|@[a-zA-Z0-9_-]+/g
const TRIGGER_RE = /(^|[\s(,.;:!?"'[\]{}])@([a-zA-Z0-9_-]*)$/

const KindIcon = ({ kind, className }: { kind: RefItem['kind']; className?: string }) =>
  kind === 'image' ? <ImageIcon className={className} /> : kind === 'video' ? <Film className={className} /> : <AudioLines className={className} />

function renderHighlighted(text: string, names: Set<string>, caretAt: number | null): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  let key = 0
  const pushPlain = (s: string, offset: number) => {
    if (caretAt != null && caretAt >= offset && caretAt <= offset + s.length) {
      const cut = caretAt - offset
      if (cut > 0) out.push(s.slice(0, cut))
      out.push(<span key={`caret`} data-caret="" />)
      if (cut < s.length) out.push(s.slice(cut))
      caretAt = null
    } else if (s) out.push(s)
  }
  for (const m of text.matchAll(TOKEN_RE)) {
    const idx = m.index ?? 0
    // Tags only count after whitespace/punctuation or at the start.
    if (idx > 0 && /[a-zA-Z0-9_]/.test(text[idx - 1])) continue
    pushPlain(text.slice(last, idx), last)
    if (caretAt === idx) {
      out.push(<span key="caret" data-caret="" />)
      caretAt = null
    }
    const tok = m[0]
    if (tok.toLowerCase().startsWith('@speaks(')) {
      out.push(
        <span key={key++} className="rounded-[4px] bg-sky-400/15 text-sky-200 shadow-[0_0_0_1px_rgb(56_189_248/0.15)]">
          {tok}
        </span>,
      )
    } else if (names.has(tok.slice(1))) {
      out.push(
        <span key={key++} className="rounded-[4px] bg-accent/15 text-accent shadow-[0_0_0_1px_rgb(198_255_61/0.18)]">
          {tok}
        </span>,
      )
    } else {
      out.push(
        <span key={key++} className="text-amber-200/90 underline decoration-amber-300/40 decoration-dotted underline-offset-4">
          {tok}
        </span>,
      )
    }
    last = idx + tok.length
  }
  pushPlain(text.slice(last), last)
  if (caretAt != null) out.push(<span key="caret" data-caret="" />)
  // A trailing newline needs content after it for the mirror to grow like the textarea.
  out.push('\u200b')
  return out
}

export function PromptInput({ value, onChange, maxChars, references, onSubmit }: Props) {
  const taRef = useRef<HTMLTextAreaElement>(null)
  const mirrorRef = useRef<HTMLDivElement>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const [picker, setPicker] = useState<PickerState | null>(null)
  const [active, setActive] = useState(0)
  const [pickerPos, setPickerPos] = useState<{ top: number; left: number } | null>(null)
  const pendingCaret = useRef<number | null>(null)

  const readyRefs = useMemo(() => references.filter((r) => r.status !== 'error'), [references])
  const names = useMemo(() => new Set(readyRefs.map((r) => r.name)), [readyRefs])

  const options: PickerOption[] = useMemo(() => {
    if (!picker) return []
    const q = picker.query.toLowerCase()
    const refs = readyRefs
      .filter((r) => r.name.includes(q))
      .sort((a, b) => Number(b.name.startsWith(q)) - Number(a.name.startsWith(q)))
      .map((ref) => ({ type: 'ref' as const, ref }))
    const speaks = 'speaks'.startsWith(q) ? [{ type: 'speaks' as const }] : []
    return [...refs, ...speaks]
  }, [picker, readyRefs])

  useEffect(() => {
    setActive((a) => Math.min(a, Math.max(0, options.length - 1)))
  }, [options.length])

  const autosize = useCallback(() => {
    const ta = taRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = `${Math.min(Math.max(ta.scrollHeight + 2, 150), 340)}px`
  }, [])

  useLayoutEffect(() => {
    autosize()
    if (pendingCaret.current != null && taRef.current) {
      const pos = pendingCaret.current
      pendingCaret.current = null
      taRef.current.focus()
      taRef.current.setSelectionRange(pos, pos)
    }
  }, [value, autosize])

  useLayoutEffect(() => {
    if (!picker || !mirrorRef.current || !wrapRef.current) {
      setPickerPos(null)
      return
    }
    const marker = mirrorRef.current.querySelector<HTMLElement>('[data-caret]')
    if (!marker) return
    const wrapW = wrapRef.current.clientWidth
    const top = marker.offsetTop - mirrorRef.current.scrollTop + 24
    const left = Math.max(8, Math.min(marker.offsetLeft, wrapW - 248))
    setPickerPos({ top: Math.min(top, wrapRef.current.clientHeight + 4), left })
  }, [picker, value])

  const syncScroll = () => {
    if (mirrorRef.current && taRef.current) mirrorRef.current.scrollTop = taRef.current.scrollTop
  }

  const detectTrigger = (text: string, caret: number) => {
    const before = text.slice(0, caret)
    const m = TRIGGER_RE.exec(before)
    if (m) {
      const query = m[2]
      const next = { start: caret - query.length - 1, query }
      setPicker((p) => {
        if (!p || p.start !== next.start) setActive(0)
        return next
      })
    } else {
      setPicker(null)
    }
  }

  const choose = (opt: PickerOption) => {
    if (!picker || !taRef.current) return
    const caret = taRef.current.selectionStart ?? value.length
    const before = value.slice(0, picker.start)
    const after = value.slice(caret)
    let insert: string
    let caretPos: number
    if (opt.type === 'ref') {
      insert = `@${opt.ref.name}${after.startsWith(' ') ? '' : ' '}`
      caretPos = before.length + insert.length
    } else {
      insert = '@speaks("")'
      caretPos = before.length + insert.length - 2
    }
    const next = (before + insert + after).slice(0, maxChars)
    pendingCaret.current = Math.min(caretPos, next.length)
    onChange(next)
    setPicker(null)
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (picker && options.length) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setActive((a) => (a + 1) % options.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setActive((a) => (a - 1 + options.length) % options.length)
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        choose(options[active])
        return
      }
    }
    if (picker && e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      setPicker(null)
      return
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault()
      onSubmit?.()
    }
  }

  const len = value.length
  const ratio = len / maxChars

  return (
    <div>
      <div
        ref={wrapRef}
        className="relative rounded-2xl border border-white/[0.08] bg-white/[0.03] transition-colors focus-within:border-white/20 focus-within:bg-white/[0.045]"
      >
        <div
          ref={mirrorRef}
          aria-hidden
          className="prompt-metrics pointer-events-none absolute inset-0 overflow-hidden rounded-2xl text-white/90"
        >
          {renderHighlighted(value, names, picker ? picker.start : null)}
        </div>
        <textarea
          ref={taRef}
          id="prompt"
          value={value}
          maxLength={maxChars}
          spellCheck={false}
          placeholder="Describe the shot… a lone astronaut walks through a neon-lit night market, slow dolly-in, rain on the visor"
          aria-label="Prompt"
          aria-autocomplete="list"
          aria-expanded={!!picker}
          onChange={(e) => {
            onChange(e.target.value)
            detectTrigger(e.target.value, e.target.selectionStart ?? e.target.value.length)
          }}
          onKeyDown={onKeyDown}
          onKeyUp={(e) => {
            if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key))
              detectTrigger(value, e.currentTarget.selectionStart ?? value.length)
          }}
          onClick={(e) => detectTrigger(value, e.currentTarget.selectionStart ?? value.length)}
          onBlur={() => setTimeout(() => setPicker(null), 120)}
          onScroll={syncScroll}
          className="prompt-metrics scroll-thin relative block w-full resize-none overflow-y-auto rounded-2xl bg-transparent text-transparent caret-white outline-none placeholder:text-white/25 focus-visible:outline-none"
          style={{ minHeight: 150 }}
        />

        {picker && pickerPos && (
          <div
            role="listbox"
            aria-label="References"
            className="toast-in absolute z-40 w-60 overflow-hidden rounded-xl border border-white/10 bg-[#18181b]/98 p-1 shadow-2xl shadow-black/70 backdrop-blur"
            style={{ top: pickerPos.top, left: pickerPos.left }}
          >
            {options.length === 0 ? (
              <div className="px-3 py-2.5 text-[12px] leading-snug text-white/45">
                {readyRefs.length ? 'No matching reference' : 'No references yet — add images, video or audio below.'}
              </div>
            ) : (
              options.map((opt, i) => (
                <button
                  key={opt.type === 'ref' ? opt.ref.key : 'speaks'}
                  type="button"
                  role="option"
                  aria-selected={i === active}
                  onMouseDown={(e) => {
                    e.preventDefault()
                    choose(opt)
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={cn(
                    'flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-[13px] transition-colors',
                    i === active ? 'bg-white/[0.08] text-white' : 'text-white/70',
                  )}
                >
                  {opt.type === 'ref' ? (
                    <>
                      <span className="flex size-7 shrink-0 items-center justify-center overflow-hidden rounded-md bg-white/5 text-white/50">
                        {opt.ref.kind === 'image' && opt.ref.previewUrl ? (
                          <img src={opt.ref.previewUrl} alt="" className="size-full object-cover" />
                        ) : (
                          <KindIcon kind={opt.ref.kind} className="size-3.5" />
                        )}
                      </span>
                      <span className="flex-1 truncate font-medium">@{opt.ref.name}</span>
                      <span className="text-[11px] text-white/30">{opt.ref.kind}</span>
                    </>
                  ) : (
                    <>
                      <span className="flex size-7 shrink-0 items-center justify-center rounded-md bg-sky-400/10 text-sky-300">
                        <MessageSquareQuote className="size-3.5" />
                      </span>
                      <span className="flex-1 truncate font-mono text-[12px]">@speaks("…")</span>
                      <span className="text-[11px] text-white/30">dialogue</span>
                    </>
                  )}
                </button>
              ))
            )}
          </div>
        )}
      </div>
      <div className="mt-2 flex items-start justify-between gap-3 px-1 text-[11px] leading-relaxed text-white/35">
        <p>
          Type <kbd className="rounded bg-white/[0.07] px-1 font-sans text-white/60">@</kbd> to tag a reference ·{' '}
          <code className="rounded bg-sky-400/10 px-1 text-sky-200/80">@speaks("…")</code> locks dialogue
        </p>
        <span
          className={cn(
            'shrink-0 tabular-nums transition-colors',
            ratio >= 1 ? 'text-rose-400' : ratio > 0.9 ? 'text-amber-300' : 'text-white/35',
          )}
          aria-live="polite"
        >
          {len.toLocaleString()} / {maxChars.toLocaleString()}
        </span>
      </div>
    </div>
  )
}
