import { useEffect, useMemo, useRef, useState } from 'react'
import { Clapperboard, Loader2, Sparkles } from 'lucide-react'
import type { Config, Resolution } from '../api'
import type { ClientJob } from '../hooks/useJobs'
import { jobRatio } from '../lib/utils'
import { JobCard, type JobHandlers } from './JobCard'

const EXAMPLES = [
  'A lone astronaut walks through a neon-lit night market in the rain, slow dolly-in, reflections on wet asphalt',
  'Macro shot of @image1 rotating on a black marble pedestal, soft rim light, drifting dust particles, product hero shot',
  'Two friends laugh on a rooftop at golden hour; she turns and says @speaks("We actually made it.") handheld, warm film grain',
  'Aerial FPV dive over misty pine forest at sunrise into a hidden waterfall, cinematic, volumetric light',
]

function useColumns(ref: React.RefObject<HTMLDivElement | null>) {
  const [cols, setCols] = useState(3)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const update = () => {
      const w = el.clientWidth
      setCols(w < 560 ? 1 : w < 900 ? 2 : w < 1400 ? 3 : 4)
    }
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [ref])
  return cols
}

interface Props extends JobHandlers {
  jobs: ClientJob[]
  config: Config
  versions: Record<string, Resolution>
  loading: boolean
  loadError: string | null
  onExample: (prompt: string) => void
}

export function Gallery({ jobs, config, versions, loading, loadError, onExample, ...handlers }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const cols = useColumns(ref)

  // Greedy masonry that preserves newest-first reading order left→right.
  const columns = useMemo(() => {
    const out: ClientJob[][] = Array.from({ length: cols }, () => [])
    const heights = new Array<number>(cols).fill(0)
    for (const job of jobs) {
      let target = 0
      for (let i = 1; i < cols; i++) if (heights[i] < heights[target] - 0.05) target = i
      out[target].push(job)
      heights[target] += 1 / jobRatio(job, config) + 0.18
    }
    return out
  }, [jobs, cols, config])

  return (
    <div ref={ref} className="min-h-full">
      {jobs.length === 0 ? (
        loading ? (
          <div className="flex h-[60vh] items-center justify-center text-white/30">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : (
          <div className="mx-auto flex min-h-[70vh] max-w-xl flex-col items-center justify-center px-6 text-center">
            <div className="relative mb-6">
              <div className="absolute inset-0 rounded-3xl bg-accent/20 blur-2xl" />
              <div className="relative flex size-14 items-center justify-center rounded-2xl border border-white/10 bg-raised text-accent">
                <Clapperboard className="size-6" />
              </div>
            </div>
            <h2 className="text-[22px] font-semibold tracking-tight text-white">Direct your first shot</h2>
            <p className="mt-2 text-[14px] leading-relaxed text-white/45">
              Describe a scene, tag references with <span className="text-accent/90">@name</span>, and lock dialogue with{' '}
              <code className="text-sky-200/80">@speaks("…")</code>. Your generations will appear here.
            </p>
            {loadError && (
              <p className="mt-3 rounded-lg border border-amber-400/20 bg-amber-400/[0.06] px-3 py-1.5 text-[12px] text-amber-200/80">
                {loadError}
              </p>
            )}
            <div className="mt-8 grid w-full gap-2 text-left">
              {EXAMPLES.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  onClick={() => onExample(ex)}
                  className="group flex items-start gap-3 rounded-2xl text-left border border-white/[0.07] bg-white/[0.02] px-4 py-3 text-[13px] leading-relaxed text-white/60 transition hover:border-white/15 hover:bg-white/[0.045] hover:text-white/90"
                >
                  <Sparkles className="mt-0.5 size-3.5 shrink-0 text-white/25 transition group-hover:text-accent" />
                  <span>{ex}</span>
                </button>
              ))}
            </div>
          </div>
        )
      ) : (
        <div className="flex items-start gap-4">
          {columns.map((col, i) => (
            <div key={i} className="flex min-w-0 flex-1 flex-col gap-5">
              {col.map((job) => (
                <JobCard key={job.id} job={job} config={config} version={versions[job.id]} {...handlers} />
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
