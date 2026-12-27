import { expect, test } from '@playwright/test'
import { PASSWORD, addLab, menu, turnOnMfa } from './people'

// Run by scripts/check_production.py. The strict content policy exists only there.
const link = process.env.INVITE_LINK
test.skip(!link, 'needs the production setup')
// The throwaway proxy signs its own certificate.
test.use({ ignoreHTTPSErrors: true })

test('the built app works under the content policy', async ({ page }) => {
  const blocked: string[] = []
  page.on('console', (message) => {
    if (/Content Security Policy|Refused to/.test(message.text())) blocked.push(message.text())
  })
  page.on('pageerror', (error) => blocked.push(error.message))
  await page.goto(link ?? '')
  await page.getByLabel('Name').fill('Bea Admin')
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account and join' }).click()
  await expect(page.getByRole('heading', { name: 'Organizations' })).toBeVisible({ timeout: 20_000 })
  await turnOnMfa(page) // Shows a QR code.
  await page.goto('/')
  await page.getByRole('link', { name: 'Browser College' }).click()
  await addLab(page, 'Physics')
  await menu(page, 'Dashboard').click()
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
  await menu(page, 'Alerts').click()
  await expect(page.getByRole('heading', { name: 'Alerts' })).toBeVisible()
  expect(blocked).toEqual([])
})
