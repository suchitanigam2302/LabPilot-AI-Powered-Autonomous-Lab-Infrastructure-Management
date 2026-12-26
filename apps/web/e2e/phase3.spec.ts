import { execFileSync, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { newPerson, register, turnOnMfa } from './people'

test('people decide what runs, and an AI client can only suggest', async ({ browser }) => {
  test.setTimeout(120_000)
  const admin = await newPerson(browser, 'Ada Admin')
  const { page } = admin
  const picture = async (name: string) => {
    if (process.env.SCREENSHOTS) {
      await page.screenshot({ path: `${process.env.SCREENSHOTS}/${name}.png`, fullPage: true })
    }
  }
  await register(admin)
  await turnOnMfa(page)
  await page.goto('/')
  await page.getByLabel('Name').fill(`West College ${randomUUID().slice(0, 4)}`)
  await page.getByRole('button', { name: 'Create organization' }).click()
  await expect(page.getByRole('heading', { name: /West College/ })).toBeVisible()
  await page.getByLabel('Name').fill('Physics')
  await page.getByRole('button', { name: 'Add lab' }).click()
  await expect(page.getByRole('cell', { name: 'Physics', exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Computers' }).click()
  await page.getByRole('button', { name: 'Create enrollment token' }).click()
  const enrollment = await page.getByLabel('Enrollment token').inputValue()
  const options = ['run', '--no-sync', 'autopilot-simulator', '--count', '1', '--seconds', '75', '--executor']
  const simulator = spawn('uv', options, { cwd: '../..', stdio: ['pipe', 'ignore', 'ignore'] })
  simulator.stdin.end(`${enrollment}\n`)
  try {
    const computer = page.getByRole('link', { name: 'SIM-0001' })
    await expect(async () => {
      await page.reload()
      await expect(computer).toBeVisible({ timeout: 2000 })
    }).toPass({ timeout: 30_000 })

    // Everything starts off.
    await computer.click()
    await expect(page.getByText('Maintenance is off for this organization.')).toBeVisible()
    await page.getByRole('link', { name: 'Maintenance', exact: true }).click()
    await page.getByRole('link', { name: 'Maintenance settings' }).click()
    await expect(page.getByRole('heading', { name: /: allowed/ })).toHaveCount(0)
    await page.getByLabel('Reason', { exact: true }).first().fill('Weekly cleaning')
    await page.getByRole('button', { name: 'Turn maintenance on' }).click()
    await expect(page.getByRole('button', { name: 'Turn maintenance off' })).toBeVisible()
    for (const title of ['Delete old temporary files', 'Synchronize the clock']) {
      const policy = page.getByRole('listitem').filter({ hasText: title })
      await policy.getByRole('textbox').fill('Weekly cleaning')
      await policy.getByRole('button', { name: 'Allow' }).click()
      await expect(page.getByRole('heading', { name: `${title}: allowed` })).toBeVisible()
    }
    await picture('maintenance-settings')

    // A person requests, a person approves, the computer reports.
    await page.getByRole('link', { name: 'Computers' }).click()
    await computer.click()
    await page.getByLabel('Action').selectOption('Delete old temporary files')
    await page.getByLabel('Older than (days)').fill('30')
    await page.getByLabel('Reason').fill('Drive is filling up')
    await picture('request-form')
    await page.getByRole('button', { name: 'Request this action' }).click()
    await expect(page.getByText('Waiting for approval')).toBeVisible()
    await expect(page.getByText('Personal folders are never touched.')).toBeVisible()
    await picture('request')
    await page.getByRole('button', { name: 'Approve this action' }).click()
    await expect(page.getByText('This is the person who requested it.')).toBeVisible()
    await expect(page.getByText('The action finished.')).toBeVisible({ timeout: 25_000 })
    await expect(page.getByRole('cell', { name: 'Signature checked, started' })).toBeVisible()
    await picture('request-done')

    // An AI client can suggest, and nothing happens until a person decides.
    await page.getByRole('link', { name: 'AI access' }).click()
    await page.getByLabel('Reason').fill('Trying it out')
    await page.getByRole('button', { name: 'Turn AI clients on' }).click()
    await page.getByLabel('Name of the client').fill('Office laptop')
    await page.getByLabel('It may').selectOption('propose')
    await page.getByRole('button', { name: 'Create token' }).click()
    const token = await page.getByLabel('Token', { exact: true }).inputValue()
    const input = `${await page.getByLabel('Server address').inputValue()}\n${token}\n`
    await picture('ai-access')
    const client = () =>
      execFileSync('uv', ['run', '--no-sync', 'python', 'apps/web/e2e/mcp_client.py'], {
        cwd: '../..',
        input,
        stdio: 'pipe',
      })
    client()
    await page.getByRole('link', { name: 'Maintenance', exact: true }).click()
    await expect(page.getByRole('cell', { name: 'AI client of Ada Admin' })).toBeVisible()
    await page.getByRole('link', { name: 'Synchronize the clock' }).click()
    await expect(page.getByText('Reason, written by an AI. Check it yourself.')).toBeVisible()
    await picture('ai-request')
    await page.getByLabel('Why not?').fill('The clock is fine')
    await page.getByRole('button', { name: 'Reject' }).click()
    await expect(page.getByText('Rejected by Ada Admin')).toBeVisible()

    // Disconnecting takes effect at once.
    await page.getByRole('link', { name: 'AI access' }).click()
    await page.getByRole('button', { name: 'Disconnect' }).click()
    await expect(page.getByRole('button', { name: 'Disconnect' })).toHaveCount(0)
    expect(client).toThrow()
  } finally {
    simulator.kill()
  }
})
