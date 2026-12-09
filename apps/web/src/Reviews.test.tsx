// Oracle (slice 4) front: the compliance review and the approval screen against a simulated API.
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const TICKET = { title: 'Lockout threshold above AC-7', description: 'Password standard locks at 5; AC-7 requires 3.', severity: 'high' }
const trail = [
  { agent: 'researcher', tool: 'search_documents', arguments: { query: 'failed logon attempts' }, status: 'ok', output: 'AC-7 ...' },
  { agent: 'analyst', tool: 'classify_compliance', arguments: {}, status: 'ok', output: 'non_compliant' },
]
const approval = (status: string, decidedBy: string | null = null) => ({
  id: 'ap-1', review_id: 'r-1', agent: 'supervisor', tool: 'create_ticket', arguments: TICKET,
  reason: 'Creates a ticket in the legacy system', status, decided_by: decidedBy,
})
const review = (status: string, extra: Record<string, unknown> = {}) => ({
  id: 'r-1', question: 'Does the password standard meet AC-7?', status, stop_reason: status === 'completed' ? 'end_turn' : 'interrupt',
  answer: '', error: '', trail, approvals: [], created_at: '2026-12-09T10:00:00Z', ...extra,
})

function api(states: Record<string, unknown>[]) {
  const posts: { url: string; body: unknown }[] = []
  let step = 0
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
    if (init?.method === 'POST') {
      posts.push({ url, body: init.body ? JSON.parse(String(init.body)) : null })
      if (url.endsWith('/v1/reviews')) return json(review('running', { trail: [] }), 202)
      if (url.includes('/decision')) { step = states.length - 1; return json(states[step], 202) }
      if (url.includes('/cancel')) return json(review('cancelled', { stop_reason: 'cancelled' }))
    }
    if (url.endsWith('/v1/reviews/r-1')) return json(states[Math.min(step++, states.length - 1)])
    if (url.endsWith('/v1/approvals')) {
      const current = states[Math.min(step, states.length - 1)] as { approvals: { status: string }[] }
      return json(current.approvals.filter((a) => a.status === 'pending'))
    }
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  return posts
}

async function open() {
  const user = userEvent.setup()
  render(<App />)
  await user.click(screen.getByRole('button', { name: 'Compliance review' }))
  return user
}

afterEach(() => vi.unstubAllGlobals())

describe('compliance review', () => {
  it('starts a review, shows the tool trail and pauses for approval', async () => {
    const posts = api([review('awaiting_approval', { approvals: [approval('pending')] })])
    const user = await open()
    await user.type(screen.getByLabelText('Review request'), 'Does the password standard meet AC-7?')
    await user.click(screen.getByRole('button', { name: 'Start review' }))
    expect(posts[0]).toEqual({ url: '/v1/reviews', body: { question: 'Does the password standard meet AC-7?' } })
    expect(await screen.findByText('Waiting for approval', {}, { timeout: 4000 })).toBeInTheDocument()
    const steps = within(screen.getByRole('list', { name: 'Tool trail' })).getAllByRole('listitem')
    expect(steps[0]).toHaveTextContent('researcher')
    expect(steps[0]).toHaveTextContent('search_documents')
    expect(steps[1]).toHaveTextContent('classify_compliance')
  })

  it('shows what is about to happen and approves with the approver name', async () => {
    const posts = api([review('awaiting_approval', { approvals: [approval('pending')] }), review('completed', { answer: 'Ticket T-1 created.', approvals: [approval('approved', 'ana')] })])
    const user = await open()
    await user.type(screen.getByLabelText('Review request'), 'Does the password standard meet AC-7?')
    await user.click(screen.getByRole('button', { name: 'Start review' }))
    const pending = await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    expect(within(pending).getByText('create_ticket')).toBeInTheDocument()
    expect(within(pending).getByText('Lockout threshold above AC-7')).toBeInTheDocument()
    expect(within(pending).getByText('high')).toBeInTheDocument()
    await user.click(within(pending).getByRole('button', { name: 'Approve' }))
    expect(await within(pending).findByText('Enter your name to decide.')).toBeInTheDocument()
    expect(posts.some((p) => p.url.includes('/decision'))).toBe(false)
    await user.type(within(pending).getByLabelText('Approver name'), 'ana')
    await user.click(within(pending).getByRole('button', { name: 'Approve' }))
    expect(posts.find((p) => p.url.includes('/decision'))).toEqual({ url: '/v1/approvals/ap-1/decision', body: { decision: 'approve', decided_by: 'ana' } })
    expect(await screen.findByText('Ticket T-1 created.', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Pending approvals' })).not.toBeInTheDocument()
  })

  it('denies and says that nothing was done', async () => {
    const posts = api([review('awaiting_approval', { approvals: [approval('pending')] }), review('denied', { stop_reason: 'denied', approvals: [approval('denied', 'bob')] })])
    const user = await open()
    await user.type(screen.getByLabelText('Review request'), 'Does the password standard meet AC-7?')
    await user.click(screen.getByRole('button', { name: 'Start review' }))
    const pending = await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    await user.type(within(pending).getByLabelText('Approver name'), 'bob')
    await user.click(within(pending).getByRole('button', { name: 'Deny' }))
    expect(posts.find((p) => p.url.includes('/decision'))?.body).toEqual({ decision: 'deny', decided_by: 'bob' })
    expect(await screen.findByText('Denied: no ticket was created.', {}, { timeout: 4000 })).toBeInTheDocument()
  })

  it('shows an API failure instead of hanging', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'reviews are not configured' }), { status: 503 })))
    const user = await open()
    await user.type(screen.getByLabelText('Review request'), 'Does the password standard meet AC-7?')
    await user.click(screen.getByRole('button', { name: 'Start review' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('reviews are not configured')
  })

  it('goes back to the chat', async () => {
    api([review('completed')])
    const user = await open()
    await user.click(screen.getByRole('button', { name: 'Questions' }))
    expect(screen.getByLabelText('Question')).toBeInTheDocument()
  })
})
