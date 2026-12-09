import { useCallback, useRef, useState } from 'react'
import { localTime, useAction, useData, useKnowledgeUpdates } from './shared.js'

const PAGE = 25
const readable = (value) => String(value ?? '—').replaceAll('_', ' ')

function Heading({ title, description, state, connection }) {
  return <div className="page-heading"><div><h1>{title}</h1><p>{description}</p></div>
    <div className="actions">
      {connection && <span aria-live="polite"><Pill value={connection} tone={connection === 'Live' ? 'active' : 'queued'} /></span>}
      <button onClick={state.refresh} disabled={state.loading}>Refresh</button>
    </div></div>
}

function Status({ state, action }) {
  return <>
    {(state.error || action?.error) && <div className="error" role="alert">{action?.error || state.error}</div>}
    {action?.message && <div className="notice" role="status">{action.message}</div>}
  </>
}

function Pill({ value, tone = '' }) {
  return <span className={`pill ${tone || value}`}>{readable(value)}</span>
}

function Table({ headers, rows, empty = 'No records to display.', loading }) {
  return <div className="table-scroll"><table>
    <thead><tr>{headers.map((heading) => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
    <tbody>{rows.length ? rows.map(([key, ...cells]) => <tr key={key}>{cells.map((cell, index) => <td key={headers[index]}>{cell}</td>)}</tr>)
      : <tr><td className="empty" colSpan={headers.length}>{loading ? 'Loading…' : empty}</td></tr>}</tbody>
  </table></div>
}

function Pager({ offset, setOffset, next, count }) {
  return <div className="pager">
    <span>{count === undefined ? `Page ${offset / PAGE + 1}` : `${count.toLocaleString()} total`}</span>
    <button disabled={!offset} onClick={() => setOffset(offset - PAGE)}>Previous</button>
    <button disabled={!next} onClick={() => setOffset(offset + PAGE)}>Next</button>
  </div>
}

function Tabs({ tabs, value, change }) {
  return <div className="tabs" aria-label="View">{tabs.map(([key, title]) => <button key={key}
    aria-pressed={key === value} onClick={() => change(key)}>{title}</button>)}</div>
}

export function Users({ request }) {
  const [offset, setOffset] = useState(0)
  const [query, setQuery] = useState('')
  const load = useCallback(() => request(`/admin/users?offset=${offset}&q=${encodeURIComponent(query)}`), [offset, query, request])
  const state = useData(load)
  const action = useAction(state.refresh)
  function update(user) {
    const suspended = !user.suspended
    if (suspended && !window.confirm(`Suspend access for ${user.email}?`)) return
    action.run(user.id, () => request(`/admin/users/${user.id}`, { method: 'PATCH', body: { suspended } }),
      suspended ? 'Account suspended.' : 'Account reactivated.')
  }
  return <>
    <Heading title="Users" description="Search user accounts and manage access to the chatbot." state={state} />
    <Status state={state} action={action} />
    <section className="panel">
      <form className="panel-head toolbar" onSubmit={(event) => {
        event.preventDefault()
        setOffset(0)
        setQuery(String(new FormData(event.currentTarget).get('query')).trim())
      }}>
        <h2>User accounts</h2><div className="actions"><input name="query" aria-label="Search by name or email" placeholder="Search name or email" maxLength={160} />
          <button>Search</button></div>
      </form>
      <Table headers={['Account', 'Role', 'Status', 'Joined', 'Actions']} loading={state.loading}
        rows={(state.data?.items || []).map((user) => [
          user.id, <div className="cell-title"><strong>{user.name}</strong><small>{user.email} · ID {user.id}</small></div>,
          user.admin ? 'Administrator' : 'User', <Pill value={user.suspended ? 'suspended' : 'active'} />,
          localTime(user.created_at), user.admin ? '—' : <button disabled={Boolean(action.busy)} onClick={() => update(user)}>
            {action.busy === user.id ? 'Saving…' : user.suspended ? 'Reactivate' : 'Suspend'}</button>,
        ])} />
      <Pager offset={offset} setOffset={setOffset} next={offset + PAGE < (state.data?.total || 0)} count={state.data?.total} />
    </section>
  </>
}

export function Documents({ request }) {
  const [tab, setTab] = useState('library')
  const load = useCallback(() => request('/admin/documents'), [request])
  const state = useData(load)
  const action = useAction(state.refresh)
  const files = state.data?.files || []
  function upload(event) {
    event.preventDefault()
    const form = event.currentTarget
    const body = new FormData(form)
    action.run('upload', async () => {
      await request('/admin/documents', { method: 'POST', body })
      form.reset()
    }, 'PDF added. Rebuild the knowledge index to make it searchable.')
  }
  function change(file) {
    const operation = file.archived ? 'restore' : 'archive'
    if (!window.confirm(`${file.archived ? 'Restore' : 'Archive'} ${file.name}?`)) return
    action.run(file.name, () => request(`/admin/documents/file/${encodeURIComponent(file.name)}/${operation}`, { method: 'POST' }),
      'Library updated. Rebuild the knowledge index to apply the change.')
  }
  return <>
    <Heading title="Documents" description="Manage institutional PDFs and active user upload sessions." state={state} />
    <Status state={state} action={action} />
    <section className="panel">
      <Tabs tabs={[[ 'library', 'Library' ], [ 'archive', 'Archive' ], [ 'uploads', 'User uploads' ]]} value={tab} change={setTab} />
      {tab === 'library' && <form className="panel-head toolbar" onSubmit={upload}>
        <div><h2>Institutional files</h2><small className="muted">PDFs up to 40 MB</small></div>
        <div className="actions"><input aria-label="Select a PDF" type="file" name="file" accept=".pdf,application/pdf" required /><button className="primary" disabled={Boolean(action.busy)}>{action.busy === 'upload' ? 'Uploading…' : 'Add PDF'}</button></div>
      </form>}
      {tab !== 'uploads' ? <Table headers={['File', 'Size', 'Search index', 'Actions']} loading={state.loading}
        rows={files.filter((file) => file.archived === (tab === 'archive')).map((file) => [
          file.name, <strong>{file.name}</strong>, `${(file.size / 1024).toLocaleString(undefined, { maximumFractionDigits: 1 })} KB`,
          file.indexed_chunks ? `${file.indexed_chunks} passages` : '—',
          <div className="actions"><button disabled={Boolean(action.busy)} onClick={() => action.run(`file-${file.name}`, () =>
            request(`/admin/documents/file/${encodeURIComponent(file.name)}?archived=${file.archived}`, { download: file.name }))}>Download</button>
            {file.editable && <button disabled={Boolean(action.busy)} onClick={() => change(file)}>{file.archived ? 'Restore' : 'Archive'}</button>}</div>,
        ])} /> : <Table headers={['PDF', 'Owner', 'Pages', 'Passages', 'Actions']} loading={state.loading}
        empty="No active upload sessions." rows={(state.data?.uploads || []).map((file) => [
          file.document_id, <strong>{file.filename}</strong>, `User #${file.user_id}`, file.pages, file.chunks,
          <button disabled={Boolean(action.busy)} onClick={() => {
            if (!window.confirm(`End the upload session for ${file.filename}?`)) return
            action.run(file.document_id, () => request(`/admin/documents/uploads/${file.document_id}`, { method: 'DELETE' }), 'Upload session ended.')
          }}>End session</button>,
        ])} />}
    </section>
    <p className="muted"><a href="#knowledge">Open Knowledge base</a> to review web documents or rebuild the institutional index.</p>
  </>
}

function IndexPanel({ request, state }) {
  const action = useAction(state.refresh)
  const index = state.data
  const running = index?.build.status === 'running'
  return <section className="panel index-panel">
    <div className="panel-head toolbar"><div><h2>Institutional search index</h2>
      <p className="muted">{index ? `${index.indexed_chunks.toLocaleString()} passages from ${index.indexed_sources.toLocaleString()} sources` : 'Loading index status…'}</p></div>
      <div className="actions">{index && <Pill value={index.build.status} />}
        <button className="primary" disabled={!index || running || Boolean(action.busy)} onClick={() => {
          if (!window.confirm('Rebuild the institutional index from the current document library?')) return
          action.run('rebuild', () => request('/admin/index/rebuild', { method: 'POST' }), 'Index rebuild started.')
        }}>{running ? 'Rebuilding…' : 'Rebuild index'}</button></div>
    </div>
    {index?.build.finished && <p className="inset muted">{index.build.status === 'failed'
      ? `Rebuild failed${index.build.error ? ` (${index.build.error})` : ''}. The previous index is still available.`
      : `Last completed ${localTime(index.build.finished)}`}</p>}
    <Status state={state} action={action} />
  </section>
}

function WebKnowledge({ request, options, cursors, refreshVersion }) {
  const [tab, setTab] = useState('documents')
  const [offset, setOffset] = useState(0)
  const [filter, setFilter] = useState('')
  const [preview, setPreview] = useState(null)
  const crawlForm = useRef(null)
  const load = useCallback(() => request(`/admin/knowledge/${tab}?limit=${PAGE}&offset=${offset}&status=${encodeURIComponent(filter)}`),
    [tab, offset, filter, request])
  const state = useData(load, `${cursors[tab] ?? ''}:${refreshVersion}`, true)
  const action = useAction(state.refresh)
  const records = Array.isArray(state.data) ? state.data : []

  function crawl(event) {
    event.preventDefault()
    const form = event.currentTarget
    const values = new FormData(form)
    const body = Object.fromEntries(values)
    body.course ||= null
    body.department ||= null
    body.academic_year = body.academic_year ? Number(body.academic_year) : null
    action.run('crawl', async () => {
      await request('/admin/knowledge/crawl', { method: 'POST', body })
      setTab('jobs')
      setOffset(0)
    }, 'Crawl queued.')
  }
  function review(doc, operation) {
    if (!window.confirm(`${operation[0].toUpperCase()}${operation.slice(1)} this source?`)) return
    action.run(doc.id, () => request(`/admin/knowledge/documents/${doc.id}/${operation}`, { method: 'POST' }),
      'Knowledge document updated.')
  }
  function recrawl(doc) {
    const [institution, topic, course, department, academic_year] = doc.scope.split('|')
    const values = { topic, institution, course, department, academic_year, url: doc.url }
    const fields = crawlForm.current.elements
    for (const [name, value] of Object.entries(values)) fields.namedItem(name).value = value || ''
    fields.namedItem('topic').focus()
  }
  return <>
    <section className="panel">
      <div className="panel-head"><h2>Queue an official crawl</h2><p className="muted">Leave the URL blank to use the default institutional sources.</p></div>
      <form ref={crawlForm} className="crawl-form" onSubmit={crawl}>
        <label>Institution<select name="institution"><option>LDRP</option><option>KSV</option></select></label>
        <label>Topic<select name="topic" defaultValue="general">{options.topics.map((topic) => <option key={topic} value={topic}>{readable(topic)}</option>)}</select></label>
        <label>Course<select name="course"><option value="">Any</option>{options.courses.map((course) => <option key={course}>{course}</option>)}</select></label>
        <label>Department<select name="department"><option value="">Any</option>{options.departments.map((department) => <option key={department}>{department}</option>)}</select></label>
        <label>Academic year<input type="number" name="academic_year" min="2000" max="2100" placeholder="Optional" /></label>
        <label className="crawl-url">Official URL<input type="url" name="url" placeholder="https://…" maxLength={1600} /></label>
        <button className="primary" disabled={Boolean(action.busy)}>{action.busy === 'crawl' ? 'Queuing…' : 'Queue crawl'}</button>
      </form>
    </section>
    <Status state={state} action={action} />
    <section className="panel">
      <Tabs tabs={[[ 'documents', 'Web documents' ], [ 'jobs', 'Crawl jobs' ], [ 'sources', 'Registered sources' ]]}
        value={tab} change={(next) => { setTab(next); setOffset(0); setPreview(null) }} />
      {tab === 'documents' && <>
        <div className="panel-head toolbar"><h2>Source review</h2>
          <label className="inline-field">Status<select value={filter} onChange={(event) => { setFilter(event.target.value); setOffset(0) }}>
            {['', 'active', 'review', 'rejected', 'removed', 'superseded'].map((status) => <option key={status} value={status}>{status || 'All'}</option>)}
          </select></label>
        </div>
        <Table headers={['Source', 'Status', 'Fetched', 'Actions']} loading={state.loading} rows={records.map((doc) => [
          doc.id, <div className="cell-title"><strong>{doc.title || doc.url}</strong><small>{doc.url}</small>
            <small>{doc.scope.split('|').filter(Boolean).map(readable).join(' · ')}</small></div>,
          <div className="cell-title"><span><Pill value={doc.status} /></span><small>{doc.passage_count} passages</small>
            {doc.publication_blocker
              ? <small className="review-blocker">{doc.publication_blocker}</small>
              : doc.reason && <small>{readable(doc.reason)}</small>}</div>, localTime(doc.fetched),
          <div className="actions">
            {doc.passage_count > 0 && <button disabled={Boolean(action.busy)} onClick={() => action.run(`preview-${doc.id}`, async () => {
              const chunks = await request(`/admin/knowledge/documents/${doc.id}/chunks`)
              setPreview({ title: doc.title || doc.url, chunks })
            })}>View passages</button>}
            <button disabled={Boolean(action.busy)} onClick={() => action.run(`download-${doc.id}`, () =>
              request(`/admin/knowledge/documents/${doc.id}/original`, { download: `${doc.id}.original` }))}>Original</button>
            {doc.publication_blocker && <button disabled={Boolean(action.busy)} onClick={() => recrawl(doc)}>Adjust crawl</button>}
            {doc.actions
              .map((operation) => <button key={operation} disabled={Boolean(action.busy)} onClick={() => review(doc, operation)}>{operation}</button>)}
          </div>,
        ])} />
      </>}
      {tab === 'jobs' && <>
        <div className="panel-head toolbar"><h2>Crawl jobs</h2><button onClick={state.refresh} disabled={state.loading}>Refresh jobs</button></div>
        <Table headers={['Job', 'Scope', 'Status', 'Queued', 'Result']} loading={state.loading} rows={records.map((job) => [
          job.id, `#${job.id}`, <div className="cell-title"><strong>{readable(job.spec.category || job.spec.topic)}</strong><small>{job.seed || job.spec.institution}</small></div>,
          <Pill value={job.status} />, localTime(job.created), job.result ? <details><summary>Details</summary><pre>{JSON.stringify(job.result, null, 2)}</pre></details> : '—',
        ])} />
      </>}
      {tab === 'sources' && <>
        {state.data?.featured?.length > 0 && <div className="featured-source">
          <h2>Official KSV references</h2>
          <p>Kadi Sarva Vishwavidyalaya pages cited by the chatbot.</p>
          <ul>{state.data.featured.map((source) => <li key={source.url}>
            <a href={source.url} target="_blank" rel="noreferrer">{source.title} ↗</a>
          </li>)}</ul>
        </div>}
        <form className="panel-head toolbar" onSubmit={(event) => {
          event.preventDefault()
          const form = event.currentTarget
          const url = new FormData(form).get('url')
          action.run('source', async () => {
            await request('/admin/knowledge/sources', { method: 'POST', body: { url } })
            form.reset()
          }, 'Official source registered.')
        }}><h2>Registered sources</h2><div className="actions"><input type="url" name="url" aria-label="Official source URL" placeholder="https://…" required /><button className="primary" disabled={Boolean(action.busy)}>Register source</button></div></form>
        <Table headers={['Source', 'Added']} loading={state.loading} rows={(state.data?.added || []).map((source) => [source.url, source.url, localTime(source.created)])} />
        {state.data?.default && <details className="inset"><summary>Default crawl sources</summary><pre>{JSON.stringify(state.data.default, null, 2)}</pre></details>}
      </>}
      {tab !== 'sources' && <Pager offset={offset} setOffset={setOffset} next={records.length === PAGE} />}
    </section>
    {preview && <section className="panel" aria-label="Source passages"><div className="panel-head toolbar"><h2>{preview.title}</h2>
      <button onClick={() => setPreview(null)}>Close passages</button></div>
      <div className="inset passages">{preview.chunks.length ? preview.chunks.map((chunk, index) =>
        <details key={chunk.chunk_id || index}><summary>Passage {index + 1}{chunk.metadata?.page ? ` · Page ${chunk.metadata.page}` : ''}</summary><p>{chunk.text}</p></details>) : <p>No extracted passages.</p>}</div>
    </section>}
  </>
}

export function Knowledge({ request }) {
  const { connection, cursors } = useKnowledgeUpdates(request)
  const [refreshVersion, setRefreshVersion] = useState(0)
  const load = useCallback(() => request('/admin/index'), [request])
  const state = useData(load, cursors.index, true)
  const refresh = () => {
    state.refresh()
    setRefreshVersion((value) => value + 1)
  }
  return <>
    <Heading title="Knowledge base" description="Rebuild the institutional index or review updates from official websites." state={{ ...state, refresh }} connection={connection} />
    <IndexPanel request={request} state={state} />
    {state.data?.enrichment_enabled && <WebKnowledge request={request} options={state.data.options} cursors={cursors} refreshVersion={refreshVersion} />}
    {state.data && !state.data.enrichment_enabled && <p className="muted">Website enrichment is disabled on the backend.</p>}
  </>
}

export function Reports({ request }) {
  const load = useCallback(() => request('/admin/reports'), [request])
  const state = useData(load)
  const action = useAction()
  const counts = [
    ['users', 'User accounts'], ['suspended', 'Suspended accounts'], ['conversations', 'Conversations'],
    ['messages', 'Messages'], ['indexed_chunks', 'Indexed passages'], ['uploads', 'Active PDF sessions'],
  ]
  return <>
    <Heading title="Reports" description="View system totals and download saved audit reports." state={state} />
    <Status state={state} action={action} />
    <section className="panel"><div className="panel-head"><h2>System totals</h2></div>
      <Table headers={['Metric', 'Total']} loading={state.loading} rows={state.data ? counts.map(([key, label]) => [key, label, state.data.counts[key].toLocaleString()]) : []} />
    </section>
    <section className="panel"><div className="panel-head"><h2>Chat requests since backend start</h2></div>
      <Table headers={['Completed', 'Errors', 'Cancelled']} loading={state.loading} rows={state.data ? [[
        'chat', state.data.chat.ok || 0, state.data.chat.error || 0, state.data.chat.cancelled || 0,
      ]] : []} />
    </section>
    <section className="panel"><div className="panel-head"><h2>Answer performance</h2>
      {state.data?.quality && <p className="muted">Recent requests · Cache hits {state.data.quality.cache_hit_rate === null
        ? '—' : `${(state.data.quality.cache_hit_rate * 100).toFixed(1)}%`} · Answers after fallback {state.data.quality.fallback_answer_rate === null
        ? '—' : `${(state.data.quality.fallback_answer_rate * 100).toFixed(1)}%`}</p>}</div>
      <Table headers={['Stage', 'Samples', 'Mean (ms)', 'P95 (ms)']} loading={state.loading}
        rows={Object.entries(state.data?.quality?.latency || {}).map(([stage, stats]) => [
          stage, readable(stage.replace(/_ms$/, '')), stats.samples, stats.mean_ms, stats.p95_ms,
        ])} />
    </section>
    <section className="panel"><div className="panel-head"><h2>Model providers</h2></div>
      <Table headers={['Provider', 'Model', 'Attempts', 'Failures', 'Status']} loading={state.loading}
        rows={(state.data?.providers || []).map((provider) => [
          provider.name, provider.name, provider.model, provider.attempts,
          provider.attempts ? `${provider.failures} (${(provider.failures / provider.attempts * 100).toFixed(0)}%)` : '—',
          provider.cooldown_seconds ? `Retry in ${provider.cooldown_seconds}s` : provider.last_reason ? readable(provider.last_reason) : 'Ready',
        ])} />
    </section>
    <section className="panel"><div className="panel-head"><h2>Saved reports</h2></div>
      <Table headers={['Report', 'Updated', 'Actions']} loading={state.loading} empty="No audit reports have been saved."
        rows={(state.data?.files || []).map((file) => [file.name, file.title, localTime(file.updated),
          <button disabled={Boolean(action.busy)} onClick={() => action.run(file.name, () =>
            request(`/admin/reports/${file.name}`, { download: file.name }))}>Download JSON</button>])} />
    </section>
  </>
}

export function Logs({ request }) {
  const [tab, setTab] = useState('audit')
  const [offset, setOffset] = useState(0)
  const load = useCallback(() => tab === 'knowledge'
    ? request(`/admin/knowledge/history?limit=${PAGE}&offset=${offset}`)
    : request(`/admin/logs?limit=${tab === 'chat' ? 100 : PAGE}&offset=${offset}`), [tab, offset, request])
  const state = useData(load)
  const knowledge = Array.isArray(state.data) ? state.data : []
  return <>
    <Heading title="Logs" description="Review administrator actions, chat performance, and knowledge changes." state={state} />
    <Status state={state} />
    <section className="panel">
      <Tabs tabs={[[ 'audit', 'Admin activity' ], [ 'chat', 'Chat operations' ], [ 'knowledge', 'Knowledge history' ]]}
        value={tab} change={(next) => { setTab(next); setOffset(0) }} />
      {tab === 'audit' && <><Table headers={['When', 'Actor', 'Action', 'Target']} loading={state.loading}
        rows={(state.data?.audit || []).map((row) => [row.id, localTime(row.time), `User #${row.actor_id}`, row.action, row.target])} />
        <Pager offset={offset} setOffset={setOffset} next={offset + PAGE < (state.data?.total || 0)} count={state.data?.total} /></>}
      {tab === 'chat' && <><p className="inset muted">Most recent 100 requests from the current backend session.</p>
        <Table headers={['When', 'Route', 'Cache', 'Status', 'Duration']} loading={state.loading}
          rows={(state.data?.chat || []).map((row, index) => [`${row.time}-${index}`, localTime(row.time),
            readable(row.route), readable(row.cache), <Pill value={row.status} />, `${row.total_ms.toLocaleString()} ms`])} /></>}
      {tab === 'knowledge' && <><Table headers={['When', 'Action', 'Document', 'Details']} loading={state.loading} rows={knowledge.map((row) => [
        row.id, localTime(row.time), row.action, row.document_id || '—',
        row.detail ? <details><summary>View details</summary><pre>{row.detail}</pre></details> : '—',
      ])} /><Pager offset={offset} setOffset={setOffset} next={knowledge.length === PAGE} /></>}
    </section>
  </>
}
