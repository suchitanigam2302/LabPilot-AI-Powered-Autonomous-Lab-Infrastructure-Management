import { act, renderHook, waitFor } from '@testing-library/react'
import { expect, test } from 'vitest'
import { ApiError } from '../api/client'
import { useLoad } from './useLoad'

function start() {
  let answer: () => Promise<string> = () => Promise.resolve('reading')
  const load = () => answer()
  const { result, rerender } = renderHook(({ loader }) => useLoad(loader), { initialProps: { loader: load } })
  const fail = (status: number) => () => Promise.reject(new ApiError(status, 'x', `status ${status}`))
  return { result, rerender, fail, set: (next: () => Promise<string>) => (answer = next) }
}

test.each([0, 500, 503])('a refresh that fails with %i keeps the last reading and says so', async (status) => {
  const { result, fail, set } = start()
  await waitFor(() => expect(result.current.data).toBe('reading'))
  set(fail(status))
  act(() => result.current.reload())
  await waitFor(() => expect(result.current.error?.message).toBe(`status ${status}`))
  expect(result.current.data).toBe('reading')
})

test.each([401, 403, 404])('nothing old stays when the server says %i', async (status) => {
  const { result, fail, set } = start()
  await waitFor(() => expect(result.current.data).toBe('reading'))
  set(fail(status))
  act(() => result.current.reload())
  await waitFor(() => expect(result.current.error).toBeDefined())
  expect(result.current.data).toBeUndefined()
})

test('a failure never shows data of something else', async () => {
  const { result, rerender, fail } = start()
  await waitFor(() => expect(result.current.data).toBe('reading'))
  rerender({ loader: fail(500) })
  await waitFor(() => expect(result.current.error).toBeDefined())
  expect(result.current.data).toBeUndefined()
})
