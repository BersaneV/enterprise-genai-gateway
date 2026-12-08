import { Badge } from '@/components/ui/badge'
import type { Citation, ConfidenceLabel, Plan } from '@/lib/api'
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

export function Turn({ turn, onOpen }: { turn: TurnState; onOpen: (c: Citation) => void }) {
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
      {turn.plan && !turn.clarification && <Reasoning plan={turn.plan} />}
      {turn.text && <AnswerText turn={turn} onOpen={onOpen} />}
      {turn.status === 'error' && (
        <p role="alert" className="rounded-md border border-pencil/40 bg-pencil/8 px-3 py-2 text-sm text-pencil">
          Something went wrong: {turn.error}. Try again.
        </p>
      )}
      {turn.status === 'done' && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {turn.clarification ? (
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
        </div>
      )}
      {turn.citations.length > 0 && turn.grounded && <SourceList turn={turn} onOpen={onOpen} />}
    </article>
  )
}
