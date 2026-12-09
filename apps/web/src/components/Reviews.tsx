import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import {
  decideApproval,
  getReview,
  pendingApprovals,
  startReview,
  type Approval,
  type Review,
  type ReviewStatus,
} from '@/lib/api'
import { cn } from '@/lib/utils'

const POLL_MS = 1000
const AWAITING_POLL_MS = 3000 // a person decides slowly; this still catches an expiry or a cancel

const STATUS: Record<ReviewStatus, string> = {
  running: 'The agents are working',
  awaiting_approval: 'Waiting for approval',
  completed: 'Completed',
  stopped: 'Stopped',
  denied: 'Denied: no ticket was created.',
  cancelled: 'Cancelled',
  failed: 'Failed',
}

const TONE: Record<string, string> = {
  ok: 'text-tick',
  running: 'text-amber',
  error: 'text-pencil',
  blocked: 'text-pencil',
  denied: 'text-pencil',
}

function statusLine(review: Review): string {
  const base = STATUS[review.status]
  if (review.status === 'stopped') return `${base}: ${review.stop_reason ?? 'limit reached'}`
  if (review.status === 'failed') return `${base}: ${review.error}`
  return base
}

function show(value: unknown): string {
  return typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value)
}

function ApprovalCard({
  approval,
  many,
  onDecide,
}: {
  approval: Approval
  many: boolean
  onDecide: (id: string, decision: 'approve' | 'deny', by: string) => Promise<void>
}) {
  const [name, setName] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const nameId = `approver-${approval.id}`
  // With several cards the bare words "Approve" and "Deny" would not say which request they decide.
  const label = (verb: string) => (many ? `${verb} ${approval.tool}: ${show(Object.values(approval.arguments)[0] ?? approval.id)}` : undefined)

  async function decide(decision: 'approve' | 'deny') {
    if (!name.trim()) {
      setProblem('Enter your name to decide.')
      return
    }
    setProblem(null)
    setBusy(true)
    try {
      await onDecide(approval.id, decision, name.trim())
    } finally {
      setBusy(false)
    }
  }

  return (
    <li className="rounded-md border border-border bg-paper p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="font-mono text-sm font-semibold">{approval.tool}</p>
        <p className="text-sm text-muted-foreground">requested by {approval.agent}</p>
      </div>
      <p className="mt-1 text-sm leading-normal text-muted-foreground">{approval.reason}</p>
      <dl className="mt-3 grid gap-x-4 gap-y-1.5 text-sm sm:grid-cols-[7rem_1fr]">
        {Object.entries(approval.arguments).map(([key, value]) => (
          <div key={key} className="contents">
            <dt className="text-muted-foreground">{key}</dt>
            <dd className="min-w-0 font-serif break-words">{show(value)}</dd>
          </div>
        ))}
      </dl>
      <div className="mt-4">
        <label htmlFor={nameId} className="mb-1 block text-sm font-medium">
          Approver name
        </label>
        <input
          id={nameId}
          value={name}
          maxLength={100}
          onChange={(e) => setName(e.target.value)}
          aria-invalid={problem ? true : undefined}
          aria-describedby={problem ? `${nameId}-problem` : undefined}
          className="h-10 w-full max-w-xs rounded-md border border-input bg-background px-3 text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        />
        {problem && (
          <p id={`${nameId}-problem`} className="mt-1.5 text-sm text-pencil">
            {problem}
          </p>
        )}
      </div>
      <div className="mt-4 flex gap-2">
        <Button disabled={busy} aria-label={label('Approve')} onClick={() => void decide('approve')}>
          Approve
        </Button>
        <Button variant="outline" disabled={busy} aria-label={label('Deny')} onClick={() => void decide('deny')}>
          Deny
        </Button>
      </div>
    </li>
  )
}

export function Reviews() {
  const [question, setQuestion] = useState('')
  const [review, setReview] = useState<Review | null>(null)
  const [pending, setPending] = useState<Approval[]>([])
  const [error, setError] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const alive = useRef(true)
  const statusEl = useRef<HTMLParagraphElement>(null)
  const [focusStatus, setFocusStatus] = useState(0)
  const status = review?.status
  // Pending approvals of this review (fresh from its poll) and of any other review.
  const own = (review?.approvals ?? []).filter((a) => a.status === 'pending')
  const waiting = [...own, ...pending.filter((a) => !own.some((o) => o.id === a.id))]

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  useEffect(() => {
    if (focusStatus > 0) statusEl.current?.focus()
  }, [focusStatus])

  const refreshPending = useCallback(async () => {
    try {
      const list = await pendingApprovals()
      if (alive.current) setPending(list)
    } catch {
      // the review poll reports API problems; the list stays as it was
    }
  }, [])

  // Poll while the agents work, and slowly while a person is asked (an expiry or a cancel ends it).
  const id = review?.id
  useEffect(() => {
    if (!id || (status !== 'running' && status !== 'awaiting_approval')) return
    const timer = window.setTimeout(async () => {
      try {
        const fresh = await getReview(id)
        if (alive.current) setReview(fresh)
        if (fresh.status === 'awaiting_approval') void refreshPending()
      } catch (e) {
        if (alive.current) setError(e instanceof Error ? e.message : String(e))
      }
    }, status === 'running' ? POLL_MS : AWAITING_POLL_MS)
    return () => window.clearTimeout(timer)
  }, [id, status, review, refreshPending])

  async function start(event: FormEvent) {
    event.preventDefault()
    const text = question.trim()
    if (!text || starting) return
    setStarting(true)
    setError(null)
    try {
      setReview(await startReview(text))
      void refreshPending()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setStarting(false)
    }
  }

  async function decide(approvalId: string, decision: 'approve' | 'deny', by: string) {
    try {
      const updated = await decideApproval(approvalId, decision, by)
      setReview(updated)
      setError(null)
      setFocusStatus((n) => n + 1) // the card that held focus is gone: move it to the outcome
      await refreshPending()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <main className="mx-auto w-full max-w-3xl min-w-0 space-y-8">
      <div>
        <h2 className="font-serif text-3xl leading-tight font-semibold text-balance">Compliance review</h2>
        <p className="mt-3 text-muted-foreground">
          Agents search the policies and the compliance database, judge the finding with a vote of several
          models and may propose a ticket. Nothing is created in the legacy system until a person approves it
          here.
        </p>
      </div>

      <form onSubmit={start}>
        <label htmlFor="review-request" className="mb-1.5 block text-sm font-medium">
          Review request
        </label>
        <Textarea
          id="review-request"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          rows={3}
          maxLength={4000}
          className="bg-paper font-serif text-base"
          placeholder="For example: does the password standard meet control AC-7?"
        />
        <Button type="submit" className="mt-3" disabled={starting || !question.trim()}>
          Start review
        </Button>
      </form>

      {error && (
        <p role="alert" className="rounded-md border border-pencil px-3 py-2 text-sm text-pencil">
          {error}
        </p>
      )}

      {review && (
        <section aria-labelledby="review-title" className="space-y-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 id="review-title" className="text-lg font-semibold">
              Review
            </h3>
            <p ref={statusEl} tabIndex={-1} role="status" className="text-sm font-medium outline-none">
              {statusLine(review)}
            </p>
          </div>
          <p className="font-serif text-muted-foreground">{review.question}</p>
          {review.trail.length > 0 && (
            <ol aria-label="Tool trail" className="space-y-1.5">
              {review.trail.map((call, i) => (
                <li key={`${i}-${call.agent}-${call.tool}`} className="rounded-md border border-border bg-paper px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <span>
                      <span className="text-muted-foreground">{call.agent}</span>{' '}
                      <span className="font-mono">{call.tool}</span>
                    </span>
                    <span className={cn('font-medium', TONE[call.status])}>{call.status}</span>
                  </div>
                  {call.output && (
                    <p className="mt-1 line-clamp-2 text-sm text-muted-foreground">{call.output}</p>
                  )}
                </li>
              ))}
            </ol>
          )}
          {review.answer && <p className="font-serif text-base leading-relaxed">{review.answer}</p>}
        </section>
      )}

      {waiting.length > 0 && (
        <section aria-labelledby="pending-title" className="space-y-3">
          <h3 id="pending-title" className="text-lg font-semibold">
            Pending approvals
          </h3>
          <ul className="space-y-3">
            {waiting.map((a) => (
              <ApprovalCard key={a.id} approval={a} many={waiting.length > 1} onDecide={decide} />
            ))}
          </ul>
        </section>
      )}
    </main>
  )
}
