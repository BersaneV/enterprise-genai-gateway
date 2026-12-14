// Slice 5a front: which model answered and why, the sign-in on the first 401, and the wording of the
// refusals (403 and 429) against a simulated API (no server, no model).
import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { logout } from './lib/auth'

const plan = { original: 'Q?', rewritten: 'Q?', expansions: [], sub_questions: [] }
const citation = {
  number: 1, doc_id: 'files/policies/password-standard.md', text: 'Passwords rotate every 90 days.',
  parent_text: null, score: 0.9, cited: true, metadata: {},
}

function done(extra: Record<string, unknown> = {}) {
  return {
    answer_id: 'a-1', question: 'Q?', blocked: false, findings: [], answer: 'Every 90 days [1].',
    grounded: true, clarification: false, confidence: 0.9, confidence_label: 'high',
    citations: [citation], plan, prompt: 'rag-answer@1.0.0', conversation_id: 'c-1',
    model: 'gpt-oss:20b',
    route: {
      selected: 'gpt-oss:20b', strategy: 'content', complexity: 0.81, cascade: ['qwen3.5:4b'],
      reason: 'complex request (complexity 0.81 >= 0.50)', fallbacks: [],
    },
    ...extra,
  }
}

function sse(events: [string, unknown][]): Response {
  const body = events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
}

const happy = () =>
  sse([
    ['plan', plan],
    ['sources', { citations: [citation], confidence: 0.9, confidence_label: 'high', grounded: true }],
    ['token', { text: 'Every 90 days [1].' }],
    ['done', done()],
  ])

async function ask(question = 'How often are passwords rotated?') {
  const user = userEvent.setup()
  await user.type(screen.getByLabelText(/question/i), question)
  await user.click(screen.getByRole('button', { name: /^ask$/i }))
  return user
}

beforeEach(() => logout())
afterEach(() => vi.unstubAllGlobals())

describe('the model that answered', () => {
  it.each([
    ['Blocked by policy', { blocked: true }],
    ['Needs more detail', { clarification: true }],
    ['Not grounded', { grounded: false }],
  ] as const)('omits model attribution for %s', async (label, flags) => {
    const result = done({ ...flags, citations: [], prompt: '', model: 'backup' })
    vi.stubGlobal('fetch', vi.fn(async () => sse([['done', result]])))
    render(<App />)
    await ask()
    expect(await screen.findByText(label)).toBeInTheDocument()
    expect(screen.queryByText(/Answered by/i)).not.toBeInTheDocument()
  })

  it('names the model and why the gateway chose it', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => happy()))
    render(<App />)
    await ask()
    const line = await screen.findByLabelText('Model used')
    expect(line).toHaveTextContent('Answered by gpt-oss:20b')
    expect(line).toHaveTextContent('complex request (complexity 0.81 >= 0.50)')
    expect(line).not.toHaveTextContent(/fell back/)
  })

  it.each(['granite4:3b', 'qwen3.5:4b'])('reports fallback only when the backup answered (answer by %s)', async (model) => {
    const route = { selected: 'qwen3.5:4b', strategy: 'static', complexity: null, cascade: ['granite4:3b'],
      reason: 'static routing: the catalog default', fallbacks: ['granite4:3b'] }
    vi.stubGlobal('fetch', vi.fn(async () => sse([
      ['plan', plan],
      ['sources', { citations: [citation], confidence: 0.9, confidence_label: 'high', grounded: true }],
      ['done', done({ model, route })],
    ])))
    render(<App />)
    await ask()
    const line = await screen.findByLabelText('Model used')
    expect(line).toHaveTextContent(`Answered by ${model}`)
    if (model === route.selected) expect(line).not.toHaveTextContent(/fell back/)
    else expect(line).toHaveTextContent('fell back from qwen3.5:4b')
  })
})

describe('sign-in', () => {
  function api(handlers: { tokens: string[]; stream: (auth: string | null) => Response }) {
    const calls: { url: string; auth: string | null }[] = []
    const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const auth = new Headers(init?.headers).get('Authorization')
      calls.push({ url, auth })
      if (url.endsWith('/v1/auth/dev-token')) {
        const user = (JSON.parse(String(init?.body)) as { username: string }).username
        handlers.tokens.push(user)
        const roles = user === 'caio' ? ['compliance-analyst'] : ['employee']
        return Response.json({ access_token: `token-${user}`, token_type: 'bearer', subject: user, roles })
      }
      if (url.endsWith('/v1/auth/dev-users')) return Response.json({ ana: ['employee'], caio: ['compliance-analyst'] })
      if (url.endsWith('/v1/answers/stream')) return handlers.stream(auth)
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', mock)
    return calls
  }

  it('logs in on the first 401, repeats the request with the token and offers the other users', async () => {
    const tokens: string[] = []
    const calls = api({ tokens, stream: (auth) => (auth ? happy() : Response.json({ detail: 'a bearer token is required' }, { status: 401 })) })
    render(<App />)
    const user = await ask()
    expect(await screen.findByLabelText('Model used')).toBeInTheDocument()
    expect(tokens).toEqual(['ana'])
    const streams = calls.filter((c) => c.url.endsWith('/v1/answers/stream'))
    expect(streams.map((c) => c.auth)).toEqual([null, 'Bearer token-ana'])

    const select = await screen.findByLabelText('Signed in as')
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'ana (employee)',
      'caio (compliance-analyst)',
    ])
    await act(async () => {
      await user.selectOptions(select, 'caio')
    })
    expect(tokens).toEqual(['ana', 'caio'])
    expect(screen.queryByLabelText('Model used')).not.toBeInTheDocument() // a new person starts a new conversation
  })

  it('shows the 401 when the API has no development login', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) =>
      String(input).endsWith('/v1/answers/stream')
        ? Response.json({ detail: 'a bearer token is required' }, { status: 401 })
        : new Response('{}', { status: 404 })))
    render(<App />)
    await ask()
    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-in required: a bearer token is required.')
    expect(screen.queryByLabelText('Signed in as')).not.toBeInTheDocument()
  })
})

describe('refusals', () => {
  it('a model or document the role may not use is "Not allowed", with no invitation to retry', async () => {
    vi.stubGlobal('fetch', vi.fn(async () =>
      Response.json({ detail: "model 'gpt-oss:20b' is not available to role(s) employee" }, { status: 403 })))
    render(<App />)
    await ask()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent("Not allowed: model 'gpt-oss:20b' is not available to role(s) employee.")
    expect(alert).not.toHaveTextContent(/try again/i)
  })

  it('a spent limit says which one and when it ends', async () => {
    const detail = 'token quota exhausted: 210 of 200 tokens used in this 3600 s window; retry in 41 s'
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ detail }, { status: 429, headers: { 'Retry-After': '41' } })))
    render(<App />)
    await ask()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(`Limit reached: ${detail}.`)
    expect(alert).not.toHaveTextContent(/try again/i)
  })
})
