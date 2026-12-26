import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { PASSWORD, addLab, createCollege, menu, newPerson, register, turnOnMfa } from './people'

// Needs the containers started with AI_PROVIDER=fake: a test model with fixed
// rules that uses the real worker, MCP server and privacy checks.

/** Nothing may be wider than the screen. Tables scroll inside their own box. */
async function fits(page: Page) {
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect.soft(wide, page.url()).toBeLessThanOrEqual(0)
}

test('a problem is seen, diagnosed by the assistant, approved and fixed', async ({ browser }) => {
  test.setTimeout(240_000)
  const admin = await newPerson(browser, 'Ada Admin')
  const { page } = admin
  const picture = async (name: string, on = page) => {
    if (process.env.SCREENSHOTS) await on.screenshot({ path: `${process.env.SCREENSHOTS}/${name}.png`, fullPage: true })
  }
  await register(admin)
  await turnOnMfa(page)
  await createCollege(page, `Hill College ${randomUUID().slice(0, 4)}`)
  await addLab(page, 'Physics')
  await menu(page, 'Computers').click()
  await page.getByLabel('Number of computers').fill('6')
  await page.getByRole('button', { name: 'Create enrollment token' }).click()
  const token = await page.getByLabel('Enrollment token').inputValue()
  const options = ['run', '--no-sync', 'autopilot-simulator', '--count', '6', '--seconds', '200', '--executor']
  const simulator = spawn('uv', options, { cwd: '../..', stdio: ['pipe', 'ignore', 'ignore'] })
  simulator.stdin.end(`${token}\n`)
  try {
    // The dashboard fills by itself, and alerts open without anyone asking.
    await menu(page, 'Dashboard').click()
    const attention = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Needs attention' }) })
    await expect(attention.getByRole('link', { name: 'SIM-0004' })).toBeVisible({ timeout: 120_000 })
    await expect(page.getByText('6 sent data recently')).toBeVisible()
    const newest = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Newest alerts' }) })
    await expect(newest.getByText('Drive nearly full').first()).toBeVisible({ timeout: 90_000 })
    await expect(page.getByRole('img', { name: /^Processor, latest/ })).toBeVisible()
    await picture('dashboard')

    // Someone takes the alert.
    await menu(page, 'Alerts').click()
    const alert = page.getByRole('row', { name: /Drive nearly full.*SIM-0004/ })
    await expect(alert).toBeVisible()
    await picture('alerts')
    await alert.getByRole('button', { name: 'I’m on it' }).click()
    await expect(alert).toContainText('Someone is on it')
    await expect(alert).toContainText('Ada Admin')
    await page.getByRole('link', { name: 'Alert rules' }).click()
    await page.getByLabel('Name').fill('Memory in Physics')
    await page.getByLabel('Applies to').selectOption('Physics')
    await page.getByLabel('Measure').selectOption('Memory use')
    await page.getByLabel('Alert at (%)').fill('80')
    await page.getByLabel('Ends below (%)').fill('85')
    await page.getByRole('button', { name: 'Add rule' }).click()
    await expect(page.getByRole('alert')).toContainText('recovery threshold must be lower')
    await page.getByLabel('Name').fill('Memory in Physics')
    await page.getByLabel('Ends below (%)').fill('70')
    await page.getByRole('button', { name: 'Add rule' }).click()
    await expect(page.getByRole('row', { name: /Memory in Physics/ })).toBeVisible()
    await picture('alert-rules')

    // The lab has its own page.
    await menu(page, 'Labs').click()
    await page.getByRole('link', { name: 'Physics', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Physics' })).toBeVisible()
    await expect(page.getByRole('row', { name: /SIM-0001/ })).toContainText('Healthy')
    await picture('lab')

    // Maintenance must allow the action before anyone can suggest it.
    await menu(page, 'Maintenance').click()
    await page.getByRole('link', { name: 'Maintenance settings' }).click()
    await page.getByLabel('Reason', { exact: true }).first().fill('Weekly cleaning')
    await page.getByRole('button', { name: 'Turn maintenance on' }).click()
    await expect(page.getByRole('button', { name: 'Turn maintenance off' })).toBeVisible()
    const policy = page.getByRole('listitem').filter({ hasText: 'Delete old temporary files' })
    await policy.getByRole('textbox').fill('Weekly cleaning')
    await policy.getByRole('button', { name: 'Allow' }).click()
    await expect(page.getByRole('heading', { name: 'Delete old temporary files: allowed' })).toBeVisible()

    // AI diagnosis starts off. An administrator turns it on.
    await menu(page, 'AI assistant').click()
    await expect(page.getByText('AI diagnosis is off for this organization.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Continue' })).toHaveCount(0)
    await page.getByRole('link', { name: 'AI settings' }).click()
    await picture('ai-settings')
    await page.getByLabel('Reason', { exact: true }).fill('Trying it for one term')
    await page.getByRole('button', { name: 'Turn AI diagnosis on' }).click()
    await expect(page.getByRole('button', { name: 'Turn AI diagnosis off' })).toBeVisible()

    // The description loses every name before anything starts.
    await menu(page, 'Computers').click()
    await page.getByRole('link', { name: 'SIM-0004' }).click()
    await expect(page.getByRole('heading', { name: 'SIM-0004' })).toBeVisible()
    await picture('computer-page')
    await page.getByRole('main').getByRole('link', { name: 'Diagnose with AI' }).last().click()
    await page.getByLabel('What is wrong?').selectOption('It runs out of space')
    await page.getByLabel('Description (optional)').fill('Ada says SIM-0004 in Physics cannot save files')
    await page.getByRole('button', { name: 'Continue' }).click()
    const preview = page.getByTestId('preview')
    await expect(preview).toContainText('cannot save files')
    for (const name of ['Ada', 'SIM-0004', 'Physics']) await expect(preview).not.toContainText(name)
    await picture('assistant-preview')
    await page.getByRole('button', { name: 'Send this and start' }).click()

    // The assistant works through the MCP server and shows its evidence.
    await expect(page.getByRole('heading', { name: 'Diagnosis of SIM-0004' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Probable causes' })).toBeVisible({ timeout: 60_000 })
    await expect(page.getByText('A test model with fixed rules wrote this, not an AI.')).toBeVisible()
    await expect(page.getByText('Report from fixed rules', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Show the exact data' }).click()
    await expect(page.getByText(/^Request 1/)).toBeVisible()
    await picture('diagnosis')

    // Its suggestion waits for a person.
    const suggestion = page.getByRole('row', { name: /Delete old temporary files/ })
    await expect(suggestion).toContainText('Waiting for approval')
    await menu(page, 'Maintenance').click()
    await expect(menu(page, 'Maintenance')).toContainText('1 waiting for you')
    await picture('approvals')
    await page.getByRole('link', { name: 'Review' }).click()
    await expect(page.getByText('Reason, written by an AI. Check it yourself.')).toBeVisible()
    await page.getByRole('button', { name: 'Approve this action' }).click()
    await expect(page.getByText('The action finished.')).toBeVisible({ timeout: 40_000 })
    await menu(page, 'Maintenance').click()
    await expect(page.getByText('No request is waiting.')).toBeVisible()
    await expect(page.getByRole('row', { name: /Delete old temporary files.*Done/ })).toBeVisible()

    // All of it is on record.
    await menu(page, 'Audit log').click()
    await page.getByLabel('Show').selectOption('AI diagnoses')
    for (const event of ['diagnosis.requested', 'diagnosis.completed']) {
      await expect(page.getByRole('cell', { name: event, exact: true })).toBeVisible()
    }
    await expect(page.getByRole('cell', { name: 'action.approved', exact: true })).toHaveCount(0)
    await picture('audit-log')

    // A viewer sees the readings and can change nothing.
    await menu(page, 'People').click()
    const viewer = await newPerson(browser, 'Vik Viewer')
    await page.getByLabel('Email').fill(viewer.email)
    await page.getByLabel('Role').selectOption('viewer')
    await page.getByRole('button', { name: 'Create invitation' }).click()
    await viewer.page.goto(await page.getByLabel('Invitation link').inputValue())
    await viewer.page.getByLabel('Name').fill(viewer.name)
    await viewer.page.getByLabel('Password').fill(PASSWORD)
    await viewer.page.getByRole('button', { name: 'Create account and join' }).click()
    await viewer.page.getByRole('link', { name: /Hill College/ }).click()
    await expect(viewer.page.getByText('6 sent data recently')).toBeVisible()
    await menu(viewer.page, 'Alerts').click()
    await expect(viewer.page.getByRole('row', { name: /SIM-0004/ }).first()).toBeVisible()
    await expect(viewer.page.getByRole('button', { name: 'I’m on it' })).toHaveCount(0)
    await expect(viewer.page.getByRole('link', { name: 'Diagnose with AI' })).toHaveCount(0)
    await menu(viewer.page, 'AI assistant').click()
    await expect(viewer.page.getByRole('link', { name: 'It runs out of space' })).toBeVisible()
    await expect(viewer.page.getByRole('button', { name: 'Continue' })).toHaveCount(0)

    // Another college sees nothing of this one, even with the exact address.
    const stranger = await newPerson(browser, 'Sam Stranger')
    await register(stranger)
    await turnOnMfa(stranger.page)
    await createCollege(stranger.page, `Lake College ${randomUUID().slice(0, 4)}`)
    await stranger.page.goto(page.url())
    await expect(stranger.page.getByText('does not exist, or you cannot access it')).toBeVisible()

    // Every page works on a phone.
    await page.setViewportSize({ width: 375, height: 800 })
    const home = page.url().replace(/\/members$/, '')
    const pages = ['dashboard', 'labs', 'computers', 'alerts', 'alerts/rules', 'assistant', 'assistant/settings']
    pages.push('maintenance', 'maintenance/settings', 'ai', 'members', 'support', 'audit', 'settings')
    for (const path of pages) {
      await page.goto(`${home}/${path}`)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
      await expect(page.getByText('Loading…')).toHaveCount(0)
      await fits(page)
      if (['dashboard', 'alerts', 'maintenance'].includes(path)) await picture(`phone-${path}`)
    }
    await expect(menu(page, 'Labs')).toBeHidden()
    await page.getByRole('button', { name: 'Menu' }).click()
    await picture('phone-menu')
    await menu(page, 'Computers').click()
    await expect(page.getByRole('heading', { name: 'Computers' })).toBeVisible()
    await expect(menu(page, 'Labs')).toBeHidden()
    await page.getByRole('link', { name: 'SIM-0004' }).click()
    await expect(page.getByRole('heading', { name: 'SIM-0004' })).toBeVisible()
    await fits(page)
    await picture('phone-computer')
  } finally {
    simulator.kill()
  }
})
