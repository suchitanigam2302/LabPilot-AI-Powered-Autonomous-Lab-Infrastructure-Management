import { execFileSync } from 'node:child_process'
import { createHmac, randomUUID } from 'node:crypto'
import { expect, test, type Browser, type Page } from '@playwright/test'

const PASSWORD = 'correct horse battery'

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

async function newPerson(browser: Browser, name: string) {
  const page = await (await browser.newContext()).newPage()
  return { page, name, email: `${randomUUID().slice(0, 8)}@example.com` }
}

async function register({ page, name, email }: Awaited<ReturnType<typeof newPerson>>) {
  await page.goto('/register')
  await page.getByLabel('Name').fill(name)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByRole('heading', { name: 'Organizations' })).toBeVisible()
}

async function turnOnMfa(page: Page): Promise<string[]> {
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

test('a college is set up, staffed and helped by support', async ({ browser }) => {
  const admin = await newPerson(browser, 'Ada Admin')
  const page = admin.page
  const college = `North College ${randomUUID().slice(0, 4)}`

  await register(admin)
  await expect(page.getByText('Administrators need two-step verification')).toBeVisible()
  const recoveryCodes = await turnOnMfa(page)

  await page.goto('/')
  await page.getByLabel('Name').fill(college)
  await page.getByRole('button', { name: 'Create organization' }).click()
  await expect(page.getByRole('heading', { name: college })).toBeVisible()

  await page.getByLabel('Name').fill('Physics')
  await page.getByLabel('Monday opens').fill('09:00')
  await page.getByLabel('Monday closes').fill('18:00')
  await page.getByRole('button', { name: 'Add lab' }).click()
  await expect(page.getByRole('cell', { name: 'Mon 09:00–18:00' })).toBeVisible()

  // Signing in again needs the second step.
  await page.getByRole('button', { name: 'Sign out' }).click()
  await page.getByLabel('Email').fill(admin.email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await page.getByRole('button', { name: 'Use a recovery code' }).click()
  await page.getByLabel('Recovery code').fill(recoveryCodes[0] ?? '')
  await page.getByRole('button', { name: 'Verify' }).click()
  // Back to the page they were on.
  await expect(page.getByRole('heading', { name: college })).toBeVisible()

  // A technician joins with an invitation link and sees no administration.
  const technician = await newPerson(browser, 'Tom Technician')
  await page.getByRole('link', { name: 'People' }).click()
  await page.getByLabel('Email').fill(technician.email)
  await page.getByRole('button', { name: 'Create invitation' }).click()
  await technician.page.goto(await page.getByLabel('Invitation link').inputValue())
  await technician.page.getByLabel('Name').fill(technician.name)
  await technician.page.getByLabel('Password').fill(PASSWORD)
  await technician.page.getByRole('button', { name: 'Create account and join' }).click()
  await technician.page.getByRole('link', { name: college }).click()
  await expect(technician.page.getByRole('cell', { name: 'Physics' })).toBeVisible()
  await expect(technician.page.getByRole('link', { name: 'Audit log' })).toHaveCount(0)
  await expect(technician.page.getByRole('button', { name: 'Add lab' })).toHaveCount(0)

  // Support sees nothing until the college approves.
  await page.getByRole('link', { name: 'Settings' }).click()
  const slug = await page.getByTestId('slug').innerText()
  const support = await newPerson(browser, 'Sky Support')
  await register(support)
  execFileSync('docker', ['compose', 'run', '--rm', 'admin', 'add-support', support.email], {
    cwd: '../..',
    stdio: 'pipe',
  })
  await turnOnMfa(support.page)
  await support.page.goto('/support')
  await support.page.getByLabel('Organization ID').fill(slug)
  await support.page.getByLabel('Reason').fill('Investigating a sign-in problem')
  await support.page.getByRole('button', { name: 'Send request' }).click()
  await expect(support.page.getByRole('cell', { name: 'Waiting for a decision' })).toBeVisible()
  await support.page.goto('/')
  await expect(support.page.getByRole('link', { name: college })).toHaveCount(0)

  await page.getByRole('link', { name: 'Support access' }).click()
  await page.getByLabel('Allow for').selectOption('30')
  await page.getByRole('button', { name: 'Approve' }).click()
  await expect(page.getByRole('cell', { name: /^Active/ })).toBeVisible()
  await support.page.reload()
  await support.page.getByRole('link', { name: college }).click()
  await expect(support.page.getByText('Read-only support access')).toBeVisible()
  await expect(support.page.getByRole('cell', { name: 'Physics' })).toBeVisible()
  await expect(support.page.getByRole('button', { name: 'Edit Physics' })).toHaveCount(0)

  // Ending access works at once, and everything is on record.
  await page.getByRole('button', { name: 'End access now' }).click()
  await expect(page.getByRole('cell', { name: 'Ended by an administrator' })).toBeVisible()
  await support.page.reload()
  await expect(support.page.getByText('does not exist, or you cannot access it')).toBeVisible()
  await page.getByRole('link', { name: 'Audit log' }).click()
  for (const event of ['support.requested', 'support.approved', 'support.request', 'support.revoked']) {
    await expect(page.getByRole('cell', { name: event, exact: true }).first()).toBeVisible()
  }
  if (process.env.SCREENSHOTS) {
    for (const [name, link] of [['audit', 'Audit log'], ['labs', 'Labs'], ['people', 'People']] as const) {
      await page.getByRole('link', { name: link }).click()
      await expect(page.getByRole('table').first()).toBeVisible()
      await page.screenshot({ path: `${process.env.SCREENSHOTS}/${name}.png`, fullPage: true })
    }
  }
})

test('an existing user joins, and old sessions must confirm the password', async ({ browser }) => {
  const admin = await newPerson(browser, 'Ada Admin')
  const { page } = admin
  await register(admin)
  await turnOnMfa(page)
  await page.goto('/')
  await page.getByLabel('Name').fill('South College')
  await page.getByRole('button', { name: 'Create organization' }).click()
  await page.getByRole('link', { name: 'People' }).click()

  const member = await newPerson(browser, 'Vik Viewer')
  await register(member)
  await member.page.getByRole('button', { name: 'Sign out' }).click()
  await page.getByLabel('Email').fill(member.email)
  await page.getByLabel('Role').selectOption('viewer')
  await page.getByRole('button', { name: 'Create invitation' }).click()
  await member.page.goto(await page.getByLabel('Invitation link').inputValue())
  await member.page.getByRole('link', { name: 'Sign in to accept' }).click()
  await member.page.getByLabel('Email').fill(member.email)
  await member.page.getByLabel('Password').fill(PASSWORD)
  await member.page.getByRole('button', { name: 'Sign in' }).click()
  await member.page.getByRole('button', { name: 'Accept invitation' }).click()
  await expect(member.page.getByRole('link', { name: 'South College' })).toBeVisible()

  // Stand in for waiting ten minutes.
  const sql = `UPDATE sessions SET reauthenticated_at = now() - interval '1 hour'
    WHERE user_id = (SELECT id FROM users WHERE email = '${admin.email}')`
  execFileSync(
    'docker',
    ['compose', 'exec', '-T', 'postgres', 'psql', '-U', 'postgres', '-d', 'autopilot', '-c', sql],
    { cwd: '../..', stdio: 'pipe' },
  )
  await page.reload()
  page.on('dialog', (dialog) => void dialog.accept())
  const row = page.getByRole('row', { name: /Vik Viewer/ })
  await row.getByRole('button', { name: 'Remove' }).click()
  const prompt = page.getByRole('dialog', { name: 'Confirm it’s you' })
  await prompt.getByRole('button', { name: 'Cancel' }).click()
  await expect(row.getByRole('alert')).toHaveText('Cancelled. Nothing was changed.')
  await row.getByRole('button', { name: 'Remove' }).click()
  await prompt.getByLabel('Password').fill(PASSWORD)
  await prompt.getByRole('button', { name: 'Continue' }).click()
  await expect(row).toHaveCount(0)
})
