// Slice 4 review: the approval cards stay usable with several requests (names, focus, objects) and the
// screen keeps polling while a person is asked, so an expiry shows up.
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const approval = (id: string, args: Record<string, unknown>, status = 'pending') => ({
  id, review_id: 'r-1', agent: 'supervisor', tool: 'create_ticket', arguments: args,
  reason: 'Creates a ticket', status, decided_by: null,
})
const review = (status: string, approvals: unknown[]) => ({
  id: 'r-1', question: 'q', status, stop_reason: null, answer: '', error: '', trail: [],
  approvals, created_at: '2026-12-09T10:00:00Z',
})

function api(states: unknown[], decided?: unknown) {
  let step = 0
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const json = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status, headers: { 'Content-Type': 'application/json' } })
    if (init?.method === 'POST' && url.endsWith('/v1/reviews')) return json(review('running', []), 202)
    if (init?.method === 'POST' && url.includes('/decision')) return json(decided ?? review('running', []), 202)
    if (url.endsWith('/v1/reviews/r-1')) return json(states[Math.min(step++, states.length - 1)])
    if (url.endsWith('/v1/approvals')) return json([])
    return new Response('{}', { status: 404 })
  }))
}

async function start() {
  const user = userEvent.setup()
  render(<App />)
  await user.click(screen.getByRole('button', { name: 'Compliance review' }))
  await user.type(screen.getByLabelText('Review request'), 'Does the standard meet AC-7?')
  await user.click(screen.getByRole('button', { name: 'Start review' }))
  return user
}

afterEach(() => vi.unstubAllGlobals())

describe('approval cards', () => {
  it('names each button after its own request when several wait', async () => {
    api([review('awaiting_approval', [approval('a1', { title: 'First gap' }), approval('a2', { title: 'Second gap' })])])
    await start()
    const region = await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    expect(within(region).getByRole('button', { name: 'Approve create_ticket: First gap' })).toBeInTheDocument()
    expect(within(region).getByRole('button', { name: 'Deny create_ticket: Second gap' })).toBeInTheDocument()
    expect(within(region).queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
  })

  it('keeps the plain names for a single request and shows an object as JSON', async () => {
    api([review('awaiting_approval', [approval('a1', { title: 'Gap', meta: { control: 'AC-7', limit: 3 } })])])
    await start()
    const region = await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    expect(within(region).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
    expect(within(region).getByText('{"control":"AC-7","limit":3}')).toBeInTheDocument()
    expect(within(region).queryByText('[object Object]')).not.toBeInTheDocument()
  })

  it('moves focus to the outcome once a decision is sent', async () => {
    api([review('awaiting_approval', [approval('a1', { title: 'Gap' })])], review('running', [approval('a1', { title: 'Gap' }, 'approved')]))
    const user = await start()
    const region = await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    await user.type(within(region).getByLabelText('Approver name'), 'ana')
    await user.click(within(region).getByRole('button', { name: 'Approve' }))
    expect(await screen.findByRole('status')).toHaveFocus()
  })

  it('keeps polling while a person is asked: an expiry ends the wait', async () => {
    api([review('awaiting_approval', [approval('a1', { title: 'Gap' })]), review('denied', [approval('a1', { title: 'Gap' }, 'expired')])])
    await start()
    await screen.findByRole('region', { name: 'Pending approvals' }, { timeout: 4000 })
    expect(await screen.findByText('Denied: no ticket was created.', {}, { timeout: 7000 })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Pending approvals' })).not.toBeInTheDocument()
  })
})
