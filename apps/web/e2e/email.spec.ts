import { expect, test, type Page } from '@playwright/test'
import { PASSWORD, addLab, createCollege, menu, newPerson, register, turnOnMfa } from './people'

const MAILBOX = process.env.MAILBOX_URL ?? 'http://localhost:8025'

/** The link in the newest email with this subject. The development mailbox holds every email. */
async function linkFrom(page: Page, to: string, subject: string): Promise<string> {
  let link: string | undefined
  await expect(async () => {
    const query = encodeURIComponent(`to:${to} subject:"${subject}"`)
    const found = await page.request.get(`${MAILBOX}/api/v1/search?query=${query}`)
    const [newest] = ((await found.json()) as { messages: { ID: string }[] }).messages
    expect(newest).toBeDefined()
    const message = await page.request.get(`${MAILBOX}/api/v1/message/${newest?.ID}`)
    link = /https?:\/\/\S+/.exec(((await message.json()) as { Text: string }).Text)?.[0]
    expect(link).toBeDefined()
  }).toPass({ timeout: 20_000 })
  return link ?? ''
}

test('an address is confirmed and a forgotten password replaced by email', async ({ browser }) => {
  const person = await newPerson(browser, 'Fay Forgetful')
  const { page, email } = person
  await register(person)

  await page.goto(await linkFrom(page, email, 'Confirm your email address'))
  await page.getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByText('Your address is confirmed.')).toBeVisible()

  // On another device, as after losing the first one.
  const other = await (await browser.newContext()).newPage()
  await other.goto('/')
  await other.getByRole('link', { name: /forgot/i }).click()
  // The page before also has a field with this name.
  await expect(other.getByRole('heading', { name: 'Forgot your password?' })).toBeVisible()
  await other.getByLabel('Email').fill(email)
  await other.getByRole('button', { name: 'Send a link' }).click()
  await expect(other.getByText('a link is on its way')).toBeVisible()

  const link = await linkFrom(other, email, 'Reset your')
  await other.goto(link)
  await other.getByLabel('New password').fill('purple river sandwich')
  await other.getByRole('button', { name: 'Change password' }).click()
  await expect(other.getByText('Your password was changed')).toBeVisible()

  // The first device is signed out, and only the new password works.
  await page.goto('/')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await page.getByLabel('Password').fill('purple river sandwich')
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Organizations' })).toBeVisible()

  // A link works once. A fragment alone does not reload the page.
  await other.goto('about:blank')
  await other.goto(link)
  await other.getByLabel('New password').fill('green mountain teacup')
  await other.getByRole('button', { name: 'Change password' }).click()
  await expect(other.getByRole('alert')).toBeVisible()
})

test('people choose which alerts they get by email', async ({ browser }) => {
  const person = await newPerson(browser, 'Nia Notified')
  const { page } = person
  await register(person)
  await turnOnMfa(page)
  const college = `Mail College ${Date.now()}`
  await createCollege(page, college)
  await addLab(page, 'Physics')
  await addLab(page, 'Chemistry')
  await menu(page, 'Alerts').click()
  await page.getByRole('link', { name: 'My emails' }).click()
  await page.getByLabel('All my labs, also new ones').uncheck()
  await page.getByLabel('Chemistry').check()
  await page.getByLabel('Send nothing during these hours').check()
  await page.getByLabel('From', { exact: true }).fill('18:30')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByText('Saved.')).toBeVisible()

  await page.reload()
  await expect(page.getByLabel('Chemistry')).toBeChecked()
  await expect(page.getByLabel('Physics')).not.toBeChecked()
  await expect(page.getByLabel('From', { exact: true })).toHaveValue('18:30')
})
