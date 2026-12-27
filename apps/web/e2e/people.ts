import { createHmac, randomUUID } from 'node:crypto'
import { expect, type Browser, type Page } from '@playwright/test'

export const PASSWORD = 'correct horse battery'

/** RFC 6238 code, as an authenticator app would show it. */
function totp(secret: string): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  const bits = [...secret].map((c) => alphabet.indexOf(c).toString(2).padStart(5, '0')).join('')
  const key = Buffer.from((bits.match(/.{8}/g) ?? []).map((byte) => parseInt(byte, 2)))
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000)))
  const hash = createHmac('sha1', key).update(counter).digest()
  const offset = (hash.at(-1) ?? 0) & 15
  return String((hash.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, '0')
}

export async function newPerson(browser: Browser, name: string) {
  const page = await (await browser.newContext()).newPage()
  return { page, name, email: `${randomUUID().slice(0, 8)}@example.com` }
}

export async function register({ page, name, email }: Awaited<ReturnType<typeof newPerson>>) {
  await page.goto('/register')
  await page.getByLabel('Name').fill(name)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account' }).click()
  // The first request after a start is slow, because hashing a password takes effort.
  await expect(page.getByRole('heading', { name: 'Organizations' })).toBeVisible({ timeout: 20_000 })
}

export async function turnOnMfa(page: Page): Promise<string[]> {
  await page.goto('/account')
  await page.getByRole('button', { name: 'Set up' }).click()
  await expect(page.getByRole('img', { name: 'Setup code' })).toBeVisible()
  await page.getByLabel('Code', { exact: true }).fill(totp(await page.getByTestId('mfa-secret').innerText()))
  await page.getByRole('button', { name: 'Turn on' }).click()
  const items = page.getByRole('list', { name: 'Recovery codes' }).getByRole('listitem')
  await expect(items).toHaveCount(10)
  const codes = await items.allInnerTexts()
  await page.getByRole('button', { name: 'I saved them' }).click()
  return codes
}

/** A page in the organization's menu. Names may carry a count, such as "Alerts 2 active". */
export const menu = (page: Page, name: string) =>
  page.getByRole('navigation', { name: 'Organization' }).getByRole('link', { name: new RegExp(`^${name}`) })

export async function createCollege(page: Page, name: string) {
  await page.goto('/')
  await page.getByLabel('Name').fill(name)
  await page.getByRole('button', { name: 'Create organization' }).click()
  await expect(page.getByTestId('organization')).toHaveText(name)
}

export async function addLab(page: Page, name: string) {
  await menu(page, 'Labs').click()
  await page.getByLabel('Name').fill(name)
  await page.getByLabel('When is the lab open?').selectOption('always')
  await page.getByRole('button', { name: 'Add lab' }).click()
  await expect(page.getByRole('link', { name, exact: true })).toBeVisible()
}
