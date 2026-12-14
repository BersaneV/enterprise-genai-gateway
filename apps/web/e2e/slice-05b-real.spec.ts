// Slice 5b on the real stack (API, Postgres, Ollama): the same question asked in a new conversation
// comes back from the cache and the screen says so. Needs the ingested corpus, so it only runs when
// asked: ANSWER_CACHE=on E2E_COLLECTION=corpus-hierarchical npx playwright test e2e/slice-05b-real.spec.ts
import path from 'node:path'
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'

const SHOTS = path.resolve(import.meta.dirname, '../../../evals/reports/slice-05b')

test('a repeated question is shown as served from the cache', async ({ page }) => {
  test.skip(process.env.ANSWER_CACHE !== 'on', 'needs the real corpus and the cache enabled')
  await page.goto('/')
  const ask = async () => {
    await page.getByLabel('Question').fill('What is the minimum password length?')
    await page.getByRole('button', { name: 'Ask', exact: true }).click()
  }
  await ask()
  const first = page.getByRole('article').first()
  await expect(first.getByRole('button', { name: 'Lineage' })).toBeVisible()
  await page.getByRole('button', { name: 'New conversation' }).click()
  await ask()
  const again = page.getByRole('article').first()
  await expect(again.getByLabel('Served from cache')).toContainText('no language model was called')
  await expect(again.getByLabel('Model used')).toHaveCount(0)
  await page.waitForTimeout(600) // the turn fades in
  await page.screenshot({ path: `${SHOTS}/e2e-2-real-stack-cache.png` })
  const { violations } = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze()
  expect(violations.map((v) => v.id)).toEqual([])
})
