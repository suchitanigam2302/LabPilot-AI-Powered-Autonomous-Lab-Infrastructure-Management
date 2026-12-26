import { useId, useState, type ComponentProps, type FormEvent, type ReactNode } from 'react'
import { Link, type LinkProps } from 'react-router'

const field =
  'mt-1 block w-full rounded-md border border-slate-400 bg-white px-3 py-2 text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-sky-700'

export function Field({ label, hint, ...input }: ComponentProps<'input'> & { label: string; hint?: string }) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <input id={id} className={field} aria-describedby={hint ? `${id}-hint` : undefined} {...input} />
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-sm text-slate-600">
          {hint}
        </p>
      )}
    </div>
  )
}

export function Select({ label, children, ...select }: ComponentProps<'select'> & { label: string }) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <select id={id} className={field} {...select}>
        {children}
      </select>
    </div>
  )
}

const buttonStyles = {
  primary: 'bg-sky-800 text-white hover:bg-sky-900',
  secondary: 'border border-slate-400 bg-white text-slate-900 hover:bg-slate-100',
  danger: 'border border-red-700 bg-white text-red-800 hover:bg-red-50',
}

export function Button({
  look = 'primary',
  className = '',
  ...button
}: ComponentProps<'button'> & { look?: keyof typeof buttonStyles }) {
  return (
    <button
      type="button"
      className={`rounded-md px-4 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-700 disabled:opacity-60 ${buttonStyles[look]} ${className}`}
      {...button}
    />
  )
}

export function TextArea({ label, hint, ...area }: ComponentProps<'textarea'> & { label: string; hint?: string }) {
  const id = useId()
  return (
    <div>
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      <textarea id={id} rows={3} className={field} aria-describedby={hint ? `${id}-hint` : undefined} {...area} />
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-sm text-slate-600">
          {hint}
        </p>
      )}
    </div>
  )
}

export function Notice({ kind, children }: { kind: 'error' | 'info' | 'success'; children: ReactNode }) {
  const styles = {
    error: 'border-red-300 bg-red-50 text-red-900',
    info: 'border-sky-300 bg-sky-50 text-sky-950',
    success: 'border-emerald-300 bg-emerald-50 text-emerald-950',
  }
  return (
    <div role={kind === 'error' ? 'alert' : 'status'} className={`rounded-md border px-4 py-3 text-sm ${styles[kind]}`}>
      {children}
    </div>
  )
}

/** A form that shows progress and errors. `onSubmit` receives the field values. */
export function Form({
  onSubmit,
  submit,
  children,
  className = 'space-y-4',
}: {
  onSubmit: (values: Record<string, string>) => Promise<unknown>
  submit: string
  children?: ReactNode
  className?: string
}) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function handle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    setBusy(true)
    setError('')
    try {
      await onSubmit(Object.fromEntries(new FormData(form)) as Record<string, string>)
      form.reset()
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <form onSubmit={(event) => void handle(event)} className={className}>
      {children}
      {error && <Notice kind="error">{error}</Notice>}
      <Button type="submit" disabled={busy}>
        {submit}
      </Button>
    </form>
  )
}

/** A button for an immediate action, with an optional confirmation question. */
export function ActionButton({
  action,
  confirm,
  children,
  look = 'secondary',
  label,
}: {
  action: () => Promise<unknown>
  confirm?: string
  /** For screen readers, when several buttons on a page have the same text. */
  label?: string
  children: ReactNode
  look?: keyof typeof buttonStyles
}) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function run() {
    if (confirm && !window.confirm(confirm)) return
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Button look={look} aria-label={label} disabled={busy} onClick={() => void run()}>
        {children}
      </Button>
      {error && (
        <p role="alert" className="mt-1 text-sm text-red-800">
          {error}
        </p>
      )}
    </>
  )
}

/** The page's name, for the page and the browser tab, with its main actions. */
export function PageTitle({ title, about, children }: { title: string; about?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <title>{`${title} · AI Lab Autopilot`}</title>
      <div>
        <h1 className="text-2xl font-semibold break-words">{title}</h1>
        {about && <div className="mt-1 max-w-prose text-sm text-slate-600">{about}</div>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-3 print:hidden">{children}</div>}
    </div>
  )
}

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-lg border border-slate-200 bg-white p-4 sm:p-6 print:border-0 print:p-0 ${className}`}>
      {children}
    </div>
  )
}

export function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="mt-6 min-w-0 rounded-lg border border-slate-200 bg-white p-4 sm:p-6 print:border-0 print:p-0">
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-3">
        <h2 className="text-lg font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  )
}

const linkStyles = {
  text: 'whitespace-nowrap text-sm font-medium text-sky-800 underline',
  primary:
    'rounded-md bg-sky-800 px-4 py-2 text-sm font-medium text-white hover:bg-sky-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-700',
  secondary:
    'rounded-md border border-slate-400 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-700',
}

export function ActionLink({ look = 'text', ...link }: LinkProps & { look?: keyof typeof linkStyles }) {
  return <Link className={linkStyles[look]} {...link} />
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="max-w-prose py-2 text-slate-700">{children}</p>
}

export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="relative overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-300 text-slate-600">
          <tr>
            {head.map((name, index) => (
              <th key={name || index} scope="col" className="py-2 pr-4 font-medium whitespace-nowrap">
                {name || <span className="sr-only">Actions</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-200 align-top [&_td]:py-3 [&_td]:pr-4">{children}</tbody>
      </table>
    </div>
  )
}

/** Name and value pairs. */
export function Facts({ items }: { items: (readonly [name: string, value: ReactNode])[] }) {
  return (
    <dl className="grid gap-x-8 gap-y-4 text-sm sm:grid-cols-2 xl:grid-cols-3">
      {items.map(([name, value]) => (
        <div key={name} className="min-w-0">
          <dt className="text-slate-600">{name}</dt>
          <dd className="break-words">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

/** Shows loading, failure or the loaded content. */
export function Loaded<T>({
  data,
  error,
  reload,
  children,
}: {
  data: T | undefined
  error: Error | undefined
  reload?: () => void
  children: (data: T) => ReactNode
}) {
  const problem = error && (
    <Notice kind="error">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span>
          {error.message}
          {data !== undefined && ' The page shows the last readings that arrived.'}
        </span>
        {reload && (
          <Button look="secondary" onClick={reload}>
            Try again
          </Button>
        )}
      </div>
    </Notice>
  )
  if (data === undefined) {
    return (
      problem ?? (
        <p role="status" className="py-2 text-sm text-slate-600">
          Loading…
        </p>
      )
    )
  }
  return (
    <>
      {problem && <div className="mb-4">{problem}</div>}
      {children(data)}
    </>
  )
}

export function CopyBox({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-end gap-2">
      <div className="grow">
        <Field label={label} value={value} readOnly onFocus={(event) => event.target.select()} />
      </div>
      <Button look="secondary" onClick={() => void navigator.clipboard.writeText(value).then(() => setCopied(true))}>
        {copied ? 'Copied' : 'Copy'}
      </Button>
    </div>
  )
}
