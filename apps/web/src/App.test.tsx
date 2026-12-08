// Oracle (4) front: the chat against a simulated API (no server, no model).
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const PASSAGE =
  '**SEV-1**: confirmed breach of customer data or ransomware on production. Page the incident commander immediately and notify the privacy office within one hour.'

const citation = {
  number: 1,
  doc_id: 'files/policies/incident-response-runbook.md',
  text: PASSAGE,
  parent_text: `## Severity levels\n\n- ${PASSAGE}\n- **SEV-2**: suspected compromise of a single workstation.`,
  score: 0.92,
  cited: true,
  metadata: { author: 'Larkspur', domain: 'policies', version: '1' },
}

const plan = {
  original: 'Who do we notify within one hour of a SEV-1 breach?',
  rewritten: 'Who must be notified within one hour of a SEV-1 customer data breach?',
  expansions: ['SEV-1 incident notification privacy office'],
  sub_questions: [],
}

function answer(overrides: Record<string, unknown> = {}) {
  return {
    answer: 'Notify the privacy office within one hour [1].',
    grounded: true,
    clarification: false,
    confidence: 0.92,
    confidence_label: 'high',
    citations: [citation],
    plan,
    prompt: 'rag-answer@1.0.0',
    conversation_id: 'c-1',
    ...overrides,
  }
}

function sse(events: [string, unknown][]): Response {
  const body = events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  const bytes = new TextEncoder().encode(body)
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      // split mid-event so the client has to buffer partial lines
      controller.enqueue(bytes.slice(0, 37))
      controller.enqueue(bytes.slice(37))
      controller.close()
    },
  })
  return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

function mockApi(response: () => Response | Promise<Response>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/v1/answers/stream')) return response()
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

async function ask(question: string) {
  const user = userEvent.setup()
  await user.type(screen.getByLabelText(/question/i), question)
  await user.click(screen.getByRole('button', { name: /^ask$/i }))
  return user
}

afterEach(() => vi.unstubAllGlobals())

describe('chat', () => {
  it('shows an empty state before the first question', () => {
    mockApi(() => sse([]))
    render(<App />)
    expect(screen.getByText(/ask a question about your documents/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^ask$/i })).toBeInTheDocument()
  })

  it('streams the answer and opens the cited passage', async () => {
    const fetchMock = mockApi(() =>
      sse([
        ['plan', plan],
        ['sources', { citations: [citation], confidence: 0.92, confidence_label: 'high', grounded: true }],
        ['token', { text: 'Notify the privacy office ' }],
        ['token', { text: 'within one hour [1].' }],
        ['done', answer()],
      ]),
    )
    render(<App />)
    const user = await ask(plan.original)

    expect(await screen.findByText(/notify the privacy office within one hour/i)).toBeInTheDocument()
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toContain('/v1/answers/stream')
    expect(JSON.parse(String(init.body))).toMatchObject({ question: plan.original })

    // reasoning and confidence are visible
    expect(screen.getByText(plan.rewritten)).toBeInTheDocument()
    expect(screen.getByText(/high/i)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /source 1/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/incident-response-runbook\.md/)).toBeInTheDocument()
    expect(within(dialog).getByText(/notify the privacy office within one hour/i)).toBeInTheDocument()
  })

  it('says when there is no evidence', async () => {
    mockApi(() =>
      sse([
        ['plan', { ...plan, original: 'Who painted the Mona Lisa?' }],
        ['sources', { citations: [], confidence: 0, confidence_label: 'low', grounded: false }],
        ['done', answer({ answer: 'No evidence found in the indexed documents.', grounded: false, citations: [], confidence: 0, confidence_label: 'low' })],
      ]),
    )
    render(<App />)
    await ask('Who painted the Mona Lisa?')
    expect(await screen.findByText(/no evidence/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /source 1/i })).not.toBeInTheDocument()
  })

  it('shows an error when the API fails', async () => {
    mockApi(() => new Response('{"detail":"model timed out"}', { status: 504 }))
    render(<App />)
    await ask('Who do we notify?')
    expect(await screen.findByRole('alert')).toHaveTextContent(/timed out|try again|error/i)
  })
})
