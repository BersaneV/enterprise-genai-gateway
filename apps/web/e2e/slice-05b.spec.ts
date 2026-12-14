// Slice 5b on screen: an answer from the cache says so, claims no model wrote it now, and stays
// accessible (axe WCAG 2.1 AA). The API is simulated at the network edge, so this runs without a model.
import path from 'node:path'
import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

const SHOTS = path.resolve(import.meta.dirname, '../../../evals/reports/slice-05b')
const plan = { original: 'q', rewritten: 'q', expansions: [], sub_questions: [] }
const citation = {
  number: 1, doc_id: 'files/policies/password-standard.md', text: 'Passwords are rotated every 90 days.',
  parent_text: null, score: 0.93, cited: true, metadata: { domain: 'identity' },
}
const body = (extra: Record<string, unknown>) => ({
  answer_id: 'a-1', question: 'q', blocked: false, findings: [], answer: 'Every 90 days [1].', grounded: true,
  clarification: false, confidence: 0.93, confidence_label: 'high', citations: [citation], plan,
  prompt: 'rag-answer@1.0.0', conversation_id: 'c-1', model: 'qwen3.5:4b', truncated: false, ...extra,
})
const stream = (done: unknown) =>
  [['sources', { citations: [citation], confidence: 0.93, confidence_label: 'high', grounded: true }],
   ['token', { text: 'Every 90 days [1].' }], ['done', done]]
    .map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join('')

const fresh = body({
  cache: null, usage: { estimated_prompt_tokens: 600, input_tokens: 640, output_tokens: 41 },
  route: { selected: 'qwen3.5:4b', strategy: 'content', complexity: 0.07, cascade: [], fallbacks: [], reason: 'simple request (complexity 0.07 < 0.50)' },
})
const hit = (kind: string, similarity: number | null) => body({
  route: null, cache: { kind, similarity, model: 'qwen3.5:4b' },
  usage: { estimated_prompt_tokens: 0, input_tokens: 0, output_tokens: 0 },
})

async function expectAccessible(page: Page) {
  await page.waitForTimeout(600) // a new turn fades in over 300 ms; axe must read the settled colours
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([])
}

test('a cached answer says so and stays accessible', async ({ page }) => {
  const replies = [fresh, hit('exact', null), hit('semantic', 0.98)]
  await page.route('**/v1/**', async (route) => {
    const url = route.request().url()
    if (url.endsWith('/v1/answers/stream')) {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: stream(replies.shift()) })
    }
    return route.fulfill({ status: 404, json: { detail: 'not simulated' } })
  })
  await page.goto('/')
  const ask = async (q: string) => {
    await page.getByLabel('Question').fill(q)
    await page.getByRole('button', { name: 'Ask', exact: true }).click()
  }
  await ask('How often are passwords rotated?')
  await expect(page.getByRole('article').first().getByLabel('Model used')).toContainText('640 in / 41 out tokens')
  await ask('How often are passwords rotated?')
  const second = page.getByRole('article').nth(1)
  await expect(second.getByLabel('Served from cache')).toContainText('no language model was called')
  await expect(second.getByLabel('Model used')).toHaveCount(0)
  await ask('How frequently do passwords rotate?')
  const third = page.getByRole('article').nth(2)
  await expect(third.getByLabel('Served from cache')).toContainText('similarity 0.98')
  await page.waitForTimeout(600)
  await page.screenshot({ path: `${SHOTS}/e2e-1-from-cache.png` })
  await expectAccessible(page)
})
