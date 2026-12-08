// Slice 2 "done when": upload a corpus document, ask, get a streamed answer whose citation opens the
// right passage; a question outside the corpus gets "no evidence". Real Ollama, real index.
import path from 'node:path'
import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

const ROOT = path.resolve(import.meta.dirname, '../../..')
const RUNBOOK = path.join(ROOT, 'data/corpus/files/policies/incident-response-runbook.md')
const SHOTS = path.join(ROOT, 'evals/reports/slice-02')

/** WCAG 2.x A/AA rules (contrast included) on the page as it is now. */
async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([])
}

test('upload, streamed cited answer, no evidence outside the corpus', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Ask a question about your documents' })).toBeVisible()
  await page.screenshot({ path: `${SHOTS}/e2e-1-empty.png` })
  await expectAccessible(page)

  // 1. Upload a corpus document into an isolated collection and wait until it is indexed.
  await page.getByLabel('Upload documents').setInputFiles(RUNBOOK)
  const uploaded = page.getByRole('list', { name: 'Uploaded documents' }).getByRole('listitem').first()
  await expect(uploaded).toContainText('incident-response-runbook.md')
  await expect(uploaded).toContainText(/indexed · \d+ passages/)
  await page.screenshot({ path: `${SHOTS}/e2e-2-uploaded.png` })

  // 2. Ask; the answer streams in (caret visible while tokens arrive), then settles with sources.
  await page.getByLabel('Question').fill('Who do we notify within one hour of a SEV-1 customer data breach?')
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  const turn = page.getByRole('article').first()
  await expect(turn.locator('p.caret')).toBeVisible()
  await page.screenshot({ path: `${SHOTS}/e2e-3-streaming.png` })
  await expect(turn.getByText(/confidence \d/)).toBeVisible()
  await expect(turn.locator('p.caret')).toHaveCount(0)
  await expect(turn.locator('p.font-serif')).toContainText(/privacy office/i)
  await page.screenshot({ path: `${SHOTS}/e2e-4-answer.png` })
  await expectAccessible(page)

  // 3. The citation opens the uploaded document at the right passage.
  await turn.getByRole('button', { name: /^Source 1/ }).click()
  const sheet = page.getByRole('dialog')
  await expect(sheet).toContainText('uploads/incident-response-runbook.md')
  await expect(sheet.locator('mark')).toContainText('notify the privacy office within one hour')
  await page.waitForTimeout(800) // let the highlighter sweep finish
  await page.screenshot({ path: `${SHOTS}/e2e-5-citation.png` })
  await expectAccessible(page)
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()

  // 4. Outside the corpus: no evidence, no sources.
  await page.getByLabel('Question').fill('Who painted the Mona Lisa?')
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  const last = page.getByRole('article').last()
  await expect(last.getByText('Not grounded')).toBeVisible()
  await expect(last).toContainText('No evidence found in the indexed documents')
  await expect(last.getByRole('button', { name: /^Source/ })).toHaveCount(0)
  await page.screenshot({ path: `${SHOTS}/e2e-6-no-evidence.png` })
  await expectAccessible(page)
})
