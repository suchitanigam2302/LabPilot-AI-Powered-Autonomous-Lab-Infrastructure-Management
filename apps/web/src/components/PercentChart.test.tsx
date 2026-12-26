import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, test } from 'vitest'
import { PercentChart, segments } from './PercentChart'

afterEach(cleanup)

test('missing readings leave a gap', () => {
  const points = [0, 1, 2, 6, 7].map((at) => ({ at, value: at }))
  expect(segments(points, 1).map((s) => s.length)).toEqual([3, 2])
  expect(
    segments(
      [
        { at: 0, value: 1 },
        { at: 1, value: null },
        { at: 2, value: 1 },
      ],
      1,
    ),
  ).toHaveLength(2)
  expect(segments([], 1)).toEqual([])
})

test('values can be read with the keyboard', () => {
  const points = [10, 20, 30].map((value, i) => ({ at: i, value }))
  render(<PercentChart title="Memory" points={points} start={0} end={2} step={1} />)
  const chart = screen.getByRole('img', { name: /Memory, latest 30%/ })
  fireEvent.keyDown(chart, { key: 'ArrowLeft' })
  expect(screen.getByText('30%')).toBeDefined()
  fireEvent.keyDown(chart, { key: 'ArrowLeft' })
  expect(screen.getByText('20%')).toBeDefined()
})

test('an empty period says so', () => {
  render(<PercentChart title="Memory" points={[]} start={0} end={2} step={1} />)
  expect(screen.getByText('No readings in this period.')).toBeDefined()
})
