// Oracle (5b) front: an answer from the cache says so and does not claim a model wrote it now; a
// fresh one names its model and its token count.
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { logout } from './lib/auth'

const plan = { original: 'Q?', rewritten: 'How often are passwords rotated?', expansions: [], sub_questions: [] }
const citation = {
  number: 1, doc_id: 'files/policies/password-standard.md', text: 'Passwords rotate every 90 days.',
  parent_text: null, score: 0.9, cited: true, metadata: {},
}
const route = {
  selected: 'qwen3.5:4b', strategy: 'content', complexity: 0.1, cascade: [], fallbacks: [],
  reason: 'simple request (complexity 0.10 < 0.50)',
}

function done(extra: Record<string, unknown> = {}) {
  return {
    answer_id: 'a-1', question: 'Q?', blocked: false, findings: [], answer: 'Every 90 days [1].',
    grounded: true, clarification: false, confidence: 0.9, confidence_label: 'high',
    citations: [citation], plan, prompt: 'rag-answer@1.0.0', conversation_id: 'c-1',
    model: 'qwen3.5:4b', route, cache: null, truncated: false,
    usage: { estimated_prompt_tokens: 600, input_tokens: 640, output_tokens: 41 },
    ...extra,
  }
}

const cached = (kind: 'exact' | 'semantic', similarity: number | null) =>
  done({
    route: null, cache: { kind, similarity, model: 'qwen3.5:4b' },
    usage: { estimated_prompt_tokens: 0, input_tokens: 0, output_tokens: 0 },
  })

function reply(body: unknown) {
  const events: [string, unknown][] = [
    ['sources', { citations: [citation], confidence: 0.9, confidence_label: 'high', grounded: true }],
    ['token', { text: 'Every 90 days [1].' }],
    ['done', body],
  ]
  const text = events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  vi.stubGlobal('fetch', vi.fn(async () => new Response(text, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })))
}

async function ask() {
  const user = userEvent.setup()
  await user.type(screen.getByLabelText(/question/i), 'How often are passwords rotated?')
  await user.click(screen.getByRole('button', { name: /^ask$/i }))
}

beforeEach(() => logout())
afterEach(() => vi.unstubAllGlobals())

describe('an answer from the cache', () => {
  it('says it is an exact repeat and that no model was called', async () => {
    reply(cached('exact', null))
    render(<App />)
    await ask()
    const line = await screen.findByLabelText('Served from cache')
    expect(line).toHaveTextContent('From cache')
    expect(line).toHaveTextContent('same question')
    expect(line).toHaveTextContent('no language model was called')
    expect(line).toHaveTextContent('originally written by qwen3.5:4b')
    expect(screen.queryByText(/Answered by/i)).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Model used')).not.toBeInTheDocument()
    expect(screen.queryByText(/Searched as/i)).not.toBeInTheDocument()
  })

  it('says how similar the earlier question was', async () => {
    reply(cached('semantic', 0.9834))
    render(<App />)
    await ask()
    expect(await screen.findByLabelText('Served from cache')).toHaveTextContent('similar question (similarity 0.98)')
  })

  it('leaves a fresh answer attributed to its model, with its tokens', async () => {
    reply(done())
    render(<App />)
    await ask()
    const line = await screen.findByLabelText('Model used')
    expect(line).toHaveTextContent('Answered by qwen3.5:4b')
    expect(line).toHaveTextContent('640 in / 41 out tokens')
    expect(screen.queryByLabelText('Served from cache')).not.toBeInTheDocument()
  })

  it('says when the answer was cut at the length limit', async () => {
    reply(done({ truncated: true }))
    render(<App />)
    await ask()
    expect(await screen.findByText(/cut at the length limit/i)).toBeInTheDocument()
  })
})
