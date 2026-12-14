import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { LineageSheet } from '@/components/LineageSheet'
import { Reviews } from '@/components/Reviews'
import { SourceSheet } from '@/components/SourceSheet'
import { Turn, type TurnState } from '@/components/Turn'
import { Uploads } from '@/components/Uploads'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { ApiError, streamAnswer, type Citation } from '@/lib/api'
import { login, useAuth } from '@/lib/auth'

const EXAMPLES = [
  'Who do we notify within one hour of a SEV-1 customer data breach?',
  'How long are security audit logs retained?',
  'Can I paste customer data into a public chatbot?',
]

/** Who the questions are asked as (development logins only: see lib/auth.ts). Switching starts over,
 * because what a user may read decides what the answers can say. */
function Identity({ onSwitch }: { onSwitch: () => void }) {
  const { session, users } = useAuth()
  if (!session) return null
  const names = Object.keys(users)
  return (
    <div className="flex items-center gap-2 text-sm">
      <label htmlFor="identity" className="text-binding-foreground/80">
        Signed in as
      </label>
      <select
        id="identity"
        value={session.user}
        disabled={names.length === 0}
        onChange={(e) => void login(e.target.value).then(onSwitch)}
        className="rounded-md border border-white/30 bg-transparent px-2 py-1 text-binding-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        {(names.length ? names : [session.user]).map((name) => (
          <option key={name} value={name} className="bg-background text-foreground">
            {name} ({(users[name] ?? session.roles).join(', ') || 'no role'})
          </option>
        ))}
      </select>
    </div>
  )
}

function EmptyState({ onPick }: { onPick: (q: string) => void }) {
  return (
    <div className="mx-auto max-w-xl py-14">
      <h2 className="font-serif text-3xl leading-tight font-semibold text-balance">
        Ask a question about your documents
      </h2>
      <p className="mt-3 text-muted-foreground">
        Answers come only from the indexed policies and NIST SP 800-53 controls. Every claim points
        to the passage it was taken from; when nothing supports an answer, it says so.
      </p>
      <ul className="mt-8 grid gap-2" aria-label="Examples">
        {EXAMPLES.map((q) => (
          <li key={q}>
            <button
              type="button"
              onClick={() => onPick(q)}
              className="w-full rounded-md border border-border bg-paper px-4 py-3 text-left font-serif transition-[background-color,transform] duration-150 ease-out hover:bg-accent active:scale-[0.99] focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              {q}
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function App() {
  const [turns, setTurns] = useState<TurnState[]>([])
  const [question, setQuestion] = useState('')
  const [conversation, setConversation] = useState<string | null>(null)
  const [open, setOpen] = useState<Citation | null>(null)
  const [lineage, setLineage] = useState<string | null>(null)
  const [view, setView] = useState<'questions' | 'review'>('questions')
  const busy = turns.some((t) => t.status === 'searching' || t.status === 'streaming')
  const field = useRef<HTMLTextAreaElement>(null)
  const end = useRef<HTMLDivElement>(null)

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end', behavior: 'smooth' })
  }, [turns.length])

  function update(id: string, change: (t: TurnState) => Partial<TurnState>) {
    setTurns((all) => all.map((t) => (t.id === id ? { ...t, ...change(t) } : t)))
  }

  async function ask(event?: FormEvent) {
    event?.preventDefault()
    const text = question.trim()
    if (!text || busy) return
    const id = crypto.randomUUID()
    setQuestion('')
    setTurns((all) => [
      ...all,
      {
        id, question: text, text: '', status: 'searching', plan: null, citations: [], confidence: 0,
        label: 'low', grounded: true, clarification: false, prompt: '', error: null,
        errorStatus: null, model: '', route: null, answerId: null, sentAs: null, blocked: false, findings: [],
        cache: null, usage: null, truncated: false,
      },
    ])
    try {
      await streamAnswer(text, conversation, {
        plan: (plan) => update(id, () => ({ plan })),
        sources: (s) => update(id, () => ({ citations: s.citations, confidence: s.confidence,
          label: s.confidence_label, grounded: s.grounded, status: 'streaming' })),
        token: (chunk) => update(id, (t) => ({ text: t.text + chunk })),
        done: (a) => {
          setConversation(a.conversation_id)
          update(id, () => ({ text: a.answer, citations: a.citations, confidence: a.confidence,
            label: a.confidence_label, grounded: a.grounded, clarification: a.clarification,
            prompt: a.prompt, plan: a.plan, status: 'done', model: a.model ?? '', route: a.route ?? null,
            answerId: a.answer_id ?? null,
            sentAs: a.question ?? null, blocked: a.blocked ?? false, findings: a.findings ?? [],
            cache: a.cache ?? null, usage: a.usage ?? null, truncated: a.truncated ?? false }))
        },
      })
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      const status = error instanceof ApiError && error.status > 0 ? error.status : null
      update(id, () => ({ status: 'error', error: message.replace(/\.$/, ''), errorStatus: status }))
    }
    field.current?.focus()
  }

  function onKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) void ask(event)
  }

  return (
    <div className="flex min-h-dvh flex-col">
      <header className="bg-binding text-binding-foreground">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
          <div>
            <h1 className="text-lg leading-tight font-semibold tracking-tight">Policy desk</h1>
            <p className="text-sm leading-normal text-binding-foreground/80">Enterprise GenAI Gateway · grounded answers</p>
          </div>
          <nav aria-label="Sections" className="flex gap-1">
            {(
              [
                ['questions', 'Questions'],
                ['review', 'Compliance review'],
              ] as const
            ).map(([key, label]) => (
              <Button
                key={key}
                size="sm"
                variant="ghost"
                aria-current={view === key ? 'page' : undefined}
                className={`text-binding-foreground hover:bg-white/10 hover:text-binding-foreground ${view === key ? 'bg-white/15' : ''}`}
                onClick={() => setView(key)}
              >
                {label}
              </Button>
            ))}
          </nav>
          <Identity
            onSwitch={() => {
              setTurns([])
              setConversation(null)
            }}
          />
          {view === 'questions' && turns.length > 0 && (
          <Button
            size="sm"
            variant="ghost"
            className="text-binding-foreground hover:bg-white/10 hover:text-binding-foreground"
            disabled={busy}
            onClick={() => {
              setTurns([])
              setConversation(null)
            }}
          >
            New conversation
          </Button>
          )}
        </div>
      </header>

      {view === 'review' && (
        <div className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6">
          <Reviews />
        </div>
      )}

      <div hidden={view !== 'questions'} className="mx-auto grid w-full max-w-6xl flex-1 gap-8 px-4 py-6 sm:px-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <main className="flex min-w-0 flex-col">
          <div className="flex-1 space-y-10" aria-live="polite">
            {turns.length === 0 ? (
              <EmptyState onPick={(q) => { setQuestion(q); field.current?.focus() }} />
            ) : (
              turns.map((t) => <Turn key={t.id} turn={t} onOpen={setOpen} onLineage={setLineage} />)
            )}
            <div ref={end} />
          </div>

          <form onSubmit={ask} className="sticky bottom-0 mt-8 bg-background/95 pt-3 pb-4 backdrop-blur-[2px]">
            <label htmlFor="question" className="mb-1.5 block text-sm font-medium">
              Question
            </label>
            <div className="flex items-end gap-2">
              <Textarea
                id="question"
                ref={field}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={onKey}
                rows={2}
                maxLength={4000}
                placeholder="For example: how many failed logons lock an account?"
                className="min-h-14 resize-none bg-paper font-serif text-base"
                aria-describedby="question-hint"
              />
              <Button type="submit" disabled={busy || !question.trim()} className="h-14 px-5">
                Ask
              </Button>
            </div>
            <p id="question-hint" className="mt-1.5 text-sm leading-normal text-muted-foreground">
              Enter to ask, Shift+Enter for a new line.
              {conversation && ' Follow-up questions keep the conversation.'}
            </p>
          </form>
        </main>

        <aside className="border-t border-border pt-6 lg:border-t-0 lg:border-l lg:pt-0 lg:pl-6">
          <Uploads />
        </aside>
      </div>

      <SourceSheet citation={open} onClose={() => setOpen(null)} />
      <LineageSheet answerId={lineage} onClose={() => setLineage(null)} />
    </div>
  )
}
