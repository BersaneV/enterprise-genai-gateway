// Slice 5a "done when" for the screen: it shows which model answered and why, signs in on the first 401,
// words 403 and 429 as refusals, and stays accessible (axe WCAG 2.1 AA) in each of those states. The API
// is simulated at the network edge, so this runs without a model; the real-model evidence of routing is
// `make bench` and the API transcripts in evals/reports/slice-05a/.
import path from 'node:path'
import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

const SHOTS = path.resolve(import.meta.dirname, '../../../evals/reports/slice-05a')
const plan = { original: 'q', rewritten: 'q', expansions: [], sub_questions: [] }
const citation = {
  number: 1, doc_id: 'files/policies/password-standard.md', text: 'Passwords are rotated every 90 days.',
  parent_text: null, score: 0.93, cited: true, metadata: { domain: 'identity' },
}
const body = (model: string, route: Record<string, unknown>) => ({
  answer_id: 'a-1', question: 'q', blocked: false, findings: [], answer: 'Every 90 days [1].', grounded: true,
  clarification: false, confidence: 0.93, confidence_label: 'high', citations: [citation], plan,
  prompt: 'rag-answer@1.0.0', conversation_id: 'c-1', model, route,
})
const stream = (done: unknown) =>
  [['plan', plan], ['sources', { citations: [citation], confidence: 0.93, confidence_label: 'high', grounded: true }],
   ['token', { text: 'Every 90 days [1].' }], ['done', done]]
    .map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join('')

async function expectAccessible(page: Page) {
  await page.waitForTimeout(600) // a new turn fades in over 300 ms; axe must read the settled colours
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([])
}

test('the model used, the sign-in and the refusals are visible and accessible', async ({ page }) => {
  const tokens: string[] = []
  const answers: Record<string, () => { status: number; contentType?: string; headers?: Record<string, string>; body: string }> = {
    'How often are passwords rotated?': () => ({
      status: 200, contentType: 'text/event-stream',
      body: stream(body('qwen3.5:4b', { selected: 'qwen3.5:4b', strategy: 'content', complexity: 0.07, cascade: ['granite4:3b'],
        reason: 'simple request (complexity 0.07 < 0.50)', fallbacks: [] })),
    }),
    'Compare the password rotation rules with the payroll retention rules and explain the gaps.': () => ({
      status: 200, contentType: 'text/event-stream',
      body: stream(body('granite4:3b', { selected: 'gpt-oss:20b', strategy: 'content', complexity: 0.78, cascade: ['qwen3.5:4b', 'granite4:3b'],
        reason: 'complex request (complexity 0.78 >= 0.50)', fallbacks: ['qwen3.5:4b', 'granite4:3b'] })),
    }),
    'What is the payroll retention period?': () => ({
      status: 403, body: JSON.stringify({ detail: "model 'gpt-oss:20b' is not available to role(s) employee" }),
    }),
    'And the audit log retention?': () => ({
      status: 429, headers: { 'Retry-After': '41' },
      body: JSON.stringify({ detail: 'token quota exhausted: 210 of 200 tokens used in this 3600 s window; retry in 41 s' }),
    }),
  }
  await page.route('**/v1/**', async (route) => {
    const url = route.request().url()
    const auth = route.request().headers().authorization
    if (url.endsWith('/v1/auth/dev-token')) {
      const user = (route.request().postDataJSON() as { username: string }).username
      tokens.push(user)
      return route.fulfill({ json: { access_token: `t-${user}`, token_type: 'bearer', subject: user, roles: ['employee'] } })
    }
    if (url.endsWith('/v1/auth/dev-users')) return route.fulfill({ json: { ana: ['employee'], caio: ['compliance-analyst'] } })
    if (url.endsWith('/v1/answers/stream')) {
      if (!auth) return route.fulfill({ status: 401, headers: { 'WWW-Authenticate': 'Bearer' }, json: { detail: 'a bearer token is required' } })
      const question = (route.request().postDataJSON() as { question: string }).question
      const make = answers[question]
      if (!make) return route.fulfill({ status: 404, json: { detail: 'not simulated' } })
      const r = make()
      return route.fulfill({ status: r.status, contentType: r.contentType ?? 'application/json', headers: r.headers, body: r.body })
    }
    return route.fulfill({ status: 404, json: { detail: 'not simulated' } })
  })

  await page.goto('/')
  const ask = async (q: string) => {
    await page.getByLabel('Question').fill(q)
    await page.getByRole('button', { name: 'Ask', exact: true }).click()
  }

  // 1. The first question gets a 401, the screen signs in as the default development user and repeats it.
  await ask('How often are passwords rotated?')
  const first = page.getByRole('article').first()
  await expect(first.getByLabel('Model used')).toContainText('Answered by qwen3.5:4b')
  await expect(first.getByLabel('Model used')).toContainText('simple request (complexity 0.07 < 0.50)')
  await expect(page.getByLabel('Signed in as')).toHaveValue('ana')
  expect(tokens).toEqual(['ana'])
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/e2e-1-model-used.png` })
  await expectAccessible(page)

  // 2. A request that had to fall back says so.
  await ask('Compare the password rotation rules with the payroll retention rules and explain the gaps.')
  const second = page.getByRole('article').nth(1)
  await expect(second.getByLabel('Model used')).toContainText('Answered by granite4:3b')
  await expect(second.getByLabel('Model used')).toContainText('fell back from gpt-oss:20b')
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/e2e-2-fallback.png` })
  await expectAccessible(page)

  // 3. A refusal because of the role: "Not allowed", and no invitation to retry.
  await ask('What is the payroll retention period?')
  const denied = page.getByRole('alert').first()
  await expect(denied).toContainText("Not allowed: model 'gpt-oss:20b' is not available to role(s) employee.")
  await expect(denied).not.toContainText(/try again/i)
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/e2e-3-not-allowed.png` })
  await expectAccessible(page)

  // 4. A spent quota says when the window ends.
  await ask('And the audit log retention?')
  const limited = page.getByRole('alert').nth(1)
  await expect(limited).toContainText('Limit reached: token quota exhausted')
  await expect(limited).toContainText('retry in 41 s')
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/e2e-4-limit.png` })
  await expectAccessible(page)
})
