import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { expect, test } from '@playwright/test'
import { addLab, createCollege, menu, newPerson, register, turnOnMfa } from './people'

test('computers join a lab, problems are found, and monitoring can be stopped', async ({ browser }) => {
  test.setTimeout(150_000)
  const admin = await newPerson(browser, 'Ada Admin')
  const { page } = admin
  await register(admin)
  await turnOnMfa(page)
  await createCollege(page, `East College ${randomUUID().slice(0, 4)}`)
  await addLab(page, 'Physics')

  // Process monitoring starts off, and only the catalog can be chosen.
  await menu(page, 'Settings').click()
  await expect(page.getByRole('checkbox')).toHaveCount(4)
  await expect(page.getByRole('checkbox', { checked: true })).toHaveCount(0)
  await page.getByRole('checkbox', { name: /Antivirus engine/ }).check()
  await page.getByLabel('Reason').last().fill('Slow mornings')
  await page.getByRole('button', { name: 'Save selection' }).click()
  await expect(page.getByText('Saved. Computers follow')).toBeVisible()

  await menu(page, 'Computers').click()
  await page.getByLabel('Number of computers').fill('6')
  await page.getByRole('button', { name: 'Create enrollment token' }).click()
  const token = await page.getByLabel('Enrollment token').inputValue()
  execFileSync('uv', ['run', '--no-sync', 'autopilot-simulator', '--count', '6'], {
    cwd: '../..',
    input: `${token}\n`,
    stdio: 'pipe',
  })

  // The worker checks every minute: first for problems, then the alert rules a moment later.
  const row = (name: string) => page.getByRole('row', { name: new RegExp(name) })
  await expect(async () => {
    await page.reload()
    await expect(row('SIM-0004')).toContainText('Critical', { timeout: 3000 })
    await expect(row('SIM-0001')).toContainText('Healthy', { timeout: 3000 })
  }).toPass({ timeout: 90_000 })
  await expect(row('SIM-0002')).toContainText('Warning')
  await expect(row('SIM-0005')).toContainText('Warning')
  await expect(row('SIM-0006')).toContainText('Critical')
  if (process.env.SCREENSHOTS) {
    await page.screenshot({ path: `${process.env.SCREENSHOTS}/computers.png`, fullPage: true })
  }

  await page.getByRole('link', { name: 'SIM-0004' }).click()
  await expect(page.getByRole('heading', { name: /Drive nearly full/ })).toBeVisible()
  await expect(page.getByRole('img', { name: /Fullest drive, latest 96%/ })).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Antivirus engine' })).toBeVisible()
  if (process.env.SCREENSHOTS) {
    await page.getByRole('img', { name: /Processor/ }).hover()
    await page.screenshot({ path: `${process.env.SCREENSHOTS}/computer.png`, fullPage: true })
  }
  await page.getByLabel('Name', { exact: true }).fill('Front desk')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByRole('heading', { name: 'Front desk' })).toBeVisible()
  await page.getByRole('link', { name: 'Diagnostic report' }).click()
  await expect(page.getByRole('heading', { name: 'Diagnostic report: Front desk' })).toBeVisible()
  await expect(page.getByText('Move large course files to shared storage.')).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Fullest drive' })).toBeVisible()
  if (process.env.SCREENSHOTS) {
    await page.screenshot({ path: `${process.env.SCREENSHOTS}/report.png`, fullPage: true })
  }

  // The lab is set up again from an image, which takes a while. The computers keep their records.
  const orgId = page.url().split('/orgs/')[1]?.split('/')[0] ?? ''
  expect(orgId).toMatch(/^[0-9a-f-]{36}$/)
  const sql = `UPDATE computers SET last_seen_at = now() - interval '20 minutes' WHERE org_id = '${orgId}'`
  execFileSync(
    'docker',
    ['compose', 'exec', '-T', 'postgres', 'psql', '-U', 'postgres', '-d', 'autopilot', '-c', sql],
    {
      cwd: '../..',
      stdio: 'pipe',
    },
  )
  await menu(page, 'Computers').click()
  await page.getByLabel('Number of computers').fill('6')
  await page.getByRole('checkbox', { name: /Also accept reinstalled computers/ }).check()
  await page.getByRole('button', { name: 'Create enrollment token' }).click()
  await expect(page.getByText(/get their old record back/)).toBeVisible()
  await expect(page.getByRole('cell', { name: /Also for reinstalled computers/ })).toBeVisible()
  if (process.env.SCREENSHOTS) {
    await page.screenshot({ path: `${process.env.SCREENSHOTS}/reinstall.png`, fullPage: true })
  }
  execFileSync('uv', ['run', '--no-sync', 'autopilot-simulator', '--count', '6'], {
    cwd: '../..',
    input: `${await page.getByLabel('Enrollment token').inputValue()}\n`,
    stdio: 'pipe',
  })
  await page.reload()
  await expect(page.getByText('6 of 6 computers')).toBeVisible()
  await expect(row('Front desk')).toBeVisible()

  await menu(page, 'Settings').click()
  if (process.env.SCREENSHOTS) {
    await expect(page.getByRole('checkbox')).toHaveCount(4)
    await page.screenshot({ path: `${process.env.SCREENSHOTS}/settings.png`, fullPage: true })
  }
  await page.getByLabel('Reason').first().fill('Examination week')
  await page.getByRole('button', { name: 'Turn monitoring off' }).click()
  await expect(page.getByRole('button', { name: 'Turn monitoring on' })).toBeVisible()
  await menu(page, 'Computers').click()
  await expect(row('Front desk')).toContainText('Monitoring off')
})
