import { useMemo, useState } from 'react'

const API = (import.meta.env.VITE_API_URL ?? (import.meta.env.DEV ? 'http://localhost:8000' : '')).replace(/\/$/, '')

async function request(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status})`)
  return payload
}

function money(value, currency = 'INR') {
  if (value === null || value === undefined) return 'Not enough disclosed salary data'
  try {
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency, maximumFractionDigits: 0 }).format(value)
  } catch {
    return `${currency} ${Math.round(value).toLocaleString('en-IN')}`
  }
}

export default function App() {
  const [form, setForm] = useState({ role: 'Data Analyst', location: 'Bangalore', seniority: '', work_mode: 'any', currency: 'INR', details: '' })
  const [run, setRun] = useState(null)
  const [answers, setAnswers] = useState([])
  const [planText, setPlanText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const interrupt = run?.interrupt
  const report = run?.report
  const plan = useMemo(() => run?.search_plan || interrupt?.plan || null, [run, interrupt])

  function updateForm(event) {
    setForm((current) => ({ ...current, [event.target.name]: event.target.value }))
  }

  async function start(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setRun(null)
    try {
      const result = await request('/research', { method: 'POST', body: JSON.stringify({ request: form }) })
      setRun(result)
      if (result.interrupt?.type === 'clarification') setAnswers(result.interrupt.questions.map(() => ''))
      if (result.interrupt?.type === 'search_plan_approval') setPlanText(JSON.stringify(result.interrupt.plan, null, 2))
    } catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }

  async function resume(response) {
    if (!run?.run_id) return
    setBusy(true)
    setError('')
    try {
      const result = await request(`/research/${run.run_id}/resume`, { method: 'POST', body: JSON.stringify({ response }) })
      setRun(result)
      if (result.interrupt?.type === 'clarification') setAnswers(result.interrupt.questions.map(() => ''))
      if (result.interrupt?.type === 'search_plan_approval') setPlanText(JSON.stringify(result.interrupt.plan, null, 2))
    } catch (err) { setError(err.message) }
    finally { setBusy(false) }
  }

  async function approvePlan(event) {
    event.preventDefault()
    try {
      const editedPlan = JSON.parse(planText)
      await resume({ action: 'approve', plan: editedPlan })
    } catch (err) {
      setError(err instanceof SyntaxError ? 'The search plan must be valid JSON.' : err.message)
    }
  }

  const metrics = report?.metrics || {}

  return (
    <main className="page-shell">
      <header className="topbar">
        <a className="brand" href="#top"><span className="brand-mark">J</span><span>Joveo <b>Market Scout</b></span></a>
        <span className="source-note"><span className="live-dot" /> Evidence-backed talent research</span>
      </header>

      <section className="hero" id="top">
        <div className="hero-copy">
          <p className="eyebrow">TALENT MARKET INTELLIGENCE</p>
          <h1>Know the market<br /><em>before you hire.</em></h1>
          <p className="hero-text">A focused brief on hiring demand, compensation, and the skills employers are asking for.</p>
        </div>
        <div className="hero-stamp"><span>INDIA</span><b>01</b><small>MARKET<br />RESEARCH</small></div>
      </section>

      <section className="workspace">
        <aside className="request-panel panel">
          <div className="panel-heading"><div><p className="eyebrow">NEW SEARCH</p><h2>Hiring request</h2></div><span className="step-number">01</span></div>
          <form className="request-form" onSubmit={start}>
            <label>Role<input required minLength="2" name="role" value={form.role} onChange={updateForm} placeholder="e.g. Data Analyst" /></label>
            <label>Location<input required minLength="2" name="location" value={form.location} onChange={updateForm} placeholder="e.g. Bangalore" /></label>
            <div className="form-row">
              <label>Seniority <span className="optional">OPTIONAL</span><input name="seniority" value={form.seniority} onChange={updateForm} placeholder="Mid-level" /></label>
              <label>Currency<select name="currency" value="INR" disabled><option>INR</option></select></label>
            </div>
            <label>Work mode<select name="work_mode" value={form.work_mode} onChange={updateForm}><option value="any">Any arrangement</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="on_site">On-site</option></select></label>
            <label>Additional context <span className="optional">OPTIONAL</span><textarea name="details" value={form.details} onChange={updateForm} rows="3" placeholder="Team, industry, must-have requirements…" /></label>
            <button className="primary-button" disabled={busy}>{busy ? <><span className="spinner" /> Working…</> : <>Scout this market <span>↗</span></>}</button>
          </form>
          <p className="privacy-note">Your API credentials stay on the server and are never sent to the browser.</p>
        </aside>

        <section className="results-column">
          {error && <div className="error-banner" role="alert"><b>Could not continue</b><span>{error}</span></div>}

          {interrupt?.type === 'clarification' && (
            <div className="panel review-panel">
              <div className="panel-heading"><div><p className="eyebrow">A LITTLE MORE CONTEXT</p><h2>Clarify the search</h2></div><span className="step-number">02</span></div>
              <p className="muted">A few details will help keep the results relevant.</p>
              {interrupt.questions.map((question, index) => <label className="question-field" key={question}>{question}<input value={answers[index] || ''} onChange={(event) => setAnswers((current) => current.map((answer, i) => i === index ? event.target.value : answer))} /></label>)}
              <button className="primary-button" disabled={busy} onClick={() => resume({ answers })}>{busy ? 'Continuing…' : <>Continue to search plan <span>↗</span></>}</button>
            </div>
          )}

          {interrupt?.type === 'search_plan_approval' && (
            <form className="panel review-panel" onSubmit={approvePlan}>
              <div className="panel-heading"><div><p className="eyebrow">REVIEW BEFORE SEARCH</p><h2>Search plan</h2></div><span className="step-number">03</span></div>
              <p className="muted">Edit the plan if needed, then approve it to fetch postings.</p>
              <label className="plan-editor">Approved search plan<textarea rows="14" spellCheck="false" value={planText} onChange={(event) => setPlanText(event.target.value)} /></label>
              <button className="primary-button" disabled={busy}>{busy ? <><span className="spinner" /> Searching…</> : <>Approve and search <span>↗</span></>}</button>
            </form>
          )}

          {run && !interrupt && !report && (
            <div className="panel progress-panel"><span className="spinner large" /><div><p className="eyebrow">RESEARCH IN PROGRESS</p><h2>{run.status?.replaceAll('_', ' ')}</h2><p className="muted">This run is still working. You can refresh its status using the run ID below.</p><code>{run.run_id}</code></div></div>
          )}

          {report && (
            <article className="report">
              <div className="report-header"><div><p className="eyebrow">MARKET BRIEF · {report.location.toUpperCase()}</p><h2>{report.role}</h2></div><span className={`outlook outlook-${report.hiring_outlook.label.toLowerCase().replaceAll(' ', '-')}`}>{report.hiring_outlook.label}</span></div>
              <p className="summary">{report.summary}</p>
              <div className="metric-grid">
                <div className="metric-card"><span>RELEVANT POSTINGS</span><b>{metrics.relevant_postings ?? 0}</b><small>analysed in this sample</small></div>
                <div className="metric-card"><span>SALARY DISCLOSED</span><b>{Math.round((metrics.salary_disclosure_share || 0) * 100)}%</b><small>{metrics.salary_disclosure_count || 0} postings</small></div>
                <div className="metric-card"><span>MIDDLE 50% · ANNUAL</span><b className="salary-value">{money(metrics.salary_p25, report.recommendations.salary_currency)}<br /><i>to</i> {money(metrics.salary_p75, report.recommendations.salary_currency)}</b><small>based on disclosed salaries</small></div>
              </div>
              <section className="report-section"><div className="section-title"><span>01</span><h3>What the market says</h3></div><div className="insight-list">{report.insights.map((insight, index) => <div className="insight" key={`${insight.finding}-${index}`}><span className={`confidence confidence-${insight.confidence.toLowerCase()}`}>{insight.confidence}</span><p>{insight.finding}</p><small>{insight.supporting_postings} postings</small></div>)}</div></section>
              <section className="report-section"><div className="section-title"><span>02</span><h3>Skills to emphasize</h3></div><div className="skill-list">{(metrics.top_skills || []).slice(0, 10).map((item) => <span className="skill-chip" key={item.skill}>{item.skill}<b>{item.count}</b></span>)}{!metrics.top_skills?.length && <p className="muted">No recurring skills were detected in this sample.</p>}</div></section>
              <section className="report-section"><div className="section-title"><span>03</span><h3>Employers hiring</h3></div><div className="employer-list">{(metrics.top_employers || []).slice(0, 6).map((item) => <div key={item.name}><span>{item.name}</span><b>{item.count}</b></div>)}{!metrics.top_employers?.length && <p className="muted">Employer names were not available in the retrieved postings.</p>}</div></section>
              <section className="report-section recommendation"><div className="section-title"><span>04</span><h3>Recommended position</h3></div><h4>{report.recommendations.suggested_job_title}</h4><p>{report.hiring_outlook.reason}</p></section>
              <details className="run-notes"><summary>Run notes & assumptions</summary><ul><li>{report.run_notes.postings_analysed} postings analysed</li>{report.run_notes.questions_asked.map((question, i) => <li key={question}>Q: {question} — A: {report.run_notes.answers[i] || 'No answer recorded'}</li>)}{report.run_notes.assumptions.map((item) => <li key={item}>{item}</li>)}</ul></details>
              <p className="attribution">Job posting and salary data sourced from <a href="https://www.adzuna.com/" target="_blank" rel="noreferrer">The Adzuna API</a>.</p>
            </article>
          )}

          {!run && !error && <div className="empty-state"><div className="empty-illustration"><span>↗</span><i /><b /><i /></div><p className="eyebrow">YOUR BRIEF WILL APPEAR HERE</p><h2>Start with a role and location.</h2><p>We’ll review the search plan with you before gathering postings and building the market picture.</p><div className="source-legend"><span><i className="legend-dot green" /> Live job postings</span><span><i className="legend-dot orange" /> Evidence-tagged insights</span></div></div>}
        </section>
      </section>
      <footer className="footer"><span>JOVEO · TALENT MARKET SCOUT</span><span>India market · Adzuna data</span></footer>
    </main>
  )
}
