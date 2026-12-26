import { Component, type ReactNode } from 'react'
import { Button } from './ui'

/** Shows a way out instead of an empty page when something unexpected happens. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    if (!this.state.failed) return this.props.children
    return (
      <main role="alert" className="mx-auto max-w-md px-4 py-16">
        <h1 className="mb-2 text-2xl font-semibold">This page stopped working</h1>
        <p className="mb-6 text-slate-700">Nothing was changed. Load the page again, or go back to the start.</p>
        <Button onClick={() => window.location.reload()}>Load again</Button>{' '}
        <Button look="secondary" onClick={() => window.location.assign('/')}>
          Go to the start
        </Button>
      </main>
    )
  }
}
