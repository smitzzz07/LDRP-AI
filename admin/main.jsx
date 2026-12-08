import { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import Recaptcha from '../frontend/src/pages/Recaptcha.jsx'
import { Documents, Knowledge, Logs, Reports, Users } from './pages.jsx'
import { api, useAction, useData } from './shared.js'
import './style.css'

const storageKey = 'ldrp-admin-session'
const menus = [
  ['overview', 'Overview', '▦'],
  ['users', 'Users', '♙'],
  ['documents', 'Documents', '▤'],
  ['knowledge', 'Knowledge base', '◇'],
  ['reports', 'Reports', '▥'],
  ['logs', 'Logs', '≡'],
]

function Brand() {
  return <div className="brand"><span className="brand-mark">L</span><div>LDRP Assistant<small>Administration</small></div></div>
}

function Login({ onLogin }) {
  const [attempt, setAttempt] = useState(0)
  const loadCaptcha = useCallback(() => api('/auth/captcha'), [])
  const { data: challenge, error: captchaError } = useData(loadCaptcha, attempt)
  const [captchaToken, setToken] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function signIn(event) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    setBusy(true)
    setError('')
    try {
      const result = await api('/admin/login', {
        method: 'POST',
        body: {
          email: data.get('email'),
          password: data.get('password'),
          captcha_token: challenge.captcha_token || captchaToken,
          captcha_answer: data.get('answer') || '',
        },
      })
      onLogin(result.access_token, { id: result.user_id, name: result.name, email: result.email })
    } catch (failure) {
      setError(failure.message)
      setToken('')
      setAttempt((value) => value + 1)
    } finally {
      setBusy(false)
    }
  }

  return <main className="login-shell">
    <section className="login-brand"><Brand /><div><p className="eyebrow">LDRP-ITR</p><h1>Assistant<br />administration</h1><p>Manage accounts, documents, and the knowledge behind the assistant.</p></div></section>
    <section className="login-content"><form className="login-form" onSubmit={signIn}>
      <div><p className="eyebrow">Administrator access</p><h2>Sign in</h2><p className="muted">Use your LDRP Assistant administrator account.</p></div>
      <label>Email<input type="email" name="email" placeholder="you@example.com" autoComplete="username" required /></label>
      <label>Password<input type="password" name="password" autoComplete="current-password" required /></label>
      {challenge?.site_key && <Recaptcha key={attempt} siteKey={challenge.site_key} onToken={setToken} />}
      {challenge?.question && <label>Verification · {challenge.question}<input key={attempt} name="answer" inputMode="numeric" autoComplete="off" placeholder="Enter the answer" required /></label>}
      {captchaError && <div role="alert" className="error">{captchaError} <button type="button" className="text-button" onClick={() => setAttempt((value) => value + 1)}>Retry</button></div>}
      {!challenge && !captchaError && <p role="status" className="muted">Loading verification…</p>}
      {error && <div className="error" role="alert">{error}</div>}
      <button className="primary" disabled={busy || !challenge || (challenge.site_key && !captchaToken)}>{busy ? 'Signing in…' : 'Sign in'}</button>
      <a className="text-button" href="http://127.0.0.1:5173/">Back to chatbot ↗</a>
    </form></section>
  </main>
}

function Overview({ request, navigate }) {
  const load = useCallback(() => request('/admin/reports'), [request])
  const { data, error, loading, refresh } = useData(load)
  const stats = [
    ['users', 'Registered users', 'users', '♙'],
    ['conversations', 'Conversations', 'reports', '≡'],
    ['indexed_chunks', 'Indexed passages', 'knowledge', '◇'],
    ['uploads', 'Active PDF sessions', 'documents', '▤'],
  ]
  const quick = [
    ['users', 'Manage users', 'Search accounts and update access.'],
    ['documents', 'Document library', 'Add PDFs or manage active uploads.'],
    ['knowledge', 'Update the knowledge base', 'Review sources, crawl jobs, and the search index.'],
    ['logs', 'View activity', 'Inspect admin actions and chat operations.'],
  ]
  return <>
    <div className="page-heading"><div><h1>Overview</h1><p>Activity and resources across the LDRP Assistant.</p></div><button onClick={refresh} disabled={loading}>Refresh</button></div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="stats">{stats.map(([key, title, page, icon]) => <button className="stat" key={key} onClick={() => navigate(page)}>
      <span className="stat-icon" aria-hidden="true">{icon}</span><span className="stat-arrow" aria-hidden="true">↗</span>
      <strong>{data?.counts[key]?.toLocaleString() ?? '—'}</strong><span>{title}</span>
    </button>)}</div>
    <section className="panel quick-panel"><h2>Quick actions</h2><div className="quick-list">{quick.map(([page, title, description]) => <button key={page} onClick={() => navigate(page)}>
      <div><strong>{title}</strong><span>{description}</span></div><span aria-hidden="true">→</span>
    </button>)}</div></section>
  </>
}

function currentPage() {
  const value = window.location.hash.slice(1)
  return menus.some(([key]) => key === value) ? value : 'overview'
}

function PasswordForm({ request, close }) {
  const action = useAction()
  return <section className="panel password-panel" aria-label="Change administrator password">
    <div className="panel-head toolbar"><h2>Change password</h2><button onClick={close}>Close</button></div>
    <form className="password-form" onSubmit={(event) => {
      event.preventDefault()
      const form = event.currentTarget
      action.run('password', async () => {
        await request('/admin/password', { method: 'POST', body: Object.fromEntries(new FormData(form)) })
        form.reset()
      }, 'Password updated.')
    }}>
      <label>Current password<input name="current_password" type="password" autoComplete="current-password" required /></label>
      <label>New password<input name="new_password" type="password" autoComplete="new-password" minLength={12} maxLength={72} required /></label>
      {action.error && <div className="error" role="alert">{action.error}</div>}
      {action.message && <div className="notice" role="status">{action.message}</div>}
      <button className="primary" disabled={Boolean(action.busy)}>Save password</button>
    </form>
  </section>
}

function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem(storageKey) || '')
  const [account, setAccount] = useState(null)
  const [sessionError, setSessionError] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [page, setPage] = useState(currentPage)
  const signOut = useCallback(() => {
    sessionStorage.removeItem(storageKey)
    setAccount(null)
    setToken('')
    setSessionError('')
    setShowPassword(false)
  }, [])
  const request = useCallback(async (path, options = {}) => {
    try {
      return await api(path, { ...options, token })
    } catch (error) {
      if (error.status === 401) signOut()
      throw error
    }
  }, [token, signOut])

  useEffect(() => {
    const update = () => setPage(currentPage())
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])

  useEffect(() => {
    if (!token || account) return
    let active = true
    request('/admin/me').then((user) => {
      if (active) setAccount(user)
    }).catch((error) => {
      if (!active || error.status === 401) return
      if (error.status === 403) signOut()
      else setSessionError(error.message)
    })
    return () => { active = false }
  }, [account, request, signOut, token])

  function navigate(next) {
    setPage(next)
    window.location.hash = next
  }

  if (!token) return <Login onLogin={(next, user) => {
    sessionStorage.setItem(storageKey, next)
    setToken(next)
    setAccount(user)
  }} />
  if (!account) return <main className="session-gate"><p role="status">{sessionError || 'Checking administrator access…'}</p>{sessionError && <button onClick={signOut}>Return to sign in</button>}</main>

  const Component = { overview: Overview, users: Users, documents: Documents, knowledge: Knowledge, reports: Reports, logs: Logs }[page]
  return <div className="layout">
    <aside className="sidebar">
      <Brand />
      <nav aria-label="Administration">{menus.map(([key, label, icon]) => <a key={key} href={`#${key}`} aria-current={key === page ? 'page' : undefined}>
        <span aria-hidden="true">{icon}</span>{label}
      </a>)}</nav>
      <a className="chat-link" href="http://127.0.0.1:5173/">Open chatbot <span aria-hidden="true">↗</span></a>
    </aside>
    <div className="workspace">
      <header className="topbar"><span>Administration <span className="crumb">/</span> <strong>{menus.find(([key]) => key === page)[1]}</strong></span>
        <div className="account"><span className="avatar" aria-hidden="true">{account.name?.[0]?.toUpperCase() || 'A'}</span><span>{account.name}</span>
          <button aria-expanded={showPassword} onClick={() => setShowPassword((value) => !value)}>Password</button><button onClick={signOut}>Sign out</button></div>
      </header>
      <main className="content" id="main">
        {showPassword && <PasswordForm request={request} close={() => setShowPassword(false)} />}
        <Component key={page} request={request} navigate={navigate} />
      </main>
    </div>
  </div>
}

createRoot(document.getElementById('root')).render(<App />)
