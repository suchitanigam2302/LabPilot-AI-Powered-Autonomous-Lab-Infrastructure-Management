import {
  useId,
  useState,
  type ComponentProps,
  type FormEvent,
  type ReactNode,
} from 'react'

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
}: {
  action: () => Promise<unknown>
  confirm?: string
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
      <Button look={look} disabled={busy} onClick={() => void run()}>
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

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-10">
      <h2 className="mb-4 text-lg font-semibold">{title}</h2>
      {children}
    </section>
  )
}

export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-300 text-slate-600">
          <tr>
            {head.map((name) => (
              <th key={name} scope="col" className="py-2 pr-4 font-medium">
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-200 align-top [&_td]:py-3 [&_td]:pr-4">{children}</tbody>
      </table>
    </div>
  )
}

/** Shows loading, failure or the loaded content. */
export function Loaded<T>({
  data,
  error,
  children,
}: {
  data: T | undefined
  error: Error | undefined
  children: (data: T) => ReactNode
}) {
  if (error) return <Notice kind="error">{error.message}</Notice>
  if (data === undefined) return <p className="text-sm text-slate-600">Loading…</p>
  return children(data)
}

export function CopyBox({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-end gap-2">
      <div className="grow">
        <Field label={label} value={value} readOnly onFocus={(event) => event.target.select()} />
      </div>
      <Button
        look="secondary"
        onClick={() => void navigator.clipboard.writeText(value).then(() => setCopied(true))}
      >
        {copied ? 'Copied' : 'Copy'}
      </Button>
    </div>
  )
}
