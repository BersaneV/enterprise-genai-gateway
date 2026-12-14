import { Badge } from '@/components/ui/badge'
import type { CacheInfo, Citation, ConfidenceLabel, Finding, Plan, RouteInfo, Usage } from '@/lib/api'
import { cn } from '@/lib/utils'

export interface TurnState {
  id: string
  question: string
  text: string
  status: 'searching' | 'streaming' | 'done' | 'error'
  plan: Plan | null
  citations: Citation[]
  confidence: number
  label: ConfidenceLabel
  grounded: boolean
  clarification: boolean
  prompt: string
  error: string | null
  errorStatus: number | null // the HTTP status of a refusal: 401, 403 and 429 get their own wording
  model: string // the model that answered (after any fallback)
  route: RouteInfo | null
  answerId: string | null
  sentAs: string | null // the question as the model received it (PII masked)
  blocked: boolean
  findings: Finding[]
  cache: CacheInfo | null // set when the answer was served from the cache
  usage: Usage | null
  truncated: boolean
}

const KIND: Record<string, string> = {
  prompt_injection: 'Prompt injection',
  forbidden_topic: 'Forbidden topic',
  toxicity: 'Toxicity',
  ungrounded: 'Not supported by the sources',
  pii: 'Personal data masked',
}

/** What the guardrails did: blocking findings, then masked personal data, one line each. */
function Findings({ findings }: { findings: Finding[] }) {
  const lines = [...new Set(findings.map((f) => `${KIND[f.kind] ?? f.kind} · ${f.detail.replace(/_/g, ' ')}`))]
  if (!lines.length) return null
  return (
    <ul className="flex flex-wrap gap-1.5 text-xs" aria-label="Policy findings">
      {lines.map((line) => (
        <li key={line} className="rounded-sm bg-muted px-1.5 py-0.5 text-muted-foreground">
          {line}
        </li>
      ))}
    </ul>
  )
}

const LABEL_TONE: Record<ConfidenceLabel, string> = {
  high: 'text-tick border-tick/40 bg-tick/8',
  medium: 'text-amber border-amber/40 bg-amber/8',
  low: 'text-pencil border-pencil/40 bg-pencil/8',
}

/** The answer with its [n] markers turned into buttons that open the cited passage. */
function AnswerText({ turn, onOpen }: { turn: TurnState; onOpen: (c: Citation) => void }) {
  const byNumber = new Map(turn.citations.map((c) => [c.number, c]))
  const parts = turn.text.split(/(\[\d+(?:\s*,\s*\d+)*\])/g)
  return (
    <p
      className={cn(
        'font-serif text-[1.0625rem] leading-relaxed whitespace-pre-line',
        turn.status === 'streaming' && 'caret',
        !turn.grounded && turn.status === 'done' && 'text-pencil',
      )}
    >
      {parts.map((part, i) => {
        const numbers = part.match(/^\[([\d,\s]+)\]$/)?.[1].split(',').map((n) => Number(n.trim()))
        if (!numbers || !numbers.every((n) => byNumber.has(n))) return part
        return numbers.map((n) => (
          <button
            key={`${i}-${n}`}
            type="button"
            onClick={() => onOpen(byNumber.get(n)!)}
            aria-label={`Open passage ${n}`}
            className="mx-0.5 inline-flex h-5 min-w-5 -translate-y-0.5 items-center justify-center rounded-sm border border-binding/50 px-1 align-middle font-sans text-[0.7rem] font-semibold text-binding transition-colors duration-150 hover:bg-highlight focus-visible:bg-highlight focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            {n}
          </button>
        ))
      })}
    </p>
  )
}

/** An earlier answer served again: nothing was generated now, and the line says so. */
function CacheLine({ cache }: { cache: CacheInfo }) {
  const match =
    cache.kind === 'exact' ? 'same question' : `similar question (similarity ${cache.similarity.toFixed(2)})`
  return (
    <p className="text-xs text-muted-foreground" aria-label="Served from cache">
      <span className="font-medium text-foreground/80">From cache </span>
      <span>
        · {match} · no language model was called · originally written by{' '}
        <span className="font-mono">{cache.model}</span>
      </span>
    </p>
  )
}

/** Which model answered and why the gateway chose it; a fallback names the model that failed. */
function ModelLine({ model, route, usage }: { model: string; route: RouteInfo | null; usage: Usage | null }) {
  if (!model) return null
  const fell = route && model !== route.selected && route.fallbacks.length > 0
  return (
    <p className="text-xs text-muted-foreground" aria-label="Model used">
      <span className="font-medium text-foreground/80">Answered by </span>
      <span className="font-mono">{model}</span>
      {route && <span> · {route.reason}</span>}
      {fell && <span> · fell back from {route.selected}</span>}
      {usage && <span> · {usage.input_tokens} in / {usage.output_tokens} out tokens</span>}
    </p>
  )
}

/** A refusal is not a failure to retry: say what was refused and, for a limit, when it ends. */
function Problem({ turn }: { turn: TurnState }) {
  const lead =
    turn.errorStatus === 403
      ? 'Not allowed'
      : turn.errorStatus === 429
        ? 'Limit reached'
        : turn.errorStatus === 401
          ? 'Sign-in required'
          : 'Something went wrong'
  // a refusal names its own remedy (the limit says when it ends); only a failure invites a retry
  const retry = turn.errorStatus === 401 || turn.errorStatus === 403 || turn.errorStatus === 429 ? '' : ' Try again.'
  return (
    <p role="alert" className="rounded-md border border-pencil/40 bg-pencil/8 px-3 py-2 text-sm text-pencil">
      {lead}: {turn.error}.{retry}
    </p>
  )
}

function Reasoning({ plan }: { plan: Plan }) {
  const extra = [...plan.expansions, ...plan.sub_questions]
  return (
    <div className="space-y-1 text-sm text-muted-foreground">
      <p>
        <span className="font-medium text-foreground/80">Searched as </span>
        <span>{plan.rewritten}</span>
      </p>
      {extra.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Expanded and sub-queries">
          {extra.map((q) => (
            <li key={q} className="rounded-sm bg-muted px-1.5 py-0.5 text-xs">
              {q}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function SourceList({ turn, onOpen }: { turn: TurnState; onOpen: (c: Citation) => void }) {
  const referenced = new Set(
    [...turn.text.matchAll(/\[([\d,\s]+)\]/g)].flatMap((m) => m[1].split(',').map((n) => Number(n.trim()))),
  )
  return (
    <ol className="grid gap-1.5" aria-label="Sources">
      {turn.citations.map((c) => (
        <li key={c.number}>
          <button
            type="button"
            onClick={() => onOpen(c)}
            className={cn(
              'group flex w-full items-baseline gap-3 rounded-md border border-border bg-paper px-3 py-2 text-left transition-[background-color,transform] duration-150 ease-out hover:bg-accent active:scale-[0.99] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
              !referenced.has(c.number) && 'border-dashed bg-transparent text-muted-foreground',
            )}
          >
            <span className="shrink-0 text-xs font-semibold text-binding">Source {c.number}</span>
            <span className="min-w-0 flex-1 truncate font-mono text-xs">{c.doc_id.split('/').pop()}</span>
            <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
              {referenced.has(c.number) ? 'cited · ' : 'retrieved · '}
              {c.score.toFixed(2)}
            </span>
          </button>
        </li>
      ))}
    </ol>
  )
}

export function Turn({
  turn,
  onOpen,
  onLineage,
}: {
  turn: TurnState
  onOpen: (c: Citation) => void
  onLineage: (answerId: string) => void
}) {
  return (
    <article className="animate-in fade-in-0 slide-in-from-bottom-2 space-y-3 duration-300" aria-labelledby={`q-${turn.id}`}>
      <h2 id={`q-${turn.id}`} className="text-base font-semibold text-foreground">
        {turn.question}
      </h2>
      {turn.status === 'searching' && (
        <p role="status" className="text-sm text-muted-foreground">
          Searching the documents…
        </p>
      )}
      {turn.sentAs && turn.sentAs !== turn.question && (
        <p className="text-sm text-muted-foreground">
          <span className="font-medium text-foreground/80">Sent as </span>
          <span className="font-mono text-xs">{turn.sentAs}</span>
        </p>
      )}
      {turn.plan && !turn.clarification && !turn.blocked && !turn.cache && <Reasoning plan={turn.plan} />}
      {turn.text && <AnswerText turn={turn} onOpen={onOpen} />}
      {turn.status === 'error' && <Problem turn={turn} />}
      {turn.status === 'done' && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {turn.blocked ? (
            <Badge variant="outline" className={LABEL_TONE.low}>
              Blocked by policy
            </Badge>
          ) : turn.clarification ? (
            <Badge variant="outline">Needs more detail</Badge>
          ) : turn.grounded ? (
            <Badge variant="outline" className={LABEL_TONE[turn.label]}>
              {turn.label[0].toUpperCase() + turn.label.slice(1)} confidence {turn.confidence.toFixed(2)}
            </Badge>
          ) : (
            <Badge variant="outline" className={LABEL_TONE.low}>
              Not grounded
            </Badge>
          )}
          {turn.prompt && <span className="font-mono">{turn.prompt}</span>}
          {turn.answerId && (
            <button
              type="button"
              onClick={() => onLineage(turn.answerId!)}
              className="rounded-sm px-1 font-medium text-binding underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              Lineage
            </button>
          )}
        </div>
      )}
      {turn.status === 'done' && turn.truncated && (
        <p className="text-xs text-muted-foreground">The answer was cut at the length limit.</p>
      )}
      {turn.status === 'done' && !turn.blocked && !turn.clarification && turn.grounded &&
        (turn.cache ? (
          <CacheLine cache={turn.cache} />
        ) : (
          <ModelLine model={turn.model} route={turn.route} usage={turn.usage} />
        ))}
      {turn.status === 'done' && <Findings findings={turn.findings} />}
      {turn.citations.length > 0 && turn.grounded && <SourceList turn={turn} onOpen={onOpen} />}
    </article>
  )
}
